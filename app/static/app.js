const $ = (id) => document.getElementById(id);
const form = $("composer");
const gallery = $("gallery");
const cards = new Map(); // clip id -> { el, key }
let providers = [];
let pollTimer = null;

async function api(path, options) {
  const res = await fetch(path, options);
  if (res.status === 401 && path !== "/api/login") {
    showLogin();
    throw new Error("Sign in required.");
  }
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) {
        message = body.detail
          .map((d) => [d.loc?.slice(1).join("."), d.msg.replace(/^Value error, /, "")].filter(Boolean).join(": "))
          .join("; ");
      }
    } catch {}
    throw new Error(message);
  }
  return res.status === 204 ? null : res.json();
}

function showLogin() {
  clearTimeout(pollTimer);
  $("app").hidden = true;
  $("tabs").hidden = true;
  $("signout").hidden = true;
  $("usage").textContent = "";
  $("login").hidden = false;
  $("password").focus();
}

async function start() {
  const session = await api("/api/session");
  if (!session.signed_in) return showLogin();
  $("login").hidden = true;
  $("signout").hidden = !session.password_required;
  $("app").hidden = false;
  $("tabs").hidden = false;
  await loadConfig();
  await refresh();
  await startSequences();
}

$("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("login-error");
  error.hidden = true;
  try {
    await api("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("password").value }),
    });
    $("password").value = "";
    await start();
  } catch (err) {
    error.textContent = err.message;
    error.hidden = false;
  }
});
$("signout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" });
  showLogin();
});

$("tabs").addEventListener("change", () => {
  const view = document.querySelector("input[name=view]:checked").value;
  $("clips-view").hidden = view !== "clips";
  $("sequences-view").hidden = view !== "sequences";
});

function selected(name) {
  return form.querySelector(`input[name=${name}]:checked`)?.value;
}

function syncOptions() {
  const provider = selected("provider");
  $("motion-field").hidden = provider === "sora";
}

async function loadConfig() {
  const cfg = await api("/api/config");
  providers = cfg.providers;
  const current = selected("provider");
  const firstReady = providers.find((p) => p.available);
  const box = $("providers");
  box.replaceChildren();
  for (const p of providers) {
    const label = document.createElement("label");
    const input = Object.assign(document.createElement("input"), {
      type: "radio", name: "provider", value: p.id, disabled: !p.available,
    });
    input.checked = p.available && (current ? current === p.id : p === firstReady);
    const body = document.createElement("span");
    body.className = "card-body";
    const title = document.createElement("strong");
    title.textContent = p.available ? p.label : `${p.label} (not set up)`;
    const desc = document.createElement("small");
    desc.textContent = p.description;
    body.append(title, desc);
    label.append(input, body);
    box.append(label);
  }
  if (!selected("provider") && firstReady) box.querySelector(`input[value=${firstReady.id}]`).checked = true;

  const notice = $("notice");
  notice.hidden = cfg.azure_configured;
  if (!cfg.azure_configured) {
    notice.innerHTML = "Azure is not connected yet, so only demo placeholders are available. " +
      "Run <code>infra/setup.sh</code> or fill in <code>.env</code>, then restart.";
  }
  $("usage").textContent = cfg.azure_configured
    ? (cfg.daily_limit ? `${cfg.used_today} of ${cfg.daily_limit} Azure images used today` : `${cfg.used_today} Azure images today`)
    : "Demo mode";
  syncOptions();
}

function providerLabel(id) {
  return providers.find((p) => p.id === id)?.label ?? id;
}

function renderStage(stage, clip) {
  stage.replaceChildren();
  if (clip.status === "done") {
    const video = document.createElement("video");
    video.controls = true; video.loop = true; video.muted = true; video.playsInline = true;
    video.preload = "metadata";
    video.src = `/media/${clip.id}.mp4`;
    stage.append(video);
  } else if (clip.status === "failed") {
    const p = document.createElement("p");
    p.className = "status failed";
    p.textContent = clip.error || "Generation failed.";
    stage.append(p);
  } else {
    const wrap = document.createElement("div");
    wrap.className = "status";
    const text = document.createElement("p");
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.append(document.createElement("i"));
    wrap.append(text, bar);
    stage.append(wrap);
    updateProgress(stage, clip);
  }
}

function updateProgress(stage, clip) {
  const pct = Math.round(clip.progress * 100);
  stage.querySelector(".status p").textContent = `${clip.stage}… ${pct}%`;
  stage.querySelector(".bar i").style.width = `${pct}%`;
}

function renderClip(clip) {
  let card = cards.get(clip.id);
  if (!card) {
    const el = $("clip-template").content.firstElementChild.cloneNode(true);
    el.querySelector(".prompt").textContent = clip.prompt;
    el.querySelector(".prompt").title = clip.prompt;
    const motion = clip.provider === "sora" ? "" : ` · ${clip.motion.replace("-", " ")}`;
    el.querySelector(".meta").textContent =
      `${providerLabel(clip.provider)} · ${clip.aspect} · ${clip.seconds}s${motion}`;
    el.querySelector(".stage").style.aspectRatio = clip.aspect.replace(":", " / ");
    el.querySelector(".reuse").onclick = () => {
      $("prompt").value = clip.prompt;
      $("prompt").focus();
      window.scrollTo({ top: 0, behavior: "smooth" });
    };
    el.querySelector(".delete").onclick = async () => {
      const busy = card.key !== "done" && card.key !== "failed";
      if (!confirm(busy ? "Cancel and delete this clip?" : "Delete this clip?")) return;
      try {
        await api(`/api/clips/${clip.id}`, { method: "DELETE" });
        refresh();
      } catch (err) { alert(err.message); }
    };
    card = { el, key: null };
    cards.set(clip.id, card);
  }
  if (card.key !== clip.status) {
    card.key = clip.status;
    renderStage(card.el.querySelector(".stage"), clip);
    const dl = card.el.querySelector(".download");
    dl.hidden = clip.status !== "done";
    dl.href = `/media/${clip.id}.mp4?download=true`;
  } else if (clip.status === "queued" || clip.status === "running") {
    updateProgress(card.el.querySelector(".stage"), clip);
  }
  return card.el;
}

async function refresh() {
  clearTimeout(pollTimer);
  let clips;
  try {
    clips = await api("/api/clips");
  } catch {
    pollTimer = setTimeout(refresh, 5000);
    return;
  }
  const ids = new Set(clips.map((c) => c.id));
  for (const [id, card] of cards) if (!ids.has(id)) { card.el.remove(); cards.delete(id); }
  clips.forEach((clip, i) => {
    const el = renderClip(clip);
    if (gallery.children[i] !== el) gallery.insertBefore(el, gallery.children[i] ?? null);
  });
  $("empty").hidden = clips.length > 0;
  if (clips.some((c) => c.status === "queued" || c.status === "running")) {
    pollTimer = setTimeout(refresh, 1500);
  }
}

form.addEventListener("change", syncOptions);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("form-error");
  error.hidden = true;
  $("generate").disabled = true;
  try {
    await api("/api/clips", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt: $("prompt").value,
        provider: selected("provider"),
        aspect: selected("aspect"),
        seconds: Number(selected("seconds")),
        motion: selected("motion"),
      }),
    });
    await Promise.all([refresh(), loadConfig()]);
  } catch (err) {
    error.textContent = err.message;
    error.hidden = false;
  } finally {
    $("generate").disabled = false;
  }
});
$("prompt").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) form.requestSubmit();
});

start();
