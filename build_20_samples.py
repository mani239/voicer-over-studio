"""Generate Episode 1 ~1-min Hook samples: 2 Male + 2 Female across all 5 languages."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_showcase as bs
import pipeline

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SHOWCASE_DIR = os.path.join(BASE_DIR, "showcase_100min")
CACHE_DIR = os.path.join(BASE_DIR, ".cache", "chunks")
CONFIG_PATH = os.path.join(BASE_DIR, "languages.json")

SCRIPTS = {
    "te": os.path.join(BASE_DIR, "SUTRA-INS-02_Telugu_Master_Script.md"),
    "hi": os.path.join(BASE_DIR, "scripts", "course1_hi_ep1_3.md"),
    "ta": os.path.join(BASE_DIR, "scripts", "course1_ta_ep1_2.md"),
    "kn": os.path.join(BASE_DIR, "scripts", "course1_kn_ep1_2.md"),
    "gu": os.path.join(BASE_DIR, "scripts", "course1_gu_ep1_3.md"),
}
VOICES = [
    ("shubh", "Male"),
    ("rahul", "Male"),
    ("pooja", "Female"),
    ("ritu", "Female"),
]


def render_hook_mp3(
    api_key: str,
    cfg: dict,
    ffmpeg_bin: str,
    ffprobe_bin: str | None,
    script_path: str,
    lang_key: str,
    speaker: str,
    out_mp3: str,
) -> float:
    if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 10000:
        return bs.probe_duration_sec(ffprobe_bin, out_mp3)

    text = pipeline.read_script_file(script_path)
    _, ep_body = pipeline.extract_episodes(text, "1")[0]
    sections = pipeline.extract_sections(ep_body)[:1]  # Hook only (~45-60s)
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

    with ThreadPoolExecutor(max_workers=6) as pool:
        wav_pairs = list(pool.map(_run_chunk, plan))

    os.makedirs(os.path.dirname(out_mp3), exist_ok=True)
    tmp_wav = out_mp3.replace(".mp3", ".wav")
    pipeline.stitch_wavs(wav_pairs, tmp_wav)
    pipeline.master_to_client_mp3(ffmpeg_bin, tmp_wav, out_mp3)
    os.remove(tmp_wav)
    return bs.probe_duration_sec(ffprobe_bin, out_mp3)


def main() -> None:
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    api_key = os.environ["SARVAM_API_KEY"]
    cfg = pipeline.load_config(CONFIG_PATH)
    ffmpeg_bin = pipeline.find_ffmpeg()
    ffprobe_bin = bs.find_ffprobe()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg not found")

    sample_tracks: list[dict] = []
    for lk, spath in SCRIPTS.items():
        lang_name = cfg["languages"][lk]["name"]
        for spk, gender in VOICES:
            rel = f"samples_5lang/{lk}_ep01_hook_{spk}.mp3"
            out_mp3 = os.path.join(SHOWCASE_DIR, rel)
            dur = render_hook_mp3(api_key, cfg, ffmpeg_bin, ffprobe_bin, spath, lk, spk, out_mp3)
            sample_tracks.append(
                {
                    "course_id": 1,
                    "title": f"{lang_name} — {spk.title()} ({gender}) 1-Min Sample",
                    "lang_key": lk,
                    "speaker": spk,
                    "episode": 1,
                    "rel_path": rel,
                    "duration_sec": dur,
                }
            )
            print(f"[SAMPLE] {lk}/{spk} ({gender}) -> {dur}s", flush=True)

    # Merge with existing showcase tracks (putting the 20 1-min samples first!)
    manifest_path = os.path.join(SHOWCASE_DIR, "manifest.json")
    existing_tracks = []
    refs = []
    if os.path.exists(manifest_path):
        old = json.load(open(manifest_path, "r", encoding="utf-8"))
        existing_tracks = [t for t in old.get("tracks", []) if not t["rel_path"].startswith("samples_5lang/")]
        refs = old.get("client_references", [])
    if not refs:
        refs = bs.copy_client_references(ffprobe_bin)

    all_tracks = sample_tracks + existing_tracks
    total_mins = round(sum(t["duration_sec"] for t in all_tracks) / 60.0, 2)
    manifest = {
        "total_minutes": total_mins,
        "track_count": len(all_tracks),
        "tracks": all_tracks,
        "client_references": refs,
    }
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"DONE: {len(sample_tracks)} new 1-min samples | Total showcase: {total_mins} mins ({len(all_tracks)} tracks)")


if __name__ == "__main__":
    main()
