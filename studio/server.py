"""FastAPI server for Sutra Voice Studio."""

import io
import json
import os
import zipfile

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import pipeline
from studio import db, preflight, prepare_script, worker

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
SHOWCASE_DIR = os.path.join(BASE_DIR, "showcase_100min")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CONFIG_PATH = os.path.join(BASE_DIR, "languages.json")

db.init_db()
app = FastAPI(title="Vakuraa Voice Studio", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChunkPatch(BaseModel):
    text: str | None = None
    preset_name: str | None = None
    pace: float | None = None
    temperature: float | None = None
    pause_ms: int | None = None


class RegenRequest(BaseModel):
    admin_override: bool = False


class GlossaryRequest(BaseModel):
    lang_key: str
    source_term: str
    spoken_replacement: str
    notes: str = ""


class BatchRenderRequest(BaseModel):
    episode_ids: list[int]


@app.get("/")
def serve_client_index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/admin")
def serve_admin_index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "admin.html"))


@app.get("/api/health")
def health_check() -> dict:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    return {
        "ok": True,
        "sarvam_configured": bool(os.environ.get("SARVAM_API_KEY")),
        "gemini_configured": bool(os.environ.get("GEMINI_API_KEY")),
        "ffmpeg": pipeline.find_ffmpeg() is not None,
    }


@app.get("/api/config")
def get_config() -> dict:
    cfg = pipeline.load_config(CONFIG_PATH)
    return {
        "model": cfg["model"],
        "sample_rate": cfg["sample_rate"],
        "cost_per_1k_chars_inr": cfg["cost_per_1k_chars_inr"],
        "all_speakers": cfg["all_speakers"],
        "emotion_presets": cfg["emotion_presets"],
        "languages": cfg["languages"],
        "ffmpeg_available": pipeline.find_ffmpeg() is not None,
        "capacity_target_mins_day": 1000,
    }


@app.get("/api/showcase")
def get_showcase() -> dict:
    manifest_path = os.path.join(SHOWCASE_DIR, "manifest.json")
    if not os.path.exists(manifest_path):
        return {"total_minutes": 0.0, "tracks": [], "client_references": []}
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


@app.get("/api/media/showcase/{subpath:path}")
def stream_showcase(subpath: str) -> FileResponse:
    safe_path = os.path.normpath(os.path.join(SHOWCASE_DIR, subpath))
    if not safe_path.startswith(os.path.normpath(SHOWCASE_DIR)) or not os.path.exists(safe_path):
        raise HTTPException(status_code=404, detail="Showcase file not found")
    return FileResponse(safe_path)


@app.get("/api/media/chunk/{cache_hash}")
def stream_chunk(cache_hash: str) -> FileResponse:
    p = os.path.join(worker.CACHE_DIR, f"{cache_hash}.wav")
    if not os.path.exists(p):
        raise HTTPException(status_code=404, detail="Chunk audio not rendered yet")
    return FileResponse(p, media_type="audio/wav")


@app.get("/api/media/episode/{episode_id}")
def stream_episode(episode_id: int) -> FileResponse:
    with db.get_conn() as conn:
        ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if not ep:
        raise HTTPException(status_code=404, detail="Episode not found")
    path = ep["output_mp3_path"] or ep["output_wav_path"]
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Episode not rendered yet")
    media_type = "audio/mpeg" if path.endswith(".mp3") else "audio/wav"
    return FileResponse(path, media_type=media_type, filename=os.path.basename(path))


@app.post("/api/projects/upload")
async def upload_project(
    file: UploadFile = File(...),
    lang_key: str = Form("te"),
    speaker: str = Form("shubh"),
    episode_filter: str = Form("1"),
    hook_only: bool = Form(False),
    auto_convert_llm: bool = Form(False),
) -> dict:
    cfg = pipeline.load_config(CONFIG_PATH)
    if lang_key not in cfg["languages"]:
        raise HTTPException(status_code=400, detail=f"Unsupported language key: {lang_key}")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    dest_path = os.path.join(UPLOAD_DIR, file.filename or "script.docx")
    content = await file.read()
    with open(dest_path, "wb") as f:
        f.write(content)

    working_path = dest_path
    if auto_convert_llm:
        prep_out = os.path.join(UPLOAD_DIR, f"prep_{lang_key}_{os.path.basename(dest_path)}.md")
        prepare_script.prepare_script_file(dest_path, lang_key, prep_out, episode_filter=episode_filter)
        working_path = prep_out

    raw_text = pipeline.read_script_file(working_path)
    episodes = pipeline.extract_episodes(raw_text, episode_filter)
    if not episodes:
        raise HTTPException(status_code=400, detail="No episodes found in uploaded script")

    format_type = "A" if any('"' in b for _, b in episodes) else "B"
    now = db.utc_now()
    glossary = db.list_glossary(lang_key)

    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO projects (title, course_code, source_path, format_type, created_at) VALUES (?, ?, ?, ?, ?)",
            (file.filename or "Uploaded Course", "", dest_path, format_type, now),
        )
        project_id = cur.lastrowid

        created_episodes: list[int] = []
        for ep_num, ep_body in episodes:
            sections = pipeline.extract_sections(ep_body)
            if hook_only:
                sections = sections[:1]
            plan = pipeline.build_emotion_plan(sections, cfg["emotion_presets"])
            total_chars = sum(len(b.text) for b in plan)

            ep_cur = conn.execute(
                """
                INSERT INTO episodes
                    (project_id, ep_num, lang_key, speaker, status, hook_only, total_chars, updated_at)
                VALUES (?, ?, ?, ?, 'PREPPED', ?, ?, ?)
                """,
                (project_id, ep_num, lang_key, speaker, 1 if hook_only else 0, total_chars, now),
            )
            ep_id = ep_cur.lastrowid
            created_episodes.append(ep_id)

            for seq, beat in enumerate(plan):
                flags = preflight.scan_preflight(beat.text, lang_key, glossary)
                conn.execute(
                    """
                    INSERT INTO chunks
                        (episode_id, seq_idx, section_title, preset_name, text, pace, temperature, pause_ms, preflight_flags_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ep_id,
                        seq,
                        beat.label,
                        beat.label.split(" - ")[0],
                        beat.text,
                        beat.pace,
                        beat.temperature,
                        beat.pause_ms,
                        json.dumps(flags),
                    ),
                )

    return {
        "project_id": project_id,
        "format_type": format_type,
        "episode_ids": created_episodes,
    }


def _needs_translation_or_cleanup(raw_text: str, lang_key: str) -> bool:
    """Detect if uploaded script is Romanized or in a different script than lang_key."""
    sample = raw_text[:1500]
    tokens = [t for t in sample.split() if any(c.isalpha() for c in t)]
    if not tokens:
        return False
    ascii_ratio = sum(1 for t in tokens if t.isascii()) / len(tokens)
    if ascii_ratio > 0.60:
        return True
    if lang_key != "te" and any(0x0C00 <= ord(c) <= 0x0C7F for c in sample):
        return True
    return False


@app.post("/api/client/generate")
async def client_generate(
    file: UploadFile = File(...),
    lang_key: str = Form("te"),
    speaker: str = Form("shubh"),
    instructions: str = Form(""),
    episode_filter: str = Form("1"),
    hook_only: bool = Form(False),
    auto_render: bool = Form(False),
) -> dict:
    """Translate & prepare script into lines first; audio is generated only when requested."""
    cfg = pipeline.load_config(CONFIG_PATH)
    if lang_key not in cfg["languages"]:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {lang_key}")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    dest_path = os.path.join(UPLOAD_DIR, file.filename or "script.docx")
    content = await file.read()
    with open(dest_path, "wb") as f:
        f.write(content)

    raw_initial = pipeline.read_script_file(dest_path)
    working_path = dest_path
    try:
        if _needs_translation_or_cleanup(raw_initial, lang_key) or instructions.strip():
            prep_out = os.path.join(UPLOAD_DIR, f"client_{lang_key}_{os.path.basename(dest_path)}.md")
            prepare_script.prepare_script_file(
                dest_path,
                lang_key,
                prep_out,
                episode_filter=episode_filter,
                custom_instructions=instructions,
            )
            working_path = prep_out
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Script preparation failed: {exc}") from exc

    raw_text = pipeline.read_script_file(working_path)
    episodes = pipeline.extract_episodes(raw_text, episode_filter)
    if not episodes:
        raise HTTPException(status_code=400, detail="Could not find any episodes in this file.")

    format_type = "A" if any('"' in b for _, b in episodes) else "B"
    now = db.utc_now()
    glossary = db.list_glossary(lang_key)

    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO projects (title, course_code, source_path, format_type, created_at) VALUES (?, ?, ?, ?, ?)",
            (file.filename or "Voiceover Project", "", dest_path, format_type, now),
        )
        project_id = cur.lastrowid
        ep_ids: list[int] = []
        job_ids: list[int] = []
        for ep_num, ep_body in episodes:
            sections = pipeline.extract_sections(ep_body)
            if hook_only:
                sections = sections[:1]
            plan = pipeline.build_emotion_plan(sections, cfg["emotion_presets"])
            total_chars = sum(len(b.text) for b in plan)
            ep_cur = conn.execute(
                """
                INSERT INTO episodes
                    (project_id, ep_num, lang_key, speaker, status, hook_only, total_chars, updated_at)
                VALUES (?, ?, ?, ?, 'PREPPED', ?, ?, ?)
                """,
                (project_id, ep_num, lang_key, speaker, 1 if hook_only else 0, total_chars, now),
            )
            ep_id = ep_cur.lastrowid
            ep_ids.append(ep_id)
            for seq, beat in enumerate(plan):
                flags = preflight.scan_preflight(beat.text, lang_key, glossary)
                conn.execute(
                    """
                    INSERT INTO chunks
                        (episode_id, seq_idx, section_title, preset_name, text, pace, temperature, pause_ms, preflight_flags_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ep_id,
                        seq,
                        beat.label,
                        beat.label.split(" - ")[0],
                        beat.text,
                        beat.pace,
                        beat.temperature,
                        beat.pause_ms,
                        json.dumps(flags),
                    ),
                )

    if auto_render:
        for eid in ep_ids:
            job_ids.append(worker.enqueue_episode_render(eid))

    return {"project_id": project_id, "episode_ids": ep_ids, "job_ids": job_ids}


@app.get("/api/projects")
def list_projects() -> dict:
    with db.get_conn() as conn:
        projs = [dict(r) for r in conn.execute("SELECT * FROM projects ORDER BY id DESC").fetchall()]
        eps = [dict(r) for r in conn.execute("SELECT * FROM episodes ORDER BY id DESC").fetchall()]
    return {"projects": projs, "episodes": eps}


@app.get("/api/episodes/{episode_id}")
def get_episode(episode_id: int) -> dict:
    with db.get_conn() as conn:
        ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if not ep:
            raise HTTPException(status_code=404, detail="Episode not found")
        chunks = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM chunks WHERE episode_id = ? ORDER BY seq_idx ASC", (episode_id,)
            ).fetchall()
        ]
        job_row = conn.execute(
            "SELECT * FROM jobs WHERE target_id = ? ORDER BY id DESC LIMIT 1", (episode_id,)
        ).fetchone()
    for c in chunks:
        c["preflight_flags"] = db.parse_flags(c["preflight_flags_json"])
    ep_dict = dict(ep)
    ep_dict["retake_ratio"] = round(ep_dict["regen_chars"] / max(ep_dict["total_chars"], 1), 3)
    return {
        "episode": ep_dict,
        "chunks": chunks,
        "latest_job": dict(job_row) if job_row else None,
    }


@app.patch("/api/chunks/{chunk_id}")
def update_chunk(chunk_id: int, body: ChunkPatch) -> dict:
    with db.get_conn() as conn:
        chunk = conn.execute("SELECT * FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if not chunk:
            raise HTTPException(status_code=404, detail="Chunk not found")
        ep = conn.execute("SELECT * FROM episodes WHERE id = ?", (chunk["episode_id"],)).fetchone()

        new_text = body.text if body.text is not None else chunk["text"]
        new_preset = body.preset_name if body.preset_name is not None else chunk["preset_name"]
        new_pace = body.pace if body.pace is not None else chunk["pace"]
        new_temp = body.temperature if body.temperature is not None else chunk["temperature"]
        new_pause = body.pause_ms if body.pause_ms is not None else chunk["pause_ms"]

        glossary = db.list_glossary(ep["lang_key"])
        flags = preflight.scan_preflight(new_text, ep["lang_key"], glossary)

        conn.execute(
            """
            UPDATE chunks
            SET text = ?, preset_name = ?, pace = ?, temperature = ?, pause_ms = ?,
                status = 'DIRTY', preflight_flags_json = ?
            WHERE id = ?
            """,
            (new_text, new_preset, new_pace, new_temp, new_pause, json.dumps(flags), chunk_id),
        )
        updated = dict(conn.execute("SELECT * FROM chunks WHERE id = ?", (chunk_id,)).fetchone())
    updated["preflight_flags"] = flags
    return updated


@app.post("/api/chunks/{chunk_id}/regenerate")
def api_regenerate_chunk(chunk_id: int, req: RegenRequest) -> dict:
    try:
        return worker.regenerate_single_chunk(chunk_id, admin_override=req.admin_override)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/episodes/{episode_id}/render")
def api_render_episode(episode_id: int) -> dict:
    job_id = worker.enqueue_episode_render(episode_id)
    return {"job_id": job_id, "episode_id": episode_id, "status": "QUEUED"}


@app.post("/api/episodes/{episode_id}/approve")
def api_approve_episode(episode_id: int) -> dict:
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE episodes SET status = 'APPROVED', updated_at = ? WHERE id = ?",
            (db.utc_now(), episode_id),
        )
    return {"episode_id": episode_id, "status": "APPROVED"}


@app.post("/api/batch/render")
def api_batch_render(req: BatchRenderRequest) -> dict:
    job_ids = [worker.enqueue_episode_render(eid) for eid in req.episode_ids]
    return {"job_ids": job_ids, "count": len(job_ids)}


@app.get("/api/jobs")
def list_jobs() -> dict:
    with db.get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 40").fetchall()]
    return {"jobs": rows}


@app.get("/api/export/zip")
def export_approved_zip() -> StreamingResponse:
    with db.get_conn() as conn:
        eps = conn.execute(
            "SELECT * FROM episodes WHERE status = 'APPROVED' AND (output_mp3_path != '' OR output_wav_path != '')"
        ).fetchall()
    if not eps:
        raise HTTPException(status_code=404, detail="No approved episodes with rendered audio found")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for ep in eps:
            path = ep["output_mp3_path"] or ep["output_wav_path"]
            if path and os.path.exists(path):
                arcname = f"{ep['lang_key']}/{os.path.basename(path)}"
                zf.write(path, arcname=arcname)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=vakuraa_approved_audio.zip"},
    )


@app.get("/api/glossary")
def api_list_glossary(lang_key: str | None = None) -> dict:
    return {"entries": db.list_glossary(lang_key)}


@app.post("/api/glossary")
def api_upsert_glossary(req: GlossaryRequest) -> dict:
    entry = db.upsert_glossary(req.lang_key, req.source_term, req.spoken_replacement, req.notes)
    return {"entry": entry}


@app.get("/api/dashboard")
def api_dashboard() -> dict:
    cfg = pipeline.load_config(CONFIG_PATH)
    return db.get_dashboard_stats(float(cfg.get("cost_per_1k_chars_inr", 3.0)))
