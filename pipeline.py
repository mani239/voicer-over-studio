"""Multi-language Sarvam AI (bulbul:v3) TTS production pipeline.

Supports .md, .txt, and .docx (both timed Episode courses and anchor-beat scripts),
applies content-aware emotion/beat rules, caches every chunk by SHA-256 hash,
runs concurrent API workers with retry/backoff, stitches WAVs, and masters
48 kHz / 192 kbps / Mono MP3 (-14 LUFS) via FFmpeg.
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import glob
import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import wave
import xml.etree.ElementTree as ET
import zipfile

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"

STAGE_CUES = {
    "HOOK",
    "BODY",
    "CTA",
    "OUTRO",
    "INTRO",
    "యాంకర్:",
    "యాంకర్",
    "ANCHOR:",
    "ANCHOR",
    "PRODUCTION MASTER SCRIPT",
}


@dataclass(frozen=True)
class BeatChunk:
    """Single TTS request unit with locked prosody and post-chunk pause."""

    section_idx: int
    label: str
    text: str
    pace: float
    temperature: float
    pause_ms: int


def load_config(config_path: str) -> dict:
    """Load languages.json configuration."""
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def find_ffmpeg() -> str | None:
    """Locate ffmpeg on PATH or in WinGet install directories."""
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    winget_glob = os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\**\bin\ffmpeg.exe"
    )
    matches = glob.glob(winget_glob, recursive=True)
    return matches[0] if matches else None


def read_script_file(path: str) -> str:
    """Read .docx (stripping <w:strike> redlines) or plain .md/.txt script."""
    if not path.lower().endswith(".docx"):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(path) as z:
        tree = ET.fromstring(z.read("word/document.xml"))

    paras: list[str] = []
    for p_el in tree.findall(".//w:p", ns):
        parts: list[str] = []
        for r_el in p_el.findall(".//w:r", ns):
            rpr = r_el.find("w:rPr", ns)
            if rpr is not None and rpr.find("w:strike", ns) is not None:
                continue
            for t_el in r_el.findall("w:t", ns):
                if t_el.text:
                    parts.append(t_el.text)
        line = "".join(parts).strip()
        if line:
            paras.append(line)
    return "\n".join(paras)


def extract_episodes(script_text: str, episode_filter: str) -> list[tuple[int, str]]:
    """Split a master script into (episode_number, body_text) pairs."""
    pattern = re.compile(r"^(?:###\s+)?Episode\s+(\d+)\s*:", re.MULTILINE)
    matches = list(pattern.finditer(script_text))

    if not matches:
        return [(1, script_text)]

    episodes = []
    for i, m in enumerate(matches):
        ep_num = int(m.group(1))
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(script_text)
        episodes.append((ep_num, script_text[start:end]))

    if episode_filter.lower() == "all":
        return episodes

    wanted = {int(x.strip()) for x in episode_filter.split(",") if x.strip()}
    return [(num, body) for num, body in episodes if num in wanted]


def extract_sections(episode_body: str) -> list[tuple[str, str]]:
    """Extract (section_title, spoken_text) pairs for Format A (.md/.docx) or Format B (anchor-beat)."""
    # Format A: lines containing quoted dialogue, optionally preceded by (0:00-0:45) Title:
    timed_quote_re = re.compile(r'^(?:\([^)]+\)\s*)?([^:"]*?):\s*"(.+)"\s*$')
    sections_a: list[tuple[str, str]] = []
    for raw in episode_body.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = timed_quote_re.match(line)
        if m:
            sections_a.append((m.group(1).strip(), m.group(2).strip()))
        elif line.startswith('"') and line.endswith('"') and len(line) > 2:
            sections_a.append(("", line[1:-1].strip()))
    if sections_a:
        return sections_a

    # Format B: anchor-beat scripts (e.g., Mind & Emotions Decoded)
    current_label = "HOOK"
    buckets: list[tuple[str, list[str]]] = []
    buf: list[str] = []

    for raw in episode_body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "---", "Course:", "Course Code:", "Format:", "Pacing:", "Language:")):
            continue
        upper = line.upper()
        if upper in STAGE_CUES:
            if upper in {"HOOK", "BODY", "CTA", "OUTRO", "INTRO"}:
                if buf:
                    buckets.append((current_label, buf))
                    buf = []
                current_label = upper
            continue
        buf.append(line)

    if buf:
        buckets.append((current_label, buf))

    return [(lbl, " ".join(lines)) for lbl, lines in buckets if lines]


def pick_emotion_preset(section_idx: int, section_title: str, presets: list[dict]) -> dict:
    """Select emotion preset by section title keywords, falling back to positional index."""
    t = section_title.lower()
    by_name = {p["name"]: p for p in presets}

    if any(k in t for k in ("disclaimer", "legal", "statutory", "regulatory", "provision", "protocol")):
        return by_name.get("DISCLAIMER", presets[min(section_idx, len(presets) - 1)])
    if any(k in t for k in ("action", "cta", "task", "summary", "ending")):
        return by_name.get("CTA", presets[min(section_idx, len(presets) - 1)])
    if any(k in t for k in ("problem", "grief", "trap", "delay", "trigger", "fear", "rejected")):
        return by_name.get("PROBLEM", presets[min(section_idx, len(presets) - 1)])
    if any(k in t for k in ("hook", "reality", "fallacy")):
        return by_name.get("HOOK", presets[0])

    return presets[min(section_idx, len(presets) - 1)]


def split_and_merge_sentences(section_text: str, min_chars: int = 60) -> list[str]:
    """Split section on sentence boundaries and merge short sentences (<60 chars)."""
    sents = [
        p.strip()
        for p in re.split(r"(?<=[?.!।…])(?<!\.\.)\s+(?=\S)", section_text)
        if p.strip()
    ]
    merged: list[str] = []
    buf = ""
    for sent in sents:
        buf = f"{buf} {sent}".strip()
        if len(buf) >= min_chars:
            merged.append(buf)
            buf = ""
    if buf:
        if merged:
            merged[-1] = f"{merged[-1]} {buf}"
        else:
            merged.append(buf)
    return merged


def build_emotion_plan(sections: list[tuple[str, str]], presets: list[dict]) -> list[BeatChunk]:
    """Apply locked bulbul:v3 emotion, question-lift, digit-slowdown, and pause rules."""
    plan: list[BeatChunk] = []
    for si, (title, text_body) in enumerate(sections):
        preset = pick_emotion_preset(si, title, presets)
        base_pace = float(preset["pace"])
        base_temp = float(preset["temperature"])
        base_pause = int(preset["pause_ms"])
        label = preset["label"]

        chunks = split_and_merge_sentences(text_body)
        for ci, text in enumerate(chunks):
            is_last = ci == len(chunks) - 1
            pace, temp, pause_ms = base_pace, base_temp, base_pause

            if text.endswith("?"):
                pace += 0.02
                temp = min(0.9, round(temp + 0.1, 2))
                pause_ms = 700
            if re.search(r"\d", text):
                pace -= 0.05

            plan.append(
                BeatChunk(
                    section_idx=si,
                    label=label,
                    text=text,
                    pace=round(pace, 2),
                    temperature=round(temp, 2),
                    pause_ms=1000 if is_last else pause_ms,
                )
            )
    return plan


def write_emotion_plan_md(plan: list[BeatChunk], out_path: str, title: str) -> None:
    """Save human-readable emotion plan for auditability."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n")
        for idx, b in enumerate(plan, 1):
            f.write(
                f"{idx}. [{b.label}] pace={b.pace} temp={b.temperature} pause={b.pause_ms}ms\n"
                f"   {b.text}\n\n"
            )


def chunk_cache_key(
    model: str, lang_code: str, speaker: str, sample_rate: int, beat: BeatChunk
) -> str:
    """Compute deterministic SHA-256 key for a TTS chunk."""
    raw = json.dumps(
        {
            "model": model,
            "lang": lang_code,
            "speaker": speaker,
            "sr": sample_rate,
            "pace": beat.pace,
            "temp": beat.temperature,
            "text": beat.text,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fetch_tts_wav_bytes(
    api_key: str,
    model: str,
    lang_code: str,
    speaker: str,
    sample_rate: int,
    beat: BeatChunk,
    cache_dir: str,
    use_cache: bool = True,
    max_retries: int = 5,
) -> tuple[bytes, bool]:
    """Return WAV bytes for one chunk and whether it came from cache."""
    key = chunk_cache_key(model, lang_code, speaker, sample_rate, beat)
    cache_path = os.path.join(cache_dir, f"{key}.wav")

    if use_cache and os.path.exists(cache_path):
        with open(cache_path, "rb") as f:
            return f.read(), True

    payload = {
        "text": beat.text,
        "target_language_code": lang_code,
        "model": model,
        "speaker": speaker,
        "pace": beat.pace,
        "temperature": beat.temperature,
        "speech_sample_rate": sample_rate,
    }
    headers = {
        "api-subscription-key": api_key,
        "Content-Type": "application/json",
    }

    for attempt in range(max_retries):
        req = urllib.request.Request(
            SARVAM_TTS_URL, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                wav_bytes = base64.b64decode(data["audios"][0])
                if use_cache:
                    os.makedirs(cache_dir, exist_ok=True)
                    with open(cache_path, "wb") as f:
                        f.write(wav_bytes)
                return wav_bytes, False
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep((2**attempt) + random.uniform(0.2, 0.8))
                continue
            raise RuntimeError(f"Sarvam HTTP {e.code}: {err_body}") from e
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep((2**attempt) + random.uniform(0.2, 0.8))
                continue
            raise RuntimeError(f"Sarvam request failed: {e}") from e

    raise RuntimeError("Exceeded max retries")


def stitch_wavs(chunk_wavs: list[tuple[bytes, int]], out_path: str) -> float:
    """Concatenate WAV chunks with exact silence pauses; return duration in seconds."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    frames: list[bytes] = []
    params = None

    for wav_bytes, pause_ms in chunk_wavs:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            if params is None:
                params = w.getparams()
            frames.append(w.readframes(w.getnframes()))
            silence_frames = int(w.getframerate() * pause_ms / 1000)
            frames.append(b"\x00" * (silence_frames * w.getsampwidth() * w.getnchannels()))

    if params is None:
        raise ValueError("No audio chunks to stitch.")

    with wave.open(out_path, "wb") as out_wav:
        out_wav.setparams(params)
        for frame_block in frames:
            out_wav.writeframes(frame_block)

    with wave.open(out_path, "rb") as check_wav:
        return round(check_wav.getnframes() / check_wav.getframerate(), 1)


def master_to_client_mp3(ffmpeg_bin: str, wav_path: str, mp3_path: str) -> None:
    """Master WAV to client spec: -14 LUFS, 48 kHz, 192 kbps, Mono MP3."""
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        wav_path,
        "-af",
        "loudnorm=I=-14:TP=-1.0:LRA=11",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-b:a",
        "192k",
        mp3_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def process_episode_language(
    api_key: str,
    cfg: dict,
    lang_key: str,
    ep_num: int,
    ep_body: str,
    speakers: list[str],
    out_root: str,
    cache_dir: str,
    workers: int,
    use_cache: bool,
    hook_only: bool,
    ffmpeg_bin: str | None,
    dry_run: bool,
) -> dict:
    """Process one episode in one language across all requested speakers."""
    lang_cfg = cfg["languages"][lang_key]
    lang_code = lang_cfg["code"]
    sections = extract_sections(ep_body)
    if not sections:
        raise ValueError(f"No spoken sections found in Episode {ep_num} ({lang_key}).")

    if hook_only:
        sections = sections[:1]

    plan = build_emotion_plan(sections, cfg["emotion_presets"])
    total_chars = sum(len(b.text) for b in plan)

    suffix = "_hook" if hook_only else ""
    ep_dir = os.path.join(out_root, lang_key, f"ep_{ep_num:02d}{suffix}")
    write_emotion_plan_md(
        plan, os.path.join(ep_dir, "emotion_plan.md"), f"Episode {ep_num} ({lang_cfg['name']} / {lang_code})"
    )

    if dry_run:
        est_cost = (total_chars * len(speakers) / 1000.0) * cfg["cost_per_1k_chars_inr"]
        print(
            f"[DRY-RUN] {lang_key} Ep {ep_num:02d}{suffix}: {len(plan)} chunks, "
            f"{total_chars} chars/voice, {len(speakers)} voice(s), est. INR {est_cost:.2f}"
        )
        return {"chars_billed": 0, "cache_hits": 0, "api_calls": 0}

    billed_chars = 0
    cache_hits = 0
    api_calls = 0

    for sp in speakers:
        def _run_chunk(beat: BeatChunk) -> tuple[bytes, int, bool]:
            wav_b, hit = fetch_tts_wav_bytes(
                api_key=api_key,
                model=cfg["model"],
                lang_code=lang_code,
                speaker=sp,
                sample_rate=int(cfg["sample_rate"]),
                beat=beat,
                cache_dir=cache_dir,
                use_cache=use_cache,
            )
            return wav_b, beat.pause_ms, hit

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_chunk, plan))

        wav_pairs = [(wb, pms) for wb, pms, _ in results]
        for beat, (_, _, hit) in zip(plan, results):
            if hit:
                cache_hits += 1
            else:
                api_calls += 1
                billed_chars += len(beat.text)

        out_wav = os.path.join(ep_dir, f"Ep{ep_num:02d}{suffix}_{lang_key}_{sp}.wav")
        duration = stitch_wavs(wav_pairs, out_wav)
        if ffmpeg_bin:
            out_mp3 = out_wav.replace(".wav", ".mp3")
            master_to_client_mp3(ffmpeg_bin, out_wav, out_mp3)
            print(f"SAVED {out_mp3} ({duration}s) [hits={cache_hits}, api={api_calls}]", flush=True)
        else:
            print(f"SAVED {out_wav} ({duration}s) [hits={cache_hits}, api={api_calls}]", flush=True)

    return {"chars_billed": billed_chars, "cache_hits": cache_hits, "api_calls": api_calls}


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-language Sarvam bulbul:v3 TTS pipeline")
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "languages.json"))
    parser.add_argument("--langs", default="all", help="Comma-separated keys (e.g. te,hi) or 'all'")
    parser.add_argument("--episode", default="1", help="Episode number(s) e.g. '1', '1,2', or 'all'")
    parser.add_argument("--speakers", default="", help="Comma-separated speakers (default from config)")
    parser.add_argument("--script", default="", help="Override script path (.md/.txt/.docx)")
    parser.add_argument("--out", default=os.path.join(BASE_DIR, "output"))
    parser.add_argument("--workers", type=int, default=4, help="Concurrent Sarvam API workers")
    parser.add_argument("--hook-only", action="store_true", help="Generate Section 1 Hook only (~45-60s)")
    parser.add_argument("--no-mp3", action="store_true", help="Skip FFmpeg 48kHz 192kbps Mono MP3 mastering")
    parser.add_argument("--no-cache", action="store_true", help="Bypass chunk cache")
    parser.add_argument("--dry-run", action="store_true", help="Write emotion plans and estimate cost only")
    args = parser.parse_args()

    load_dotenv(os.path.join(BASE_DIR, ".env"))
    api_key = os.environ.get("SARVAM_API_KEY", "")
    if not args.dry_run and not api_key:
        raise SystemExit("Missing SARVAM_API_KEY in .env")

    cfg = load_config(args.config)
    ffmpeg_bin = None if args.no_mp3 else find_ffmpeg()
    speakers = (
        [s.strip() for s in args.speakers.split(",") if s.strip()]
        if args.speakers
        else cfg["default_speakers"]
    )

    if args.langs.lower() == "all":
        target_langs = [k for k, v in cfg["languages"].items() if v.get("enabled", True)]
    else:
        target_langs = [k.strip() for k in args.langs.split(",") if k.strip()]

    cache_dir = os.path.join(BASE_DIR, ".cache", "chunks")
    totals = {"chars_billed": 0, "cache_hits": 0, "api_calls": 0}

    for lang_key in target_langs:
        if lang_key not in cfg["languages"]:
            print(f"[SKIP] Unknown language key '{lang_key}' in languages.json")
            continue

        rel_script = args.script if (args.script and len(target_langs) == 1) else cfg["languages"][lang_key]["script"]
        script_path = rel_script if os.path.isabs(rel_script) else os.path.join(BASE_DIR, rel_script)
        if not os.path.exists(script_path):
            print(f"[SKIP] {lang_key}: script not found at {script_path}")
            continue

        script_text = read_script_file(script_path)
        episodes = extract_episodes(script_text, args.episode)
        if not episodes:
            print(f"[SKIP] {lang_key}: no matching episodes for '--episode {args.episode}'")
            continue

        for ep_num, ep_body in episodes:
            stats = process_episode_language(
                api_key=api_key,
                cfg=cfg,
                lang_key=lang_key,
                ep_num=ep_num,
                ep_body=ep_body,
                speakers=speakers,
                out_root=args.out,
                cache_dir=cache_dir,
                workers=args.workers,
                use_cache=not args.no_cache,
                hook_only=args.hook_only,
                ffmpeg_bin=ffmpeg_bin,
                dry_run=args.dry_run,
            )
            for k in totals:
                totals[k] += stats[k]

    if not args.dry_run:
        cost_inr = (totals["chars_billed"] / 1000.0) * cfg["cost_per_1k_chars_inr"]
        print(
            f"\nDONE | api_calls={totals['api_calls']} | cache_hits={totals['cache_hits']} "
            f"| chars_billed={totals['chars_billed']} | est_cost=INR {cost_inr:.2f}"
        )


if __name__ == "__main__":
    main()
