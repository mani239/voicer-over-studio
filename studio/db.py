"""SQLite persistence layer for Sutra Voice Studio."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import sqlite3
from typing import Iterator

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "studio_data.db")


def utc_now() -> str:
    """Return ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_conn(db_path: str = DB_PATH) -> Iterator[sqlite3.Connection]:
    """Yield a WAL-enabled SQLite connection with Row factory."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: str = DB_PATH) -> None:
    """Create all Studio tables if they do not exist."""
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                course_code TEXT DEFAULT '',
                source_path TEXT DEFAULT '',
                format_type TEXT DEFAULT 'A',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                ep_num INTEGER NOT NULL,
                lang_key TEXT NOT NULL,
                speaker TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'DRAFT',
                hook_only INTEGER NOT NULL DEFAULT 0,
                total_chars INTEGER NOT NULL DEFAULT 0,
                regen_chars INTEGER NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 0.0,
                output_mp3_path TEXT DEFAULT '',
                output_wav_path TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
                seq_idx INTEGER NOT NULL,
                section_title TEXT DEFAULT '',
                preset_name TEXT DEFAULT 'HOOK',
                text TEXT NOT NULL,
                pace REAL NOT NULL DEFAULT 1.0,
                temperature REAL NOT NULL DEFAULT 0.75,
                pause_ms INTEGER NOT NULL DEFAULT 450,
                cache_hash TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'PENDING',
                preflight_flags_json TEXT DEFAULT '[]',
                regen_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_type TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'QUEUED',
                progress_done INTEGER NOT NULL DEFAULT 0,
                progress_total INTEGER NOT NULL DEFAULT 0,
                error_msg TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                finished_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS glossary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lang_key TEXT NOT NULL,
                source_term TEXT NOT NULL,
                spoken_replacement TEXT NOT NULL,
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(lang_key, source_term)
            );

            CREATE TABLE IF NOT EXISTS usage_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                lang_key TEXT NOT NULL,
                episode_id INTEGER NOT NULL,
                chunk_id INTEGER NOT NULL,
                chars_billed INTEGER NOT NULL,
                cache_hit INTEGER NOT NULL DEFAULT 0,
                est_cost_inr REAL NOT NULL DEFAULT 0.0,
                event_type TEXT NOT NULL DEFAULT 'INITIAL'
            );
            """
        )


def list_glossary(lang_key: str | None = None, db_path: str = DB_PATH) -> list[dict]:
    """Return glossary rows optionally filtered by language."""
    with get_conn(db_path) as conn:
        if lang_key:
            rows = conn.execute(
                "SELECT * FROM glossary WHERE lang_key = ? ORDER BY LENGTH(source_term) DESC",
                (lang_key,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM glossary ORDER BY lang_key, LENGTH(source_term) DESC"
            ).fetchall()
    return [dict(r) for r in rows]


def upsert_glossary(
    lang_key: str,
    source_term: str,
    spoken_replacement: str,
    notes: str = "",
    db_path: str = DB_PATH,
) -> dict:
    """Insert or update a pronunciation glossary entry."""
    now = utc_now()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO glossary (lang_key, source_term, spoken_replacement, notes, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(lang_key, source_term) DO UPDATE SET
                spoken_replacement = excluded.spoken_replacement,
                notes = excluded.notes
            """,
            (lang_key, source_term.strip(), spoken_replacement.strip(), notes.strip(), now),
        )
        row = conn.execute(
            "SELECT * FROM glossary WHERE lang_key = ? AND source_term = ?",
            (lang_key, source_term.strip()),
        ).fetchone()
    return dict(row)


def record_ledger(
    lang_key: str,
    episode_id: int,
    chunk_id: int,
    chars_billed: int,
    cache_hit: bool,
    cost_per_1k_inr: float,
    event_type: str = "INITIAL",
    db_path: str = DB_PATH,
) -> None:
    """Record a single chunk synthesis or cache-hit event."""
    est_cost = 0.0 if cache_hit else round((chars_billed / 1000.0) * cost_per_1k_inr, 4)
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO usage_ledger
                (timestamp, lang_key, episode_id, chunk_id, chars_billed, cache_hit, est_cost_inr, event_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now(),
                lang_key,
                episode_id,
                chunk_id,
                0 if cache_hit else chars_billed,
                1 if cache_hit else 0,
                est_cost,
                event_type,
            ),
        )


def get_dashboard_stats(cost_per_1k_inr: float = 3.0, db_path: str = DB_PATH) -> dict:
    """Compute throughput, QA funnel, cache savings, and retake metrics."""
    with get_conn(db_path) as conn:
        status_rows = conn.execute(
            "SELECT lang_key, status, COUNT(*) as cnt, SUM(duration_sec) as dur "
            "FROM episodes GROUP BY lang_key, status"
        ).fetchall()
        ledger = conn.execute(
            "SELECT COUNT(*) as total_events, "
            "SUM(cache_hit) as cache_hits, "
            "SUM(chars_billed) as chars_billed, "
            "SUM(est_cost_inr) as total_cost "
            "FROM usage_ledger"
        ).fetchone()
        saved_row = conn.execute(
            "SELECT SUM(LENGTH(c.text)) as saved_chars "
            "FROM usage_ledger u JOIN chunks c ON u.chunk_id = c.id "
            "WHERE u.cache_hit = 1"
        ).fetchone()
        regen_rows = conn.execute(
            "SELECT id, ep_num, lang_key, total_chars, regen_chars, duration_sec, status "
            "FROM episodes ORDER BY id DESC LIMIT 30"
        ).fetchall()

    saved_chars = (saved_row["saved_chars"] or 0) if saved_row else 0
    saved_inr = round((saved_chars / 1000.0) * cost_per_1k_inr, 2)

    return {
        "by_lang_status": [dict(r) for r in status_rows],
        "ledger": {
            "total_events": ledger["total_events"] or 0,
            "cache_hits": ledger["cache_hits"] or 0,
            "chars_billed": ledger["chars_billed"] or 0,
            "total_cost_inr": round(ledger["total_cost"] or 0.0, 2),
            "saved_chars": saved_chars,
            "saved_inr": saved_inr,
        },
        "recent_episodes": [dict(r) for r in regen_rows],
    }


def parse_flags(flags_json: str) -> list[dict]:
    """Safely decode preflight flags JSON."""
    try:
        return json.loads(flags_json or "[]")
    except Exception:
        return []
