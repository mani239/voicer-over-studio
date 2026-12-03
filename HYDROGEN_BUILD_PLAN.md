# Sutra Voice Studio — Hydrogen Build Plan (Workspace Reference)

See full approved artifact at:
`C:\Users\chand\.gemini\antigravity\brain\aae8573d-efe7-46fd-8099-9f70760fc252\implementation_plan.md`

## Quick Build Summary for Hydrogen
- **Target Capacity:** `1,000 mins/day` (~30,000 mins/month across 5 primary Indian languages: `te`, `hi`, `ta`, `kn`, `gu`; `ml`/`mr`/`bn` also ready in `languages.json`).
- **Showcase Deliverable:** `100 minutes` of mastered audio (`-14 LUFS`, `48 kHz`, `192 kbps`, `Mono` MP3) in `showcase_100min/` + interactive Web Studio UI.
- **Locked Engine:** Sarvam AI `bulbul:v3` (reusing `pipeline.py` + `languages.json` + installed FFmpeg 9.1).
- **API Keys (set in `.env`):**
  - `SARVAM_API_KEY=<your-sarvam-key>`
  - `GEMINI_API_KEY=<your-gemini-key>`
- **Client Source Folder:** `C:\Users\chand\Downloads\drive-download-20261203T095201Z-1-001` (4 courses + 8 reference `.mp3.mpeg` files).
- **Build Sequence:**
  1. Update `.env` & install `fastapi`, `uvicorn`, `python-multipart`, `google-genai`.
  2. Build `studio/db.py`, `studio/preflight.py`, `studio/prepare_script.py`, `studio/worker.py`, `studio/server.py`.
  3. Build `studio/static/{index.html,styles.css,app.js}` (4 Tabs: 100-Min Showcase + A/B Player, Beat Editor with Single-Chunk Regen & Glossary, Batch Queue, Ops/Margin Dashboard with "Hide Internal Costs" toggle).
  4. Build & run `build_showcase.py` (using `prepare_script.py` + `GEMINI_API_KEY` for script conversion) to produce `>= 100 mins` across Course 1 (all 15 eps Telugu, ~45m), Courses 2–4 (Telugu multi-format, ~28m), and 5-language proof (`te, hi, ta, kn, gu`, ~27m).
  5. Verify with `ffprobe` (`48000 Hz`, `192 kbps`, `mono`), chunk-cache hit test, regen-cap test, and live UI check on `http://localhost:8000`.
