"""Concurrent TTS worker pool, rate limiter, and 20% retake margin guard."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time

import pipeline
from studio import db, preflight

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(BASE_DIR, ".cache", "chunks")
OUTPUT_DIR = os.path.join(BASE_DIR, "output_studio")
CONFIG_PATH = os.path.join(BASE_DIR, "languages.json")

MAX_WORKERS = 8
MAX_REQ_PER_SEC = 4.0
RETAKE_WARN_RATIO = 0.15
RETAKE_HARD_CAP_RATIO = 0.25


class TokenBucket:
    """Thread-safe rate limiter to keep concurrent workers below Sarvam 429 limits."""

    def __init__(self, rate_per_sec: float) -> None:
        self.interval = 1.0 / max(rate_per_sec, 0.1)
        self._lock = threading.Lock()
        self._next_slot = time.monotonic()

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            if wait > 0:
                self._next_slot += self.interval
            else:
                self._next_slot = now + self.interval
                wait = 0.0
        if wait > 0:
            time.sleep(wait)


_RATE_LIMITER = TokenBucket(MAX_REQ_PER_SEC)


def _get_api_key_and_cfg() -> tuple[str, dict]:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(BASE_DIR, ".env"))
    api_key = os.environ.get("SARVAM_API_KEY", "")
    if not api_key:
        raise RuntimeError("Missing SARVAM_API_KEY in .env")
    return api_key, pipeline.load_config(CONFIG_PATH)


def regenerate_single_chunk(chunk_id: int, admin_override: bool = False) -> dict:
    """Regenerate one chunk with glossary auto-apply, cache, and 20% retake guard."""
    api_key, cfg = _get_api_key_and_cfg()
    cost_per_1k = float(cfg.get("cost_per_1k_chars_inr", 3.0))

    with db.get_conn() as conn:
        chunk = conn.execute("SELECT * FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if not chunk:
            raise ValueError(f"Chunk {chunk_id} not found")
        ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (chunk["episode_id"],)).fetchone()

    total_chars = max(ep["total_chars"], 1)
    projected_ratio = (ep["regen_chars"] + len(chunk["text"])) / total_chars
    if projected_ratio >= RETAKE_HARD_CAP_RATIO and not admin_override:
        raise PermissionError(
            f"Retake cap reached ({int(projected_ratio * 100)}% >= 25%). Enable Admin Override to proceed."
        )

    glossary = db.list_glossary(ep["lang_key"])
    spoken_text = preflight.apply_glossary(chunk["text"], glossary)
    beat = pipeline.BeatChunk(
        section_idx=0,
        label=chunk["preset_name"],
        text=spoken_text,
        pace=float(chunk["pace"]),
        temperature=float(chunk["temperature"]),
        pause_ms=int(chunk["pause_ms"]),
    )
    lang_code = cfg["languages"][ep["lang_key"]]["code"]
    cache_hash = pipeline.chunk_cache_key(
        cfg["model"], lang_code, ep["speaker"], int(cfg["sample_rate"]), beat
    )

    _RATE_LIMITER.acquire()
    _, cache_hit = pipeline.fetch_tts_wav_bytes(
        api_key=api_key,
        model=cfg["model"],
        lang_code=lang_code,
        speaker=ep["speaker"],
        sample_rate=int(cfg["sample_rate"]),
        beat=beat,
        cache_dir=CACHE_DIR,
        use_cache=True,
    )

    event_type = "REGEN" if chunk["regen_count"] > 0 or chunk["status"] == "READY" else "INITIAL"
    db.record_ledger(
        lang_key=ep["lang_key"],
        episode_id=ep["id"],
        chunk_id=chunk["id"],
        chars_billed=len(spoken_text),
        cache_hit=cache_hit,
        cost_per_1k_inr=cost_per_1k,
        event_type=event_type,
    )

    with db.get_conn() as conn:
        conn.execute(
            "UPDATE chunks SET cache_hash = ?, status = 'READY', regen_count = regen_count + 1 WHERE id = ?",
            (cache_hash, chunk_id),
        )
        if not cache_hit and event_type == "REGEN":
            conn.execute(
                "UPDATE episodes SET regen_chars = regen_chars + ?, updated_at = ? WHERE id = ?",
                (len(spoken_text), db.utc_now(), ep["id"]),
            )

    warning = None
    if projected_ratio >= RETAKE_WARN_RATIO:
        warning = f"Retake budget at {int(projected_ratio * 100)}% of episode chars"

    return {
        "chunk_id": chunk_id,
        "cache_hash": cache_hash,
        "cache_hit": cache_hit,
        "chars_billed": 0 if cache_hit else len(spoken_text),
        "warning": warning,
    }


def render_episode(episode_id: int, job_id: int | None = None, workers: int = MAX_WORKERS) -> dict:
    """Render all chunks of an episode concurrently, stitch WAV, and master 48kHz Mono MP3."""
    api_key, cfg = _get_api_key_and_cfg()
    cost_per_1k = float(cfg.get("cost_per_1k_chars_inr", 3.0))
    ffmpeg_bin = pipeline.find_ffmpeg()

    with db.get_conn() as conn:
        ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if not ep:
            raise ValueError(f"Episode {episode_id} not found")
        chunks = conn.execute(
            "SELECT * FROM chunks WHERE episode_id = ? ORDER BY seq_idx ASC", (episode_id,)
        ).fetchall()
        if job_id:
            conn.execute(
                "UPDATE jobs SET status = 'RUNNING', progress_total = ? WHERE id = ?",
                (len(chunks), job_id),
            )

    lang_key = ep["lang_key"]
    lang_code = cfg["languages"][lang_key]["code"]
    glossary = db.list_glossary(lang_key)
    progress_lock = threading.Lock()
    done_count = 0

    def _process_one(c_row) -> tuple[int, bytes, int, str, bool, int]:
        nonlocal done_count
        spoken_text = preflight.apply_glossary(c_row["text"], glossary)
        beat = pipeline.BeatChunk(
            section_idx=0,
            label=c_row["preset_name"],
            text=spoken_text,
            pace=float(c_row["pace"]),
            temperature=float(c_row["temperature"]),
            pause_ms=int(c_row["pause_ms"]),
        )
        c_hash = pipeline.chunk_cache_key(
            cfg["model"], lang_code, ep["speaker"], int(cfg["sample_rate"]), beat
        )
        _RATE_LIMITER.acquire()
        wav_bytes, hit = pipeline.fetch_tts_wav_bytes(
            api_key=api_key,
            model=cfg["model"],
            lang_code=lang_code,
            speaker=ep["speaker"],
            sample_rate=int(cfg["sample_rate"]),
            beat=beat,
            cache_dir=CACHE_DIR,
            use_cache=True,
        )
        db.record_ledger(
            lang_key=lang_key,
            episode_id=episode_id,
            chunk_id=c_row["id"],
            chars_billed=len(spoken_text),
            cache_hit=hit,
            cost_per_1k_inr=cost_per_1k,
            event_type="INITIAL",
        )
        if job_id:
            with progress_lock:
                done_count += 1
                with db.get_conn() as conn:
                    conn.execute("UPDATE jobs SET progress_done = ? WHERE id = ?", (done_count, job_id))
        return c_row["id"], wav_bytes, int(c_row["pause_ms"]), c_hash, hit, len(spoken_text)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_process_one, chunks))

    wav_pairs = [(wb, pms) for _, wb, pms, _, _, _ in results]
    ep_dir = os.path.join(OUTPUT_DIR, f"proj_{ep['project_id']}", lang_key)
    suffix = "_hook" if ep["hook_only"] else ""
    out_wav = os.path.join(ep_dir, f"Ep{ep['ep_num']:02d}{suffix}_{lang_key}_{ep['speaker']}.wav")
    duration_sec = pipeline.stitch_wavs(wav_pairs, out_wav)

    out_mp3 = ""
    if ffmpeg_bin:
        out_mp3 = out_wav.replace(".wav", ".mp3")
        pipeline.master_to_client_mp3(ffmpeg_bin, out_wav, out_mp3)

    with db.get_conn() as conn:
        for cid, _, _, c_hash, _, _ in results:
            conn.execute("UPDATE chunks SET cache_hash = ?, status = 'READY' WHERE id = ?", (c_hash, cid))
        conn.execute(
            """
            UPDATE episodes
            SET status = 'IN_QA', duration_sec = ?, output_wav_path = ?, output_mp3_path = ?, updated_at = ?
            WHERE id = ?
            """,
            (duration_sec, out_wav, out_mp3, db.utc_now(), episode_id),
        )
        if job_id:
            conn.execute(
                "UPDATE jobs SET status = 'DONE', progress_done = ?, finished_at = ? WHERE id = ?",
                (len(chunks), db.utc_now(), job_id),
            )

    hits = sum(1 for r in results if r[4])
    billed = sum(r[5] for r in results if not r[4])
    return {
        "episode_id": episode_id,
        "duration_sec": duration_sec,
        "output_mp3_path": out_mp3,
        "output_wav_path": out_wav,
        "cache_hits": hits,
        "api_calls": len(results) - hits,
        "chars_billed": billed,
    }


def enqueue_episode_render(episode_id: int) -> int:
    """Create a background job to render an episode and start it on a daemon thread."""
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (job_type, target_id, status, created_at) VALUES ('EPISODE', ?, 'QUEUED', ?)",
            (episode_id, db.utc_now()),
        )
        job_id = cur.lastrowid

    def _runner() -> None:
        try:
            render_episode(episode_id, job_id=job_id)
        except Exception as exc:
            with db.get_conn() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'FAILED', error_msg = ?, finished_at = ? WHERE id = ?",
                    (str(exc), db.utc_now(), job_id),
                )

    threading.Thread(target=_runner, daemon=True).start()
    return int(job_id)
