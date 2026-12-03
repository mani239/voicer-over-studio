const $ = (s) => document.querySelector(s);

let activeEpisodeId = null;
let pollTimer = null;
let showcaseCache = [];

const TONE_MAP = {
  normal: { pace: 0.98, temp: 0.70, pause: 450 },
  energetic: { pace: 1.03, temp: 0.85, pause: 450 },
  calm: { pace: 0.92, temp: 0.45, pause: 550 },
  emphatic: { pace: 0.96, temp: 0.80, pause: 650 },
};

function inferTone(pace, temp) {
  if (temp >= 0.82 && pace >= 1.0) return "energetic";
  if (temp <= 0.55) return "calm";
  if (temp >= 0.75 && pace < 1.0) return "emphatic";
  return "normal";
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Something went wrong");
  }
  return res.json();
}

function showView(name) {
  $("#welcome-view").style.display = name === "welcome" ? "block" : "none";
  $("#episode-view").style.display = name === "episode" ? "block" : "none";
  $("#showcase-view").style.display = name === "showcase" ? "block" : "none";
}

$("#btn-new-chat").addEventListener("click", () => {
  activeEpisodeId = null;
  if (pollTimer) clearInterval(pollTimer);
  showView("welcome");
  renderSidebar();
});

const mobileBtn = $("#btn-mobile-menu");
const sidebar = $("#sidebar");
if (mobileBtn) {
  mobileBtn.addEventListener("click", () => {
    const open = sidebar.classList.toggle("open");
    mobileBtn.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && sidebar.classList.contains("open")) {
      sidebar.classList.remove("open");
      mobileBtn.setAttribute("aria-expanded", "false");
      mobileBtn.focus();
    }
  });
}

$("#btn-open-showcase").addEventListener("click", async () => {
  showView("showcase");
  const data = await api("/api/showcase");
  showcaseCache = data.tracks || [];
  renderShowcase();
});

$("#sc-lang").addEventListener("change", renderShowcase);
$("#sc-course").addEventListener("change", renderShowcase);

function renderShowcase() {
  const l = $("#sc-lang").value;
  const c = $("#sc-course").value;
  const list = showcaseCache.filter(
    (t) => (l === "all" || t.lang_key === l) && (c === "all" || String(t.course_id) === c)
  );
  $("#showcase-cards").innerHTML = list.length
    ? list
        .map(
          (t) => `
      <div class="sc-card">
        <div class="line-top"><strong>${t.title}</strong><span>${t.lang_key.toUpperCase()} · ${t.speaker} · ${t.duration_sec}s</span></div>
        <audio controls preload="none" src="/api/media/showcase/${encodeURI(t.rel_path)}"></audio>
      </div>`
        )
        .join("")
    : '<p class="muted">No samples match this filter.</p>';
}

$("#c-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  $("#c-file-label").textContent = f ? f.name : "Attach Script (.docx / .md)";
});

async function loadSidebar() {
  const data = await api("/api/projects");
  window._episodes = data.episodes || [];
  renderSidebar();
}

function renderSidebar() {
  const eps = window._episodes || [];
  $("#history-list").innerHTML = eps.length
    ? eps
        .map(
          (e) => `
      <button class="hist-item ${e.id === activeEpisodeId ? "active" : ""}" onclick="openEpisode(${e.id})">
        <span>Episode ${e.ep_num} (${e.lang_key.toUpperCase()})</span>
        <span class="hist-tag">${e.speaker}</span>
      </button>`
        )
        .join("")
    : '<p class="muted" style="padding:8px;font-size:0.82rem">No voiceovers yet</p>';
}

window.openEpisode = async (epId) => {
  activeEpisodeId = epId;
  showView("episode");
  renderSidebar();
  const data = await api(`/api/episodes/${epId}`);
  const ep = data.episode;
  const job = data.latest_job;
  const hasAudio = Boolean(ep.output_mp3_path || ep.output_wav_path);
  const isRunning = job && (job.status === "QUEUED" || job.status === "RUNNING");
  const isFailed = job && job.status === "FAILED" && !hasAudio;

  let playerHtml = "";
  if (hasAudio) {
    playerHtml = `<audio controls src="/api/media/episode/${ep.id}?t=${Date.now()}" style="width:100%"></audio>`;
  } else if (isRunning) {
    playerHtml = `<p class="muted">Generating your voiceover audio (${job.progress_done}/${job.progress_total} lines)... please wait.</p>`;
  } else if (isFailed) {
    const friendlyErr = (job.error_msg || "").includes("402")
      ? "Voice service credits exhausted. Please top up or update the API key, then click Generate Audio."
      : `Generation paused: ${job.error_msg || "Unknown error"}`;
    playerHtml = `<p style="color:#f87171;margin:8px 0 0">${friendlyErr}</p>`;
  } else {
    playerHtml = `<p class="muted">Ready to generate audio. Click <strong>Generate Audio</strong> above.</p>`;
  }

  const linesHtml = data.chunks
    .map((c, idx) => {
      const tone = inferTone(c.pace, c.temperature);
      const lineAudio = c.cache_hash
        ? `<audio controls preload="none" src="/api/media/chunk/${c.cache_hash}" style="height:32px"></audio>`
        : "";
      return `
      <div class="line-card" data-cid="${c.id}">
        <div class="line-top">
          <span>Line ${idx + 1}</span>
          <span>${c.status === "READY" ? "Ready" : "Pending"}</span>
        </div>
        <textarea class="line-text">${c.text}</textarea>
        <div class="line-actions">
          <select class="line-tone">
            <option value="normal" ${tone === "normal" ? "selected" : ""}>Tone: Normal</option>
            <option value="energetic" ${tone === "energetic" ? "selected" : ""}>Tone: Energetic</option>
            <option value="calm" ${tone === "calm" ? "selected" : ""}>Tone: Calm / Serious</option>
            <option value="emphatic" ${tone === "emphatic" ? "selected" : ""}>Tone: Emphatic</option>
          </select>
          <button class="btn primary" onclick="reRecordLine(${c.id}, this)">Update &amp; Re-record Line</button>
          ${lineAudio}
        </div>
      </div>`;
    })
    .join("");

  $("#episode-view").innerHTML = `
    <div class="result-header">
      <div class="result-top">
        <div>
          <h3 style="margin:0">Episode ${ep.ep_num} · ${ep.lang_key.toUpperCase()} · Voice: ${ep.speaker}</h3>
          <span class="status-pill ${ep.status === "APPROVED" ? "ok" : ""}">${ep.status === "APPROVED" ? "Approved" : hasAudio ? "Ready for Review" : "Generating..."}</span>
        </div>
        <div class="result-actions">
          ${!isRunning ? `<button class="btn primary" onclick="generateEpisodeAudio(${ep.id})">${hasAudio ? "Re-generate Full Audio" : "Generate Audio"}</button>` : ""}
          ${hasAudio ? `<a class="btn" href="/api/media/episode/${ep.id}" download>Download MP3</a>` : ""}
          ${hasAudio ? `<button class="btn primary" onclick="approveEpisode(${ep.id})">Approve Voiceover</button>` : ""}
        </div>
      </div>
      ${playerHtml}
    </div>
    <h4 style="margin:12px 0 10px;color:var(--muted)">Script &amp; Line-by-Line Review</h4>
    ${linesHtml}
  `;

  if (isRunning) {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      const check = await api(`/api/episodes/${epId}`);
      const j = check.latest_job;
      if (check.episode.output_mp3_path || check.episode.output_wav_path || (j && j.status === "FAILED")) {
        clearInterval(pollTimer);
        await loadSidebar();
        await window.openEpisode(epId);
      }
    }, 2500);
  } else if (pollTimer) {
    clearInterval(pollTimer);
  }
};

window.generateEpisodeAudio = async (epId) => {
  await api(`/api/episodes/${epId}/render`, { method: "POST" });
  await window.openEpisode(epId);
};

window.reRecordLine = async (cid, btn) => {
  const card = btn.closest(".line-card");
  const text = card.querySelector(".line-text").value;
  const tone = TONE_MAP[card.querySelector(".line-tone").value] || TONE_MAP.normal;
  btn.disabled = true;
  btn.textContent = "Updating...";
  try {
    await api(`/api/chunks/${cid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, pace: tone.pace, temperature: tone.temp, pause_ms: tone.pause }),
    });
    await api(`/api/chunks/${cid}/regenerate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ admin_override: false }),
    });
    await window.openEpisode(activeEpisodeId);
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
  }
};

window.approveEpisode = async (epId) => {
  await api(`/api/episodes/${epId}/approve`, { method: "POST" });
  await loadSidebar();
  await window.openEpisode(epId);
};

$("#composer-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = $("#c-file").files[0];
  if (!file) return alert("Please attach a script file first.");

  const scope = $("#c-scope").value;
  const hookOnly = scope === "hook";
  const epFilter = scope === "ep1_3" ? "1,2,3" : scope === "all" ? "all" : "1";

  const fd = new FormData();
  fd.append("file", file);
  fd.append("lang_key", $("#c-lang").value);
  fd.append("speaker", $("#c-voice").value);
  fd.append("instructions", $("#c-instructions").value);
  fd.append("episode_filter", epFilter);
  fd.append("hook_only", hookOnly);

  const btn = $("#c-submit");
  btn.disabled = true;
  btn.textContent = "Translating...";
  try {
    const res = await api("/api/client/generate", { method: "POST", body: fd });
    await loadSidebar();
    if (res.episode_ids && res.episode_ids.length) {
      await window.openEpisode(res.episode_ids[0]);
    }
    $("#c-instructions").value = "";
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Prepare Script";
  }
});

loadSidebar();
