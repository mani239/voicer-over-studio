const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

let currentEpisodeId = null;
let showcaseData = { total_minutes: 0, tracks: [], client_references: [] };

// Tab switching
$$(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".tab").forEach((b) => b.classList.remove("active"));
    $$(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`#tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "queue") loadJobs();
    if (btn.dataset.tab === "dashboard") loadDashboard();
  });
});

$("#client-mode-toggle").addEventListener("change", (e) => {
  document.body.classList.toggle("client-demo", e.target.checked);
});

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

async function init() {
  const cfg = await api("/api/config");
  $("#ffmpeg-badge").textContent = cfg.ffmpeg_available
    ? "FFmpeg 9.1: Ready (-14 LUFS · 48kHz MP3)"
    : "FFmpeg: Not found (WAV only)";
  await loadShowcase();
  await loadProjects();
  await loadGlossary();
}

async function loadShowcase() {
  showcaseData = await api("/api/showcase");
  $("#sc-total-mins").textContent = Number(showcaseData.total_minutes || 0).toFixed(1);
  $("#sc-track-count").textContent = (showcaseData.tracks || []).length;
  renderShowcase();
}

function renderShowcase() {
  const lang = $("#sc-lang-filter").value;
  const course = $("#sc-course-filter").value;
  const tracks = (showcaseData.tracks || []).filter(
    (t) => (lang === "all" || t.lang_key === lang) && (course === "all" || String(t.course_id) === course)
  );
  $("#showcase-list").innerHTML = tracks.length
    ? tracks
        .map(
          (t) => `
      <div class="track-item">
        <div class="track-top">
          <strong>${t.title}</strong>
          <span class="badge ok">${t.lang_key.toUpperCase()} · ${t.speaker} · ${t.duration_sec}s</span>
        </div>
        <audio controls preload="none" src="/api/media/showcase/${encodeURI(t.rel_path)}"></audio>
      </div>`
        )
        .join("")
    : '<p class="muted small">No showcase tracks match this filter yet.</p>';

  const refs = (showcaseData.client_references || []).filter(
    (r) => course === "all" || String(r.course_id) === course
  );
  $("#reference-list").innerHTML = refs.length
    ? refs
        .map(
          (r) => `
      <div class="track-item">
        <div class="track-top">
          <strong>${r.title}</strong>
          <span class="badge">Client Ref · ${r.duration_sec}s</span>
        </div>
        <audio controls preload="none" src="/api/media/showcase/${encodeURI(r.rel_path)}"></audio>
      </div>`
        )
        .join("")
    : '<p class="muted small">No reference clips found.</p>';
}

$("#sc-lang-filter").addEventListener("change", renderShowcase);
$("#sc-course-filter").addEventListener("change", renderShowcase);

async function loadProjects() {
  const data = await api("/api/projects");
  const sel = $("#episode-select");
  sel.innerHTML = data.episodes.length
    ? data.episodes
        .map(
          (e) =>
            `<option value="${e.id}">Ep ${e.ep_num} [${e.lang_key}/${e.speaker}] — ${e.status}</option>`
        )
        .join("")
    : '<option value="">Upload a script to begin</option>';
  if (data.episodes.length) {
    currentEpisodeId = currentEpisodeId || data.episodes[0].id;
    sel.value = currentEpisodeId;
    await loadEpisode(currentEpisodeId);
  }
}

$("#episode-select").addEventListener("change", (e) => {
  if (e.target.value) loadEpisode(Number(e.target.value));
});

async function loadEpisode(epId) {
  currentEpisodeId = epId;
  const data = await api(`/api/episodes/${epId}`);
  const ep = data.episode;
  $("#ep-status-badge").textContent = ep.status;
  $("#ep-meta").textContent = `${ep.total_chars} chars · Retakes: ${Math.round(ep.retake_ratio * 100)}%`;

  if (ep.output_mp3_path || ep.output_wav_path) {
    $("#ep-audio-bar").style.display = "block";
    $("#ep-player").src = `/api/media/episode/${ep.id}?t=${Date.now()}`;
    $("#btn-download-ep").style.display = "inline-block";
    $("#btn-download-ep").href = `/api/media/episode/${ep.id}`;
  } else {
    $("#ep-audio-bar").style.display = "none";
    $("#btn-download-ep").style.display = "none";
  }

  $("#chunks-container").innerHTML = data.chunks
    .map((c) => {
      const flags = (c.preflight_flags || [])
        .map((f) => `<span class="badge ${f.severity === "error" ? "error" : "warn"}">${f.code}: ${f.detail}</span>`)
        .join(" ");
      const audioBtn = c.cache_hash
        ? `<audio controls preload="none" src="/api/media/chunk/${c.cache_hash}" style="height:30px"></audio>`
        : '<span class="muted small">Not rendered yet</span>';
      return `
      <div class="chunk-card" data-cid="${c.id}">
        <div class="chunk-head">
          <strong>#${c.seq_idx + 1} · ${c.section_title || c.preset_name}</strong>
          <div>${flags} <span class="badge ${c.status === "READY" ? "ok" : ""}">${c.status}</span></div>
        </div>
        <textarea class="chunk-text">${c.text}</textarea>
        <div class="chunk-controls">
          <label>Pace <input type="number" step="0.02" min="0.5" max="1.8" class="c-pace" value="${c.pace}"></label>
          <label>Temp <input type="number" step="0.05" min="0.1" max="1.0" class="c-temp" value="${c.temperature}"></label>
          <label>Pause ms <input type="number" step="50" min="0" max="3000" class="c-pause" value="${c.pause_ms}"></label>
          <button class="btn" onclick="saveChunk(${c.id}, this)">Save Text</button>
          <button class="btn primary" onclick="regenChunk(${c.id}, this)">Regenerate 1 Chunk</button>
          ${audioBtn}
        </div>
      </div>`;
    })
    .join("");
}

window.saveChunk = async (cid, btn) => {
  const card = btn.closest(".chunk-card");
  await api(`/api/chunks/${cid}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      text: card.querySelector(".chunk-text").value,
      pace: Number(card.querySelector(".c-pace").value),
      temperature: Number(card.querySelector(".c-temp").value),
      pause_ms: Number(card.querySelector(".c-pause").value),
    }),
  });
  await loadEpisode(currentEpisodeId);
};

window.regenChunk = async (cid, btn) => {
  btn.disabled = true;
  btn.textContent = "Generating...";
  try {
    await window.saveChunk(cid, btn);
    const r = await api(`/api/chunks/${cid}/regenerate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ admin_override: false }),
    });
    if (r.warning) alert(r.warning);
    await loadEpisode(currentEpisodeId);
  } catch (e) {
    alert(e.message);
  } finally {
    btn.disabled = false;
  }
};

$("#upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData();
  fd.append("file", $("#script-file").files[0]);
  fd.append("lang_key", $("#up-lang").value);
  fd.append("speaker", $("#up-speaker").value);
  fd.append("episode_filter", $("#up-ep").value);
  fd.append("hook_only", $("#up-hook").checked);
  fd.append("auto_convert_llm", $("#up-llm").checked);

  const btn = e.target.querySelector("button");
  btn.disabled = true;
  btn.textContent = "Processing...";
  try {
    const res = await api("/api/projects/upload", { method: "POST", body: fd });
    currentEpisodeId = res.episode_ids[0];
    await loadProjects();
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Load into Studio";
  }
});

$("#btn-render-ep").addEventListener("click", async () => {
  if (!currentEpisodeId) return;
  await api(`/api/episodes/${currentEpisodeId}/render`, { method: "POST" });
  alert("Episode queued for concurrent render + FFmpeg mastering! Check Batch Queue tab.");
});

$("#btn-approve-ep").addEventListener("click", async () => {
  if (!currentEpisodeId) return;
  await api(`/api/episodes/${currentEpisodeId}/approve`, { method: "POST" });
  await loadEpisode(currentEpisodeId);
});

async function loadGlossary() {
  const data = await api("/api/glossary");
  $("#glossary-list").innerHTML = data.entries
    .map((g) => `<span class="badge">[${g.lang_key}] ${g.source_term} → ${g.spoken_replacement}</span>`)
    .join("");
}

$("#glossary-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/glossary", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      lang_key: $("#gl-lang").value,
      source_term: $("#gl-src").value,
      spoken_replacement: $("#gl-rep").value,
    }),
  });
  $("#gl-src").value = "";
  $("#gl-rep").value = "";
  await loadGlossary();
});

async function loadJobs() {
  const data = await api("/api/jobs");
  $("#jobs-list").innerHTML = data.jobs.length
    ? data.jobs
        .map(
          (j) => `
      <div class="track-item">
        <div class="track-top">
          <strong>Job #${j.id} (${j.job_type} #${j.target_id})</strong>
          <span class="badge ${j.status === "DONE" ? "ok" : j.status === "FAILED" ? "error" : "warn"}">${j.status} (${j.progress_done}/${j.progress_total})</span>
        </div>
        ${j.error_msg ? `<p class="small" style="color:#f87171">${j.error_msg}</p>` : ""}
      </div>`
        )
        .join("")
    : '<p class="muted small">No jobs queued yet.</p>';
}

$("#btn-batch-selected").addEventListener("click", async () => {
  const data = await api("/api/projects");
  const ids = data.episodes.filter((e) => e.status === "PREPPED").map((e) => e.id);
  if (!ids.length) return alert("No PREPPED episodes to queue.");
  await api("/api/batch/render", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ episode_ids: ids }),
  });
  await loadJobs();
});

async function loadDashboard() {
  const d = await api("/api/dashboard");
  $("#kpi-hits").textContent = d.ledger.cache_hits;
  $("#kpi-chars").textContent = d.ledger.chars_billed.toLocaleString();
  $("#kpi-cost").textContent = `₹${d.ledger.total_cost_inr.toFixed(2)}`;
  $("#kpi-saved").textContent = `₹${d.ledger.saved_inr.toFixed(2)}`;
  $("#dash-episodes").innerHTML = d.recent_episodes
    .map((e) => {
      const pct = Math.round((e.regen_chars / Math.max(e.total_chars, 1)) * 100);
      return `<div class="track-item"><div class="track-top"><span>Ep ${e.ep_num} [${e.lang_key}] · ${e.duration_sec}s</span><span class="badge ${pct >= 20 ? "warn" : "ok"}">${e.status} · Retakes ${pct}%</span></div></div>`;
    })
    .join("");
}

init();
