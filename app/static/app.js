const state = { view: "home", conversationId: null, abort: null, wikiPath: "", booted: false };

const $ = (id) => document.getElementById(id);

function h(tag, attrs, text) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "class") node.className = value;
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else if (value != null) node.setAttribute(key, value);
    }
  }
  if (text != null) node.textContent = text;
  return node;
}

async function api(path, options = {}) {
  const headers = Object.assign({ "X-Vault-Request": "1" }, options.headers || {});
  const response = await fetch(path, Object.assign({}, options, { headers }));
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!response.ok) {
    const message = (data && (data.detail || data.error)) || response.statusText;
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return data;
}

function show(view) {
  state.view = view;
  for (const button of document.querySelectorAll("#nav button")) {
    button.classList.toggle("active", button.dataset.view === view);
  }
  for (const section of document.querySelectorAll("main > section")) {
    section.hidden = section.id !== "view-" + view;
  }
  if (view === "chat") loadModels();
  if (view === "library") loadLibrary();
  if (view === "files") loadUploads();
  if (view === "system") loadSystem();
}

function bytes(n) {
  if (n == null || Number.isNaN(n)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(n);
  let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i += 1; }
  return value.toFixed(value >= 10 || i === 0 ? 0 : 1) + " " + units[i];
}

function pill(label, kind) {
  return h("span", { class: "pill " + kind }, label);
}

function loader(label) {
  const wrap = h("div", { class: "loader", role: "status" });
  wrap.append(h("span", { class: "spinner", "aria-hidden": "true" }), h("span", null, label || "Loading"));
  return wrap;
}

function finishBoot() {
  if (state.booted) return;
  state.booted = true;
  const boot = $("boot");
  if (boot) boot.hidden = true;
}

async function refreshStatus() {
  try {
    const status = await api("/api/status");
    const box = $("services");
    box.replaceChildren();
    const ollama = status.services.ollama.up;
    const kiwix = status.services.kiwix.up;
    box.append(
      pill(ollama ? "Ollama on" : "Ollama off", ollama ? "ok" : "bad"),
      pill(kiwix ? "Kiwix on" : "Kiwix off", kiwix ? "ok" : "bad"),
      pill(status.semantic === "ready" ? "Semantic index ready" : "Semantic index unavailable", status.semantic === "ready" ? "ok" : "wait"),
      pill(bytes(status.disk.free) + " free", "ok")
    );
    const dl = status.downloads;
    const activity = $("activity");
    const current = dl.current || {};
    const pending = (dl.counts.pending || 0) + (dl.counts.downloading || 0) + (dl.counts.partial || 0);
    if (dl.paused) {
      activity.hidden = false;
      activity.textContent = "Downloads are paused. Completed files are kept. RESUME.bat continues the queue.";
    } else if (current.id && current.bytes != null) {
      activity.hidden = false;
      const expected = current.expected ? " of " + bytes(current.expected) : "";
      activity.textContent = "Downloading " + (current.title || current.id) + ": " + bytes(current.bytes) + expected + ". This is not finished.";
    } else if (pending) {
      activity.hidden = false;
      activity.textContent = pending + " download(s) still pending or incomplete. The vault is not fully stocked.";
    } else if ((dl.counts.complete || 0) === 0) {
      activity.hidden = false;
      activity.textContent = "No archives have been marked complete yet.";
    } else {
      activity.hidden = true;
    }
    if (state.view === "home") renderHome(status);
    if (state.view === "system") renderSystem(status);
    finishBoot();
  } catch (error) {
    $("activity").hidden = false;
    $("activity").textContent = "Status check failed: " + error.message;
    finishBoot();
  }
}

function renderHome(status) {
  const cats = $("categories");
  if (cats.dataset.ready === "1" || cats.dataset.loading === "1") return;
  cats.dataset.loading = "1";
  cats.replaceChildren(loader("Loading subjects"));
  api("/api/documents?limit=200").then((data) => {
    const counts = {};
    for (const doc of data.documents || []) counts[doc.category] = (counts[doc.category] || 0) + 1;
    const names = Object.keys(counts).sort();
    cats.replaceChildren();
    if (!names.length) {
      cats.append(h("p", { class: "note" }, "No library documents are indexed yet. Downloads and indexing show their real state above."));
    }
    for (const name of names) {
      const card = h("button", { class: "cat", type: "button", onclick: () => openCategory(name) });
      card.append(h("b", null, name), h("span", null, counts[name] + " files"));
      cats.append(card);
    }
    cats.dataset.ready = "1";
    cats.dataset.loading = "0";
    $("lib-cat").replaceChildren(h("option", { value: "" }, "All categories"));
    for (const name of names) $("lib-cat").append(h("option", { value: name }, name));
  }).catch((error) => {
    cats.dataset.loading = "0";
    cats.replaceChildren(h("p", { class: "warn" }, "Could not load subjects: " + error.message));
  });
  if (status && status.archives) {
    const link = $("open-kiwix");
    const label = link.querySelector("strong") || link;
    label.textContent = status.services.kiwix.up
      ? "Open Kiwix (" + status.archives.filter((a) => !a.partial).length + " archives)"
      : "Kiwix is not running";
  }
}

function openCategory(name) {
  show("library");
  $("lib-cat").value = name;
  $("lib-q").value = "";
  loadLibrary();
}

function renderHits(container, hits) {
  container.replaceChildren();
  if (!hits.length) {
    container.append(h("p", { class: "note" }, "No matches in the local library."));
    return;
  }
  for (const hit of hits) {
    const card = h("article", { class: "hit" });
    const open = h("button", { type: "button", onclick: () => openDocument(hit.doc_id, hit.page) }, hit.title || hit.relpath);
    card.append(open);
    const bits = [hit.category, hit.page ? "page " + hit.page : "", hit.relpath].filter(Boolean).join(" · ");
    card.append(h("div", { class: "meta" }, bits));
    if (hit.snippet) card.append(h("p", null, hit.snippet));
    for (const warning of hit.warnings || []) card.append(h("p", { class: "warn" }, warning));
    container.append(card);
  }
}

async function loadModels() {
  const data = await api("/api/models").catch((error) => ({ ok: false, error: error.message, models: [] }));
  const chat = (data.models || []).filter((model) => model.role === "chat");
  for (const select of [$("model"), $("compare-model")]) {
    const current = select.value;
    select.replaceChildren();
    if (!chat.length) select.append(h("option", { value: "" }, data.ok ? "No chat models installed yet" : "Ollama unreachable"));
    for (const model of chat) {
      const label = model.name + (model.vision ? " · image" : "");
      select.append(h("option", { value: model.name }, label));
    }
    if (current) select.value = current;
  }
  loadHistory();
}

async function loadHistory() {
  const data = await api("/api/conversations").catch(() => ({ conversations: [] }));
  const box = $("history");
  box.replaceChildren();
  for (const conv of data.conversations || []) {
    box.append(h("button", { type: "button", onclick: () => openConversation(conv.id) }, conv.title || "Untitled"));
  }
}

async function openConversation(id) {
  const data = await api("/api/conversations/" + id);
  state.conversationId = id;
  const transcript = $("transcript");
  transcript.replaceChildren();
  for (const message of data.messages || []) addBubble(message.role, message.content, message.sources || []);
}

function addBubble(role, text, sources) {
  const bubble = h("div", { class: "bubble " + role });
  bubble.append(h("div", { class: "who" }, role === "user" ? "You" : "Assistant"));
  bubble.append(h("div", { class: "body" }, text || ""));
  if (sources && sources.length) bubble.append(renderSources(sources));
  $("transcript").append(bubble);
  $("transcript").scrollTop = $("transcript").scrollHeight;
  return bubble;
}

function renderSources(sources) {
  const wrap = h("div", { class: "results" });
  for (const source of sources) {
    const card = h("article", { class: "source" });
    card.append(h("strong", null, "[" + (source.label || "S" + source.id) + "] " + (source.title || "Source")));
    if (source.kind === "zim" && source.url) {
      card.append(h("div", null, ""));
      card.append(h("a", { href: source.url, target: "_blank", rel: "noreferrer" }, "Open article in Kiwix"));
    } else if (source.doc_id) {
      card.append(h("div", null, ""));
      card.append(h("button", { type: "button", onclick: () => openDocument(source.doc_id, source.page) }, "Open local file" + (source.page ? " at page " + source.page : "")));
    }
    if (source.snippet) card.append(h("p", null, source.snippet));
    for (const warning of source.warnings || []) card.append(h("p", { class: "warn" }, warning));
    wrap.append(card);
  }
  return wrap;
}

async function sendChat(event) {
  event.preventDefault();
  const text = $("chat-input").value.trim();
  if (!text) return;
  const model = $("model").value;
  if (!model) { addBubble("assistant", "No local chat model is installed yet. Keyword search and Kiwix still work."); return; }
  $("chat-input").value = "";
  addBubble("user", text);
  const bubble = addBubble("assistant", "");
  const textNode = bubble.querySelector(".body");
  const waiting = loader("Waiting for " + model + ". The first reply can take a minute while the model loads.");
  bubble.append(waiting);
  let sources = [];
  const payload = {
    message: text,
    model,
    mode: $("knowledge").checked ? "knowledge" : "chat",
    conversation_id: state.conversationId,
    compare_model: $("compare-on").checked ? $("compare-model").value : null
  };
  const file = $("chat-image").files[0];
  if (file) {
    const dataUrl = await file.arrayBuffer();
    if (dataUrl.byteLength > 4 * 1024 * 1024) {
      waiting.remove();
      textNode.textContent = "Image is over 4 MB.";
      $("chat-send").disabled = false;
      return;
    }
    payload.image_b64 = btoa(String.fromCharCode(...new Uint8Array(dataUrl)));
  }
  $("chat-send").disabled = true;
  $("chat-stop").hidden = false;
  state.abort = new AbortController();
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Vault-Request": "1" },
      body: JSON.stringify(payload),
      signal: state.abort.signal
    });
    if (!response.ok || !response.body) throw new Error(await response.text());
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let acc = "";
    while (true) {
      const step = await reader.read();
      if (step.done) break;
      buffer += decoder.decode(step.value, { stream: true });
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop();
      for (const chunk of chunks) {
        const eventLine = chunk.split("\n").find((line) => line.startsWith("event:"));
        const dataLine = chunk.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("");
        if (!dataLine) continue;
        const data = JSON.parse(dataLine);
        const event = eventLine ? eventLine.slice(6).trim() : "message";
        if (event === "meta") {
          state.conversationId = data.conversation_id;
          sources = data.sources || [];
          if (sources.length) bubble.append(renderSources(sources));
          else if ($("knowledge").checked) textNode.textContent = "No local source matched. ";
        } else if (event === "model") {
          acc += (acc ? "\n\n" : "") + "— " + data.model + " —\n";
          textNode.textContent = acc;
        } else if (event === "token") {
          if (waiting.isConnected) waiting.remove();
          acc += data.text || "";
          textNode.textContent = acc;
          $("transcript").scrollTop = $("transcript").scrollHeight;
        } else if (event === "error") {
          if (waiting.isConnected) waiting.remove();
          acc += "\n\n" + (data.message || "The model request failed.");
          textNode.textContent = acc;
        } else if (event === "done" && data.stripped) {
          acc += "\n\nCitations that were not retrieved were removed.";
          textNode.textContent = acc;
        }
      }
    }
  } catch (error) {
    if (waiting.isConnected) waiting.remove();
    if (error.name !== "AbortError") textNode.textContent = (textNode.textContent || "") + "\n" + error.message;
    else if (!textNode.textContent) textNode.textContent = "Stopped.";
  } finally {
    if (waiting.isConnected) waiting.remove();
    $("chat-send").disabled = false;
    $("chat-stop").hidden = true;
    $("chat-image").value = "";
    loadHistory();
  }
}

async function loadLibrary() {
  const q = $("lib-q").value.trim();
  const category = $("lib-cat").value;
  $("lib-results").replaceChildren(loader(q ? "Searching the library" : "Loading the catalog"));
  let data;
  try {
    data = await api("/api/documents?limit=50&q=" + encodeURIComponent(q) + "&category=" + encodeURIComponent(category));
  } catch (error) {
    $("lib-results").replaceChildren(h("p", { class: "warn" }, error.message));
    return;
  }
  const box = $("lib-results");
  if (data.mode === "search") renderHits(box, data.hits || []);
  else {
    box.replaceChildren();
    const docs = data.documents || [];
    if (!docs.length) box.append(h("p", { class: "note" }, "The catalog is empty. Indexing runs on its own once files are in the library."));
    for (const doc of docs) {
      const card = h("article", { class: "hit" });
      card.append(h("button", { type: "button", onclick: () => openDocument(doc.id, 1) }, doc.title || doc.relpath));
      card.append(h("div", { class: "meta" }, [doc.category, doc.filetype, bytes(doc.bytes), doc.extraction_quality].filter(Boolean).join(" · ")));
      box.append(card);
    }
  }
}

async function openDocument(id, page) {
  show("library");
  const reader = $("reader");
  reader.hidden = false;
  reader.replaceChildren(loader("Opening the file"));
  let detail;
  try {
    detail = await api("/api/documents/" + id);
  } catch (error) {
    reader.replaceChildren(h("p", { class: "warn" }, error.message));
    return;
  }
  reader.replaceChildren();
  const doc = detail.document;
  reader.append(h("h2", null, doc.title || doc.relpath));
  reader.append(h("p", { class: "meta" }, [doc.author, doc.published, doc.rights, doc.relpath].filter(Boolean).join(" · ")));
  if (["medicine", "survival", "agriculture", "engineering"].includes(doc.category)) {
    reader.append(h("p", { class: "warn" }, "Reference material. Not a substitute for training or a current official manual."));
  }
  const file = "/api/documents/" + id + "/file" + (page ? "#page=" + page : "");
  if (doc.filetype === "pdf") {
    const frame = h("iframe", { title: doc.title || "Document", src: file });
    reader.append(frame);
  } else {
    const text = await fetch(file).then((response) => response.text());
    reader.append(h("pre", { class: "mono" }, text.slice(0, 20000)));
  }
}

async function loadUploads() {
  const data = await api("/api/documents?category=uploads&limit=100").catch(() => ({ documents: [] }));
  const box = $("upload-list");
  box.replaceChildren();
  for (const doc of data.documents || []) {
    const card = h("article", { class: "hit" });
    card.append(h("button", { type: "button", onclick: () => openDocument(doc.id, 1) }, doc.title || doc.relpath));
    card.append(h("button", {
      type: "button",
      class: "quiet",
      onclick: async () => {
        await api("/api/uploads?relpath=" + encodeURIComponent(doc.relpath), { method: "DELETE" });
        loadUploads();
      }
    }, "Delete"));
    box.append(card);
  }
}

function renderSystem(status) {
  const box = $("system-summary");
  const hw = status.hardware || {};
  box.replaceChildren();
  const grid = h("div", { class: "system-grid" });
  const cells = [
    ["Vault", status.vault_root],
    ["Used in vault", bytes(status.vault_bytes)],
    ["Free on vault disk", bytes(status.disk.free)],
    ["Budget", (status.budget_gb || "?") + " GB, leave " + (status.min_free_gb || "?") + " GB free"],
    ["State", status.overall || "IN_PROGRESS"],
    ["Computer", (hw.cpu || "") + " · " + (hw.gpu || "")],
    ["Ollama", status.services.ollama.up ? (status.services.ollama.version || "up") : "down"],
    ["Loaded models", (status.services.ollama.models_loaded || []).map((m) => m.name).join(", ") || "none"],
    ["Index", status.index.running ? ("indexing " + status.index.processed + "/" + status.index.total) : "idle"],
    ["Semantic", status.semantic]
  ];
  for (const [label, value] of cells) {
    const cell = h("div");
    cell.append(h("div", { class: "meta" }, label), h("div", null, String(value || "")));
    grid.append(cell);
  }
  box.append(grid);
  if (status.wikipedia_policy) box.append(h("p", { class: "note" }, status.wikipedia_policy));
  const table = h("table");
  table.append(h("tr", null, ""));
  const head = h("tr");
  for (const name of ["Item", "Status", "On disk", "Note"]) head.append(h("th", null, name));
  table.append(head);
  const items = (status.downloads.items || []).slice().sort((a, b) => (a.priority || 0) - (b.priority || 0));
  for (const item of items) {
    const row = h("tr");
    row.append(
      h("td", null, item.title || item.id),
      h("td", null, item.status),
      h("td", null, bytes(item.bytes_on_disk != null ? item.bytes_on_disk : item.bytes)),
      h("td", null, item.error || item.reason || "")
    );
    table.append(row);
  }
  $("download-table").replaceChildren(table);
}

async function loadSystem() {
  $("system-summary").replaceChildren(loader("Loading system status"));
  try {
    const status = await api("/api/status");
    renderSystem(status);
  } catch (error) {
    $("system-summary").replaceChildren(h("p", { class: "warn" }, error.message));
  }
}

document.querySelectorAll("#nav button").forEach((button) => {
  button.addEventListener("click", () => show(button.dataset.view));
});
$("home-search").addEventListener("submit", async (event) => {
  event.preventDefault();
  const q = $("home-q").value.trim();
  const button = $("home-go");
  button.disabled = true;
  $("home-results").replaceChildren(loader("Searching the library"));
  try {
    const data = await api("/api/search?q=" + encodeURIComponent(q));
    renderHits($("home-results"), data.hits || []);
  } catch (error) {
    $("home-results").replaceChildren(h("p", { class: "warn" }, error.message));
  } finally {
    button.disabled = false;
  }
});
$("goto-chat").addEventListener("click", () => show("chat"));
$("chat-form").addEventListener("submit", sendChat);
$("chat-stop").addEventListener("click", () => state.abort && state.abort.abort());
$("chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("chat-form").requestSubmit(); }
});
$("delete-all-chats").addEventListener("click", async () => {
  await api("/api/conversations/all", { method: "DELETE" });
  state.conversationId = null;
  $("transcript").replaceChildren();
  loadHistory();
});
$("lib-go").addEventListener("click", loadLibrary);
$("lib-q").addEventListener("keydown", (event) => { if (event.key === "Enter") loadLibrary(); });
$("wiki-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("wiki-go");
  button.disabled = true;
  $("wiki-results").replaceChildren(loader("Searching the local archives"));
  let data;
  try {
    data = await api("/api/kiwix/search?q=" + encodeURIComponent($("wiki-q").value.trim()));
  } catch (error) {
    $("wiki-results").replaceChildren(h("p", { class: "warn" }, error.message));
    button.disabled = false;
    return;
  }
  button.disabled = false;
  const box = $("wiki-results");
  box.replaceChildren();
  if (!data.ok) { box.append(h("p", { class: "note" }, data.error || "Kiwix search is unavailable. The desktop Kiwix app can still open a ZIM directly.")); return; }
  if (!(data.hits || []).length) box.append(h("p", { class: "note" }, "No Kiwix results."));
  for (const hit of data.hits || []) {
    const card = h("article", { class: "hit" });
    card.append(h("button", { type: "button", onclick: () => openWiki(hit) }, hit.title));
    if (hit.snippet) card.append(h("p", null, hit.snippet));
    box.append(card);
  }
});

function openWiki(hit) {
  state.wikiPath = hit.href;
  $("wiki-title").textContent = hit.title || "Article";
  $("wiki-frame-wrap").hidden = false;
  const frame = $("wiki-frame");
  frame.replaceChildren();
  const wait = loader("Opening the article");
  $("wiki-frame-wrap").insertBefore(wait, frame);
  frame.onload = () => { if (wait.isConnected) wait.remove(); };
  frame.src = hit.url;
}
$("wiki-ask").addEventListener("click", () => {
  show("chat");
  $("knowledge").checked = true;
  $("chat-input").value = "Using the local archives, explain the subject of this article: " + ($("wiki-title").textContent || "");
  $("chat-input").focus();
});
$("upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = $("upload-file").files[0];
  if (!file) return;
  const button = $("upload-go");
  button.disabled = true;
  $("upload-list").replaceChildren(loader("Storing the file"));
  const body = new FormData();
  body.append("file", file);
  try {
    await api("/api/uploads", { method: "POST", body });
    $("upload-file").value = "";
    await loadUploads();
  } catch (error) {
    $("upload-list").replaceChildren(h("p", { class: "warn" }, error.message));
  } finally {
    button.disabled = false;
  }
});
$("pause-dl").addEventListener("click", async () => { await api("/api/downloads/pause", { method: "POST" }); refreshStatus(); });
$("reindex").addEventListener("click", async () => { await api("/api/index", { method: "POST" }); refreshStatus(); });
$("embed").addEventListener("click", async () => {
  try { await api("/api/embed?limit=64", { method: "POST" }); }
  catch (error) { $("pack-out").textContent = error.message; }
  refreshStatus();
});
$("pack-preview").addEventListener("click", async () => {
  const data = await api("/api/export/preview?profile=" + encodeURIComponent($("pack-profile").value));
  $("pack-out").textContent = JSON.stringify({
    profile: data.profile,
    total: bytes(data.total_bytes),
    budget: bytes(data.budget_bytes),
    files: data.files.length,
    missing: data.missing
  }, null, 2);
});
$("pack-export").addEventListener("click", async () => {
  const destination = $("pack-dest").value.trim();
  if (!destination) { $("pack-out").textContent = "Enter a destination folder first."; return; }
  try {
    const data = await api("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: $("pack-profile").value, destination, confirm: true })
    });
    $("pack-out").textContent = "Copied " + data.files.length + " files (" + bytes(data.total_bytes) + ") to " + data.destination;
  } catch (error) {
    $("pack-out").textContent = error.message;
  }
});

show("home");
refreshStatus();
setInterval(refreshStatus, 4000);
