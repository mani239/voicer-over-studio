"""Build the 100-minute multi-course, 5-language client showcase library."""

from concurrent.futures import ThreadPoolExecutor
import glob
import json
import os
import shutil
import subprocess

from dotenv import load_dotenv

import pipeline
from studio import prepare_script

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CLIENT_DL_DIR = r"C:\Users\chand\Downloads\drive-download-20261203T095201Z-1-001"
SHOWCASE_DIR = os.path.join(BASE_DIR, "showcase_100min")
CACHE_DIR = os.path.join(BASE_DIR, ".cache", "chunks")
SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
CONFIG_PATH = os.path.join(BASE_DIR, "languages.json")

COURSE_1_MD = os.path.join(BASE_DIR, "SUTRA-INS-02_Telugu_Master_Script.md")
COURSE_2_DOCX = os.path.join(CLIENT_DL_DIR, "2", "After_a_Death_in_the_Family_Corrected_Highlighted.docx")
COURSE_3_DOCX = os.path.join(CLIENT_DL_DIR, "3", "Mind_Emotions_Decoded_Telugu_Corrected_Highlighted.docx")
COURSE_4_DOCX = os.path.join(CLIENT_DL_DIR, "4", "Scam-Proof_Your_Family_Corrected_Highlighted.docx")


def find_ffprobe() -> str | None:
    on_path = shutil.which("ffprobe")
    if on_path:
        return on_path
    matches = glob.glob(
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\**\bin\ffprobe.exe"),
        recursive=True,
    )
    return matches[0] if matches else None


def probe_duration_sec(ffprobe_bin: str | None, path: str) -> float:
    if not ffprobe_bin or not os.path.exists(path):
        return 0.0
    out = subprocess.check_output(
        [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
        text=True,
    ).strip()
    return round(float(out), 1) if out else 0.0


def render_to_mp3(
    api_key: str,
    cfg: dict,
    ffmpeg_bin: str,
    ffprobe_bin: str | None,
    script_path: str,
    ep_num: int,
    lang_key: str,
    speaker: str,
    out_mp3: str,
    workers: int = 8,
) -> float:
    """Render one episode to 48kHz 192kbps Mono MP3 (-14 LUFS) and return duration_sec."""
    if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 10000:
        return probe_duration_sec(ffprobe_bin, out_mp3)

    text = pipeline.read_script_file(script_path)
    episodes = pipeline.extract_episodes(text, str(ep_num))
    if not episodes:
        raise RuntimeError(f"Episode {ep_num} not found in {script_path}")

    _, ep_body = episodes[0]
    sections = pipeline.extract_sections(ep_body)
    plan = pipeline.build_emotion_plan(sections, cfg["emotion_presets"])
    lang_code = cfg["languages"][lang_key]["code"]

    def _run_chunk(beat: pipeline.BeatChunk) -> tuple[bytes, int]:
        wb, _ = pipeline.fetch_tts_wav_bytes(
            api_key=api_key,
            model=cfg["model"],
            lang_code=lang_code,
            speaker=speaker,
            sample_rate=int(cfg["sample_rate"]),
            beat=beat,
            cache_dir=CACHE_DIR,
            use_cache=True,
        )
        return wb, beat.pause_ms

    with ThreadPoolExecutor(max_workers=workers) as pool:
        wav_pairs = list(pool.map(_run_chunk, plan))

    os.makedirs(os.path.dirname(out_mp3), exist_ok=True)
    tmp_wav = out_mp3.replace(".mp3", ".wav")
    pipeline.stitch_wavs(wav_pairs, tmp_wav)
    pipeline.master_to_client_mp3(ffmpeg_bin, tmp_wav, out_mp3)
    os.remove(tmp_wav)
    return probe_duration_sec(ffprobe_bin, out_mp3)


def copy_client_references(ffprobe_bin: str | None) -> list[dict]:
    ref_dir = os.path.join(SHOWCASE_DIR, "client_reference")
    os.makedirs(ref_dir, exist_ok=True)
    refs: list[dict] = []
    for cid in ["1", "2", "3", "4"]:
        src_folder = os.path.join(CLIENT_DL_DIR, cid)
        if not os.path.isdir(src_folder):
            continue
        for fn in sorted(os.listdir(src_folder)):
            if fn.endswith(".mpeg"):
                dst_name = f"course{cid}_{fn.replace(' ', '_')}"
                dst_path = os.path.join(ref_dir, dst_name)
                if not os.path.exists(dst_path):
                    shutil.copy2(os.path.join(src_folder, fn), dst_path)
                refs.append(
                    {
                        "course_id": int(cid),
                        "title": fn.replace(".mp3.mpeg", ""),
                        "rel_path": f"client_reference/{dst_name}",
                        "duration_sec": probe_duration_sec(ffprobe_bin, dst_path),
                    }
                )
    return refs


def main() -> None:
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    api_key = os.environ["SARVAM_API_KEY"]
    cfg = pipeline.load_config(CONFIG_PATH)
    ffmpeg_bin = pipeline.find_ffmpeg()
    ffprobe_bin = find_ffprobe()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg is required for mastering.")

    # 1. Prepare translated/normalized scripts via Gemini 2.5 Flash (cached on disk)
    prep_jobs = [
        (COURSE_2_DOCX, "te", os.path.join(SCRIPTS_DIR, "course2_te_ep1_3.md"), "1,2,3"),
        (COURSE_4_DOCX, "te", os.path.join(SCRIPTS_DIR, "course4_te_ep1_3.md"), "1,2,3"),
        (COURSE_1_MD, "hi", os.path.join(SCRIPTS_DIR, "course1_hi_ep1_3.md"), "1,2,3"),
        (COURSE_1_MD, "ta", os.path.join(SCRIPTS_DIR, "course1_ta_ep1_2.md"), "1,2"),
        (COURSE_1_MD, "kn", os.path.join(SCRIPTS_DIR, "course1_kn_ep1_2.md"), "1,2"),
        (COURSE_1_MD, "gu", os.path.join(SCRIPTS_DIR, "course1_gu_ep1_3.md"), "1,2,3"),
    ]
    for src, lk, out_md, eps in prep_jobs:
        if not os.path.exists(out_md):
            prepare_script.prepare_script_file(src, lk, out_md, episode_filter=eps)

    # 2. Define showcase render list (>= 100 minutes total)
    render_queue: list[tuple[int, str, str, int, str, str]] = []
    # Track 1: Course 1 all 15 episodes in Telugu (shubh) ~42 mins
    for ep in range(1, 16):
        render_queue.append(
            (1, f"Course 1 Ep {ep:02d} (Health Insurance)", COURSE_1_MD, ep, "te", "shubh")
        )
    # Track 2: Course 2 (Ep 1-3, pooja), Course 3 (Full, rahul), Course 4 (Ep 1-3, ritu) ~28 mins
    for ep in (1, 2, 3):
        render_queue.append(
            (2, f"Course 2 Ep {ep:02d} (After a Death)", os.path.join(SCRIPTS_DIR, "course2_te_ep1_3.md"), ep, "te", "pooja")
        )
    render_queue.append((3, "Course 3 Full (Mind & Emotions Decoded)", COURSE_3_DOCX, 1, "te", "rahul"))
    for ep in (1, 2, 3):
        render_queue.append(
            (4, f"Course 4 Ep {ep:02d} (Scam-Proof Family)", os.path.join(SCRIPTS_DIR, "course4_te_ep1_3.md"), ep, "te", "ritu")
        )
    # Track 3: 5-Language Scale Proof (hi, ta, kn, gu) ~30+ mins
    for ep in (1, 2, 3):
        render_queue.append((1, f"Course 1 Ep {ep:02d} (Hindi)", os.path.join(SCRIPTS_DIR, "course1_hi_ep1_3.md"), ep, "hi", "pooja"))
        render_queue.append((1, f"Course 1 Ep {ep:02d} (Gujarati)", os.path.join(SCRIPTS_DIR, "course1_gu_ep1_3.md"), ep, "gu", "rahul"))
    for ep in (1, 2):
        render_queue.append((1, f"Course 1 Ep {ep:02d} (Tamil)", os.path.join(SCRIPTS_DIR, "course1_ta_ep1_2.md"), ep, "ta", "shubh"))
        render_queue.append((1, f"Course 1 Ep {ep:02d} (Kannada)", os.path.join(SCRIPTS_DIR, "course1_kn_ep1_2.md"), ep, "kn", "ritu"))

    tracks: list[dict] = []
    total_sec = 0.0
    for cid, title, spath, ep, lk, spk in render_queue:
        rel = f"course_{cid}/{lk}_ep{ep:02d}_{spk}.mp3"
        out_mp3 = os.path.join(SHOWCASE_DIR, rel)
        dur = render_to_mp3(api_key, cfg, ffmpeg_bin, ffprobe_bin, spath, ep, lk, spk, out_mp3)
        total_sec += dur
        tracks.append(
            {
                "course_id": cid,
                "title": title,
                "lang_key": lk,
                "speaker": spk,
                "episode": ep,
                "rel_path": rel,
                "duration_sec": dur,
            }
        )
        print(f"[SHOWCASE] {title} [{lk}/{spk}] -> {dur}s (running total: {total_sec/60:.1f} min)", flush=True)

    refs = copy_client_references(ffprobe_bin)
    manifest = {
        "total_minutes": round(total_sec / 60.0, 2),
        "track_count": len(tracks),
        "tracks": tracks,
        "client_references": refs,
    }
    os.makedirs(SHOWCASE_DIR, exist_ok=True)
    with open(os.path.join(SHOWCASE_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"\nSHOWCASE COMPLETE: {manifest['total_minutes']} mins across {len(tracks)} tracks.")


if __name__ == "__main__":
    main()
