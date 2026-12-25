// Sequences: stage a shot list in Blender, render an animatic, finish with FLUX.
const seq = { caps: null, list: [], current: null, savedText: "", timer: null, drawn: "" };
const STAGE_LABEL = { stills: "Checking framing", animatic: "Rendering animatic", final: "Finishing with FLUX" };

function seqCurrent() {
  return seq.list.find((s) => s.id === seq.current) || null;
}

function seqError(message) {
  $("seq-error").textContent = message || "";
  $("seq-error").hidden = !message;
}

function pretty(spec) {
  // One set item / shot per line keeps the list scannable.
  const { set, shots, ...rest } = spec;
  const head = Object.entries(rest).map(([k, v]) => `  ${JSON.stringify(k)}: ${JSON.stringify(v)}`);
  const rows = (items) => items.map((i) => "    " + JSON.stringify(i)).join(",\n");
  return `{\n${head.join(",\n")},\n  "set": [\n${rows(set)}\n  ],\n  "shots": [\n${rows(shots)}\n  ]\n}`;
}

function editable(spec) {
  const { fps, resolution, ...rest } = spec; // fixed by the server
  return pretty(rest);
}

function fillSelect() {
  const select = $("seq-select");
  select.replaceChildren();
  if (!seq.current) select.append(new Option("New sequence (not saved yet)", ""));
  for (const s of seq.list) select.append(new Option(s.title, s.id));
  select.value = seq.current || "";
}

function openSequence(id) {
  seq.current = id;
  const s = seqCurrent();
  seq.savedText = editable(s ? s.spec : seq.caps.example);
  $("seq-spec").value = seq.savedText;
  seq.drawn = "";
  seqError("");
  fillSelect();
  drawSequence();
}

async function saveSequence() {
  let spec;
  try {
    spec = JSON.parse($("seq-spec").value);
  } catch (err) {
    throw new Error(`The shot list is not valid JSON: ${err.message}`);
  }
  const text = $("seq-spec").value;
  const s = seqCurrent();
  if (s && text === seq.savedText) return s;
  const saved = await api(s ? `/api/sequences/${s.id}` : "/api/sequences", {
    method: s ? "PUT" : "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(spec),
  });
  seq.list = [saved, ...seq.list.filter((x) => x.id !== saved.id)];
  seq.current = saved.id;
  seq.savedText = text;
  seq.drawn = "";
  fillSelect();
  return saved;
}

async function runStage(stage) {
  seqError("");
  try {
    const s = await saveSequence();
    if (stage === "final") {
      const n = s.spec.shots.length;
      if (!confirm(`Generate up to ${n} Azure image${n === 1 ? "" : "s"} for this sequence?`)) return;
    }
    await api(`/api/sequences/${s.id}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stage }),
    });
    await pollSequences();
  } catch (err) {
    seqError(err.message);
    drawSequence();
  }
}

function mediaUrl(s, name) {
  return `/media/sequences/${s.id}/${name}?v=${Math.round(s.updated_at * 1000)}`;
}

function videoFigure(s, name, caption) {
  const fig = document.createElement("figure");
  const video = Object.assign(document.createElement("video"), {
    controls: true, loop: true, muted: true, playsInline: true, preload: "metadata", src: mediaUrl(s, name),
  });
  const cap = document.createElement("figcaption");
  const label = document.createElement("span");
  label.textContent = caption;
  const dl = Object.assign(document.createElement("a"), { className: "download", textContent: "Download" });
  dl.href = mediaUrl(s, name) + "&download=true";
  cap.append(label, dl);
  fig.append(video, cap);
  return fig;
}

function frameCell(tag, src, pendingText) {
  const cell = document.createElement("div");
  if (src) {
    cell.append(Object.assign(document.createElement("img"), { src, alt: tag, loading: "lazy" }));
    cell.append(Object.assign(document.createElement("span"), { className: "tag", textContent: tag }));
  } else {
    cell.append(Object.assign(document.createElement("span"), { className: "pending", textContent: pendingText }));
  }
  return cell;
}

function drawSequence() {
  const s = seqCurrent();
  const running = s?.status === "running";
  const caps = seq.caps;

  // Controls
  for (const button of document.querySelectorAll("#seq-form [data-stage]")) {
    const stage = button.dataset.stage;
    const possible = stage === "final" ? caps.finish : caps.blender;
    button.disabled = running || !possible;
  }
  $("seq-delete").disabled = !s || running;
  if ($("draft-go").textContent === "Draft shot list") $("draft-go").disabled = running;
  $("seq-spec").readOnly = running;
  const shots = s ? s.spec.shots.length : 0;
  $("seq-cost").textContent = caps.finish
    ? `One Azure image per shot${shots ? ` (${shots} for this sequence)` : ""}. Needs step 1 first.`
    : "Needs a FLUX.2-pro deployment.";
  const notice = $("seq-notice");
  notice.hidden = caps.blender;
  notice.textContent = "Blender is not installed on this server, so framing checks and animatics are unavailable.";

  // Status
  $("seq-status").hidden = !running;
  if (running) {
    const pct = Math.round(s.progress * 100);
    $("seq-message").textContent = `${STAGE_LABEL[s.stage]}: ${s.message} (${pct}%)`;
    $("seq-bar").style.width = `${pct}%`;
  }
  $("seq-failed").hidden = !(s && s.status === "failed");
  if (s && s.status === "failed") $("seq-failed").textContent = `${STAGE_LABEL[s.stage]} failed: ${s.error}`;

  // Media only changes when a stage completes; avoid reloading videos on every poll.
  const key = s ? [s.id, s.updated_at, s.has_stills, s.has_animatic, s.has_final].join("|") : "none";
  if (key === seq.drawn) return;
  seq.drawn = key;
  const videos = $("seq-videos");
  const list = $("seq-shots");
  videos.replaceChildren();
  list.replaceChildren();
  $("seq-empty").hidden = Boolean(s && (s.has_stills || s.has_animatic || s.has_final));
  if (!s) return;
  if (s.has_final) videos.append(videoFigure(s, "final.mp4", "Final cut"));
  if (s.has_animatic) videos.append(videoFigure(s, "animatic.mp4", "Animatic (Cycles previs)"));
  if (!s.has_stills) return;
  for (const shot of s.spec.shots) {
    const card = document.createElement("article");
    card.className = "shot";
    const head = document.createElement("header");
    const title = document.createElement("h3");
    title.textContent = `Shot ${shot.id} · ${shot.name} · ${shot.lens}mm · ${shot.seconds}s`;
    head.append(title);
    const frames = document.createElement("div");
    frames.className = "shot-frames";
    frames.append(
      frameCell("Previs", mediaUrl(s, `still_${shot.id}.png`)),
      frameCell("Final key frame", s.has_final ? mediaUrl(s, `key_${shot.id}.png`) : null, "Not finished yet"),
    );
    const prompt = document.createElement("p");
    prompt.className = "prompt";
    prompt.textContent = shot.prompt;
    card.append(head, frames, prompt);
    list.append(card);
  }
}

async function pollSequences() {
  clearTimeout(seq.timer);
  try {
    seq.list = await api("/api/sequences");
  } catch {
    seq.timer = setTimeout(pollSequences, 5000);
    return;
  }
  if (seq.current && !seqCurrent()) seq.current = null;
  fillSelect();
  drawSequence();
  if (seq.list.some((s) => s.status === "running")) seq.timer = setTimeout(pollSequences, 1500);
  else if (typeof loadConfig === "function") loadConfig(); // refresh the daily usage counter
}

async function draftShotList() {
  const idea = $("draft-idea").value.trim();
  if (idea.length < 3) return seqError("Describe the idea in a few words first.");
  const text = $("seq-spec").value;
  if (text !== seq.savedText && !confirm("Replace your unsaved changes to the shot list?")) return;
  const button = $("draft-go");
  seqError("");
  button.disabled = true;
  button.textContent = "Drafting…";
  try {
    const spec = await api("/api/draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ idea }),
    });
    // A draft becomes a new, unsaved sequence; it is saved when a step first runs.
    seq.current = null;
    seq.savedText = "";
    $("seq-spec").value = editable(spec);
    seq.drawn = "";
    fillSelect();
    drawSequence();
  } catch (err) {
    seqError(err.message);
  } finally {
    button.disabled = false;
    button.textContent = "Draft shot list";
  }
}

async function startSequences() {
  seq.caps = await api("/api/previs");
  $("draft-box").hidden = !seq.caps.draft;
  seq.list = await api("/api/sequences");
  openSequence(seq.list[0]?.id || null);
  if (seq.list.some((s) => s.status === "running")) pollSequences();
}

$("seq-select").addEventListener("change", (e) => openSequence(e.target.value || null));
$("seq-new").addEventListener("click", () => openSequence(null));
$("draft-go").addEventListener("click", draftShotList);
$("draft-idea").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); draftShotList(); }
});
$("seq-delete").addEventListener("click", async () => {
  const s = seqCurrent();
  if (!s || !confirm(`Delete "${s.title}" and its renders?`)) return;
  await api(`/api/sequences/${s.id}`, { method: "DELETE" });
  seq.list = seq.list.filter((x) => x.id !== s.id);
  openSequence(seq.list[0]?.id || null);
});
$("seq-cancel").addEventListener("click", async () => {
  const s = seqCurrent();
  if (s) await api(`/api/sequences/${s.id}/cancel`, { method: "POST" });
  pollSequences();
});
for (const button of document.querySelectorAll("#seq-form [data-stage]")) {
  button.addEventListener("click", () => runStage(button.dataset.stage));
}
$("seq-form").addEventListener("submit", (e) => e.preventDefault());
