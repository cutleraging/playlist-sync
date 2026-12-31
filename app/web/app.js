"use strict";

const app = document.getElementById("app");
const modalRoot = document.getElementById("modal-root");
const toastNode = document.getElementById("toast");
let state = null;
let toastTimer = null;
let renderedStructureKey = null;
let renderedRunKey = null;
let runRegion = null;
let modalOpener = null;
let modalSequence = 0;
let playlistQuery = "";
let renderedReplacementsKey = null;
let reviewSection = null;
let reviewList = null;
let reviewCountNode = null;
let reviewNodes = new Map();
let showReviewed = false;
let reviewHistoryButton = null;
let reviewQuery = "";
let reviewGroups = new Map();
let reviewEmpty = null;
let reviewViewSignature = null;
let reviewSourceOrder = [];
const nameCollator = new Intl.Collator(undefined, {numeric:true,sensitivity:"base"});

function mountModal(scrim, focus) {
  modalRoot.dataset.form = "";
  if (!document.documentElement.classList.contains("modal-open")) modalOpener = document.activeElement;
  const modal = scrim.querySelector(".modal");
  const heading = modal.querySelector("h2");
  heading.id = `dialog-heading-${++modalSequence}`;
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", heading.id);
  modal.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.preventDefault(); cancelPlaylistForm(); }
    if (event.key !== "Tab") return;
    const controls = [...modal.querySelectorAll('button, input, select, textarea, a[href], [tabindex="0"]')].filter((item) => !item.disabled && item.getClientRects().length);
    const first = controls[0], last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  });
  modalRoot.append(scrim);
  document.documentElement.classList.add("modal-open");
  focus?.focus();
}

function closeModal() {
  if (audioQCSelection) {
    if (audioQCCandidate && !audioQCBusy) send("audioQC", {...audioQCSelection, operation:"discard", token:audioQCCandidate.token});
    audioQCSelection = null;
    audioQCRequestID = null;
  }
  const scrim = modalRoot.firstElementChild;
  const remove = () => {
    if (modalRoot.firstElementChild !== scrim) return;
    modalRoot.replaceChildren();
    document.documentElement.classList.remove("modal-open");
    modalRoot.dataset.requestId = "";
    const opener = modalOpener?.isConnected ? modalOpener : document.getElementById(modalOpener?.id);
    opener?.focus();
  };
  if (scrim?.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    scrim.classList.add("closing");
    scrim.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 140, easing: "ease-in", fill: "forwards" }).finished.then(remove, remove);
    // WebKit can suspend animations while a window is occluded. Closing a
    // dialog must still complete even if its animation never advances.
    setTimeout(remove, 180);
  } else remove();
}

function cancelPlaylistForm() {
  if (modalRoot.dataset.requestId && !state?.capabilities?.automaticSync) send("cancelPlaylistSave", { requestID: modalRoot.dataset.requestId });
  modalRoot.dataset.requestId = "";
  closeModal();
}

function enterElement(element) {
  if (element.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    element.animate([{ opacity: 0, transform: "translateY(5px)" }, { opacity: 1, transform: "translateY(0)" }],
      { duration: 180, easing: "cubic-bezier(.2,.8,.2,1)" });
  }
}

function leaveElement(element) {
  if (!element.animate || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const rect = element.getBoundingClientRect();
  if (!rect.width || !rect.height || rect.bottom < 0 || rect.top > window.innerHeight) return;
  const ghost = element.cloneNode(true);
  ghost.removeAttribute("id"); ghost.removeAttribute("data-key");
  ghost.querySelectorAll("[id]").forEach((child) => child.removeAttribute("id"));
  ghost.className = "exit-ghost"; ghost.setAttribute("aria-hidden", "true"); ghost.setAttribute("inert", "");
  const appearance = getComputedStyle(element);
  Object.assign(ghost.style, { position: "fixed", pointerEvents: "none", zIndex: "4", overflow: "hidden",
    padding: appearance.padding, font: appearance.font, color: appearance.color,
    display: appearance.display, gridTemplateColumns: appearance.gridTemplateColumns,
    gap: appearance.gap, alignItems: appearance.alignItems, background: appearance.background,
    border: appearance.border, borderRadius: appearance.borderRadius,
    top: `${rect.top}px`, left: `${rect.left}px`, width: `${rect.width}px`, height: `${rect.height}px` });
  document.body.append(ghost);
  const remove = () => ghost.remove();
  ghost.animate([{ opacity: 1, transform: "translateX(0)" }, { opacity: 0, transform: "translateX(-6px)" }],
    { duration: 140, easing: "ease-out", fill: "forwards" }).finished.then(remove, remove);
  setTimeout(remove, 180);
}

function patchDOM(current, next) {
  if (current.nodeType !== next.nodeType || current.nodeName !== next.nodeName) {
    current.replaceWith(next);
    return next;
  }
  if (current.nodeType === Node.TEXT_NODE) {
    if (current.nodeValue !== next.nodeValue) current.nodeValue = next.nodeValue;
    return current;
  }
  for (const name of current.getAttributeNames()) {
    if (name === "open" && current.tagName === "DETAILS") continue;
    if (!next.hasAttribute(name)) current.removeAttribute(name);
  }
  for (const name of next.getAttributeNames()) {
    if (current.getAttribute(name) !== next.getAttribute(name)) current.setAttribute(name, next.getAttribute(name));
  }
  if (current.tagName === "INPUT") {
    current.checked = next.checked;
    if (current.value !== next.value) current.value = next.value;
  }
  const previousChildren = [...current.childNodes];
  let cursor = current.firstChild;
  for (const incoming of [...next.childNodes]) {
    const key = incoming.dataset?.key;
    const existing = key ? previousChildren.find((item) => item.dataset?.key === key)
      : cursor && !cursor.dataset?.key ? cursor : null;
    let attached;
    if (!existing) {
      current.insertBefore(incoming, cursor); attached = incoming;
      if (key) enterElement(incoming);
    } else {
      if (existing !== cursor) current.insertBefore(existing, cursor);
      attached = patchDOM(existing, incoming);
    }
    cursor = attached.nextSibling;
  }
  while (cursor) {
    const removed = cursor; cursor = cursor.nextSibling;
    if (removed.dataset?.key) leaveElement(removed);
    removed.remove();
  }
  if (current.tagName === "SELECT") current.value = next.value;
  return current;
}

function structureKey(value) {
  // All non-run state affects the page. Run activity/status affect buttons and
  // playlist labels; other run fields only affect the progress card.
  const { run, replacements, ...page } = value;
  return JSON.stringify([page, run.active, run.status, run.playlistStatuses]);
}

function send(action, details = {}) {
  const message = { action, ...details };
  if (window.webkit?.messageHandlers?.bridge) {
    window.webkit.messageHandlers.bridge.postMessage(message);
  } else if (window.pywebview?.api) {
    window.pywebview.api.dispatch(message).catch(() => showToast("The app could not complete this action. Try again."));
  }
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function folderDisplayName(path) {
  const parts = String(path || "").split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : String(path || "");
}

function safeErrorText(value) {
  return String(value || "Could not finish this item.")
    .replace(/https?:\/\/[^\s<>"']+/gi, "[link]")
    .replace(/(?:authorization|cookie|set-cookie)\s*:\s*[^\r\n]+/gi, "[credentials redacted]")
    .replace(/\b(?:access_token|refresh_token|oauth_token|token|password|client_secret)\s*[=:]\s*[^\s,;]+/gi, "[credential redacted]");
}

function playlistRunStatus(name) {
  const value = state.run.playlistStatuses?.[name];
  if (!state.run.active && value === "waiting") return "not started";
  if (!state.run.active && value === "syncing") {
    return ({ success: "complete", stopped: "stopped" })[state.run.status] || "needs attention";
  }
  return value;
}

function button(label, className, action, details = {}, disabled = false) {
  const element = node("button", `button ${className}`, label);
  element.type = "button";
  element.disabled = disabled;
  element.dataset.action = action;
  element.id = `${action}${details.id ? `-${details.id}` : ""}`;
  for (const [key, value] of Object.entries(details)) element.dataset[key] = value;
  return element;
}

function showToast(message) {
  toastNode.textContent = message;
  toastNode.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastNode.classList.remove("visible"), 2800);
}

function serviceClass(service) {
  if (service === "Spotify") return "spotify";
  if (service === "SoundCloud") return "soundcloud";
  return service === "YouTube Music" ? "music" : "youtube";
}

function safeExternalURL(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

function setTab(tab) {
  document.querySelectorAll(".exit-ghost").forEach((element) => element.remove());
  state.activeTab = tab;
  render();
}

function accountSummary(account, service) {
  if (!account || account.source === "publicAccess") return { tone: "public", text: "Public access", checked: "No account selected" };
  const check = account.verification;
  if (!check) return { tone: "untested", text: "Not tested", checked: "Open Account login to test this session" };
  const checkedDate = new Date(check.checkedAt);
  const validDate = Number.isFinite(checkedDate.getTime());
  const checked = validDate ? `Last checked ${checkedDate.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "Check time unavailable — test again";
  if (check.status === "signedIn" && validDate) {
    let text = check.accountName ? `Signed in as ${check.accountName}` : "Signed in";
    if (service === "soundcloud") text += check.planVerified && check.plan ? ` · ${check.plan}` : " · Plan unverified";
    return { tone: "signed-in", text, checked };
  }
  return { tone: check.status === "signedOut" ? "signed-out" : "unverified", text: check.status === "signedOut" ? "Signed out" : "Could not verify", checked };
}

function renderAccountAccess() {
  const section = node("section", "account-access");
  section.setAttribute("aria-label", "Account login and connection status");
  section.append(button("Account login", "secondary account-login", "showAccounts", {}, state.run.active));
  const statuses = node("div", "account-statuses");
  for (const [service, label] of [["soundcloud", "SoundCloud"], ["youtube", "YouTube / YouTube Music"]]) {
    const summary = accountSummary(state.accounts?.[service], service);
    const status = node("div", `account-status ${summary.tone}`);
    status.append(node("div", "account-service", label), node("div", "account-identity", summary.text), node("div", "account-checked", summary.checked));
    status.title = `${summary.text} · ${summary.checked}`;
    status.setAttribute("aria-label", `${label}: ${summary.text}. ${summary.checked}`);
    statuses.append(status);
  }
  section.append(statuses);
  return section;
}

function render() {
  if (!state) return;
  if (state.capabilities?.playlistLibrary) { renderLibraryShell(); return; }
  const focusedID = document.activeElement?.id;
  const focusedInput = document.activeElement;
  const selection = ["text", "search", "url", "tel", "password"].includes(focusedInput?.type)
    ? [focusedInput.selectionStart, focusedInput.selectionEnd] : null;
  const expanded = new Set([...app.querySelectorAll("details[data-persist]")].filter((item) => item.open).map((item) => item.dataset.persist));
  renderedStructureKey = structureKey(state);
  renderedRunKey = JSON.stringify(state.run);
  renderedReplacementsKey = JSON.stringify(state.replacements);
  runRegion = null;
  reviewSection = null; reviewList = null; reviewCountNode = null; reviewNodes = new Map(); reviewGroups = new Map();
  app.replaceChildren();
  const top = node("header", "topbar");
  const brand = node("div", "brand");
  brand.append(node("div", "brand-mark", "♫"));
  const brandText = node("div");
  brandText.append(node("div", "brand-name", "Playlist Sync"), node("div", "brand-sub", "MUSIC LIBRARY"));
  brand.append(brandText);
  top.append(brand, node("div", "system-pill", `LOCAL LIBRARY · ${state.platform === "Windows" ? "WINDOWS" : "MAC"}`));
  app.append(top);

  if (!state.libraryPath) {
    const setupMain = node("main", "setup-view"); setupMain.id = "main-content"; setupMain.tabIndex = -1;
    const hero = node("section", "hero");
    const copy = node("div");
    copy.append(node("p", "eyebrow", "A fresh start"), node("h1", "", "Your playlists,\none place."), node("p", "hero-copy", "Choose where your music lives. Playlist Sync will create one folder for each playlist."));
    hero.append(copy);
    setupMain.append(hero);
    setupMain.append(renderAccountAccess());
    const setup = node("section", "empty");
    setup.append(node("div", "empty-icon", "⌁"), node("div", "empty-title", "Choose your music folder"), node("p", "empty-copy", "Choose a folder for your playlists. Use Account login above when you need signed-in access."), button("Choose folder", "primary", "chooseLibrary"));
    setupMain.append(setup);
    app.append(setupMain);
    return;
  }

  const workspace = node("div", "workspace");
  const sidebar = node("aside", "sidebar");
  sidebar.append(node("div", "sidebar-label", "COLLECTION"));
  const tabs = node("nav", "tabbar");
  tabs.setAttribute("aria-label", "Library sections");
  const playlistTab = node("button", `tab ${state.activeTab !== "review" ? "active" : ""}`, "Playlists");
  playlistTab.type = "button";
  if (state.activeTab !== "review") playlistTab.setAttribute("aria-current", "page");
  playlistTab.prepend(node("span", "tab-icon", "▤"));
  playlistTab.append(node("span", "count", String(state.playlists.length)));
  playlistTab.addEventListener("click", () => setTab("playlists"));
  const pending = state.replacements.filter((item) => ["pending", "failed"].includes(item.status)).length;
  const reviewTab = node("button", `tab ${state.activeTab === "review" ? "active" : ""}`, "Review");
  reviewTab.type = "button";
  if (state.activeTab === "review") reviewTab.setAttribute("aria-current", "page");
  reviewTab.prepend(node("span", "tab-icon", "◷"));
  reviewCountNode = node("span", "count", String(pending));
  reviewTab.append(reviewCountNode);
  reviewTab.addEventListener("click", () => setTab("review"));
  tabs.append(playlistTab, reviewTab);
  sidebar.append(tabs);
  const preferences = { parallelDownloads: 3, audioProfile: "loudness", targetLoudness: -10, peakCeiling: -2, cleanSongNames:true,
    downloadRetries:5, concurrentFragments:1, sleepInterval:2, socketTimeout:30, rateLimitKbps:0, ...state.preferences };
  const settings = node("div", "sidebar-settings");
  settings.append(button("Download settings", "quiet sidebar-open", "showPreferences", {}, state.run.active),
    node("div", "settings-summary", `${preferences.autoParallelDownloads ? `Auto · up to ${preferences.parallelDownloads}` : `${preferences.parallelDownloads} parallel`} · ${{ balanced: "Balanced audio", loudness: "Matched loudness", original: "Check only" }[preferences.audioProfile] || "Check only"}`));
  sidebar.append(settings);

  const sidebarLibrary = node("div", "sidebar-library");
  sidebarLibrary.append(node("div", "sidebar-label", "MUSIC FOLDER"));
  const libraryPath = node("div", "library-path", folderDisplayName(state.libraryPath));
  libraryPath.title = state.libraryPath;
  libraryPath.setAttribute("aria-label", state.libraryPath);
  sidebarLibrary.append(libraryPath);
  sidebarLibrary.append(button("Change music folder…", "secondary sidebar-open", "chooseLibrary", {}, state.run.active));
  sidebarLibrary.append(button(state.platform === "Windows" ? "Open in Explorer" : "Open in Finder", "secondary sidebar-open", "openFolder"));
  sidebar.append(sidebarLibrary);
  workspace.append(sidebar);

  const content = node("main", "main-content");
  content.id = "main-content"; content.tabIndex = -1;
  const hero = node("section", "hero");
  const copy = node("div");
  copy.append(node("p", "eyebrow", "PLAYLIST SYNC  /  LIBRARY"), node("h1", "", state.activeTab === "review" ? "Review queue" : "Your playlists"), node("p", "hero-copy", state.activeTab === "review" ? "Check suggested replacements before they reach your library." : state.run.active ? "Checking your playlists and saving new songs." : "Sync to add new songs. Existing downloads are kept."));
  const syncAll = state.playlists.length ? button(state.run.active ? "Syncing…" : "↻  Sync all", "primary", "runAll", {}, state.run.active || !state.dependencies.ready)
    : button("＋  Add playlist", "primary", "addPlaylist");
  hero.append(copy, syncAll);
  content.append(hero);
  content.append(renderAccountAccess());

  if (!state.dependencies.ready) {
    const banner = node("div", "dependency-banner");
    banner.textContent = `This ${state.platform === "Windows" ? "PC" : "Mac"} is missing ${state.dependencies.missing.join(", ")}. Add these tools to the app bundle before syncing.`;
    content.append(banner);
  }

  runRegion = node("div", "run-region");
  if (state.run.active || state.run.status !== "ready") runRegion.append(renderRunCard());
  content.append(runRegion);
  if (state.activeTab === "review") content.append(renderReviews());
  else content.append(renderPlaylists());

  const footer = node("footer", "footer");
  footer.append(node("span", "", "ON-DEMAND SYNC"), node("span", "", `AUDIO · SAVED ON THIS ${state.platform === "Windows" ? "PC" : "MAC"}`));
  content.append(footer);
  workspace.append(content);
  app.append(workspace);
  for (const details of app.querySelectorAll("details[data-persist]")) if (expanded.has(details.dataset.persist)) details.open = true;
  if (focusedID) {
    const restored = document.getElementById(focusedID);
    restored?.focus?.({ preventScroll: true });
    if (selection) restored?.setSelectionRange?.(...selection);
  }
}

function renderRunCard() {
  const card = node("section", "run-card");
  const top = node("div", "run-top");
  const title = node("div");
  title.append(node("div", "run-label", state.run.active ? "Music is on its way" : runHeading(state.run.status)), node("div", "run-caption", state.run.message || `Your downloaded music stays safe on this ${state.platform === "Windows" ? "PC" : "Mac"}.`));
  top.append(title, node("div", "run-status", state.run.active ? "IN PROGRESS" : state.run.status.toUpperCase()));
  card.append(top);
  if (state.run.active && state.run.audioProcessingSlots) {
    card.append(node("p", "section-note", `Audio processing slots · ${state.run.audioProcessingSlots}`));
  }
  if (state.run.active && state.run.adaptiveDownloads && state.run.downloadWorkers) {
    card.append(node("p", "section-note adaptive-concurrency", `Auto · up to ${state.run.downloadWorkers} downloads at once · ceiling ${state.run.maxDownloadWorkers || 24}`));
  }
  const track = node("div", `progress-track${state.run.progressKnown ? "" : ""}`);
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-label", "Sync progress");
  track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100");
  if (state.run.progressKnown) track.setAttribute("aria-valuenow", String(Math.round(state.run.progress)));
  const fill = node("div", `progress-fill${state.run.active && !state.run.progressKnown ? " indeterminate" : ""}`);
  if (state.run.progressKnown) fill.style.width = `${Math.max(0, Math.min(100, state.run.progress))}%`;
  track.append(fill); card.append(track);
  const bottom = node("div", "run-bottom");
  const current = state.run.currentTrack ? `${state.run.currentPlaylist || "Playlist"} · ${state.run.currentTrack}` : (state.run.currentPlaylist || "Getting ready…");
  bottom.append(node("div", "run-track", current));
  const stats = node("div", "stats");
  stats.append(stat("NEW", state.run.downloaded), stat("SKIPPED", state.run.skipped), stat("ISSUES", state.run.failed));
  bottom.append(stats);
  if (state.run.active) bottom.append(button("Stop", "secondary", "stopRun"));
  card.append(bottom);
  if (state.run.activeTracks?.length) {
    const queue = node("div", "active-downloads");
    queue.setAttribute("aria-label", "Active downloads");
    for (const item of state.run.activeTracks) {
      const row = node("div", "active-download");
      row.dataset.key = item.id;
      const copy = node("div", "active-download-copy");
      copy.append(node("span", "active-download-title", item.title), node("span", "active-download-phase", item.phase || "Downloading"));
      const meter = node("div", "mini-progress");
      const fill = node("div"); fill.style.width = `${Math.min(100, Math.max(0, item.progress || 0))}%`;
      meter.append(fill); row.append(copy, meter); queue.append(row);
    }
    queue.append(node("p", "section-note", "Stop safely finishes active songs and keeps queued songs for your next sync."));
    card.append(queue);
  }
  if (state.run.audioResults?.length) {
    const results = node("details", "audio-results");
    results.dataset.persist = "audio-results";
    const warnings = state.run.audioResults.filter((item) => item.warnings).length;
    results.append(node("summary", "", `Audio checks · ${state.run.audioResults.length} recent${warnings ? ` · ${warnings} to review` : ""}`));
    for (const item of [...state.run.audioResults].reverse()) {
      const row = node("div", "audio-result");
      row.append(node("strong", "", item.title), node("span", "audio-measurement", `${item.loudness} · ${item.truePeak} · ${item.sampleRate}`),
        node("span", "section-note", `${item.profile === "balanced" ? "Balanced tone" : item.profile === "loudness" ? "Original tone" : "Check only"} · ${item.eq}`));
      if (item.source) row.append(node("span", "section-note", `Source: ${item.source}`));
      if (item.codec) row.append(node("span", "section-note", `Output: ${item.codec.toUpperCase()}${item.codec === "flac" ? " · Lossless encoding" : ""}`));
      if (item.reportID && state.capabilities?.audioQC) {
        const qc=node('button','button secondary','Audio QC');qc.disabled=libraryBusy();qc.onclick=()=>openAudioQC({playlist:item.playlist,reportID:item.reportID});row.append(qc);
      }
      if (item.outputStatus) row.append(node('span','section-note',audioOutcomeLabel(item.outputStatus)));
      if (item.warnings) row.append(node("p", "audio-warning", item.warnings));
      results.append(row);
    }
    card.append(results);
  }
  if (state.run.soundcloudAudio?.length) {
    const quality = node("details", "run-issues soundcloud-quality");
    quality.dataset.persist = "source-quality";
    quality.append(node("summary", "", `Selected SoundCloud audio (${state.run.soundcloudAudio.length})`), node("p", "section-note", "Source format and bitrate reported for this run. Most recent tracks shown first."));
    const list = node("ul", "issue-list");
    for (const entry of [...state.run.soundcloudAudio].reverse()) list.append(node("li", "", entry));
    quality.append(list);
    card.append(quality);
  }
  if (state.run.issues?.length) {
    const issueBox = node("div", "run-issues");
    const heading = node("div", "issue-heading-row");
    heading.append(node("div", "issue-heading", `${state.run.issues.length} sync errors and notices`),
      button("Review errors", "secondary", "reviewSyncErrors"));
    issueBox.append(heading);
    const issueList = node("ul", "issue-list");
    for (const issue of state.run.issues.slice(0, 3)) issueList.append(node("li", "", safeErrorText(issue)));
    if (state.run.issues.length > 3) issueList.append(node("li", "", `${state.run.issues.length - 3} more in the error report.`));
    issueBox.append(issueList);
    card.append(issueBox);
  }
  return card;
}

function stat(label, value) {
  const item = node("span");
  item.append(document.createTextNode(`${label} `), node("strong", "", String(value || 0)));
  return item;
}

function runHeading(status) {
  return ({ success: "Your library is up to date", issues: "Sync finished with a few issues", stopped: "Sync stopped safely", failed: "Sync could not start" })[status] || "Ready when you are";
}

function renderPlaylists() {
  const section = node("section");
  const head = node("div", "section-head");
  const sectionTitle = node("div", "section-title");
  sectionTitle.append(node("h2", "", "Source playlists"), node("div", "section-note", `${state.playlists.length} configured`));
  head.append(sectionTitle);
  if (state.playlists.length) head.append(button("＋  Add playlist", "secondary", "addPlaylist", {}, state.run.active));
  section.append(head);
  if (!state.playlists.length) {
    const empty = node("div", "empty");
    empty.append(node("div", "empty-icon", "♫"), node("div", "empty-title", "Your playlist library is ready"), node("p", "empty-copy", "Add a Spotify, SoundCloud, YouTube, or YouTube Music playlist. Its title will appear here once it’s added."));
    section.append(empty);
    return section;
  }
  const search = node("input", "playlist-search"); search.type = "search"; search.id = "playlist-search";
  search.placeholder = "Search playlists"; search.value = playlistQuery;
  search.setAttribute("aria-label", "Search playlists by name or service");
  const controls = node("div", "collection-controls");
  const sortLabel = node("label", "sort-label", "Sort by"); sortLabel.htmlFor = "playlist-sort";
  const sort = node("select", "sort-select"); sort.id = "playlist-sort";
  for (const [key, label] of [["name", "Alphabetically"], ["service", "Service provider"], ["added", "Recently added"]]) {
    const option = node("option", "", label); option.value = key; sort.append(option);
  }
  sort.value = state.playlistSort || "name";
  controls.append(search, sortLabel, sort); section.append(controls);
  const list = node("div", "playlist-list");
  const updateList = () => {
    list.replaceChildren();
    const query = playlistQuery.trim().toLocaleLowerCase();
    const indexes = new Map(state.playlists.map((item, index) => [item.id, index]));
    const title = (item) => item.title?.trim() || item.name;
    const compareNames = (a, b) => nameCollator.compare(title(a),title(b));
    const matches = state.playlists.filter((item) => `${item.name} ${item.title || ""} ${item.service}`.toLocaleLowerCase().includes(query))
      .sort((a, b) => sort.value === "service" ? a.service.localeCompare(b.service) || compareNames(a, b)
        : sort.value === "added" ? (Date.parse(b.addedAt) || 0) - (Date.parse(a.addedAt) || 0) || indexes.get(b.id) - indexes.get(a.id) : compareNames(a, b));
    for (const playlist of matches) list.append(renderPlaylistRow(playlist));
    if (!matches.length) {
      const empty = node("div", "search-empty", "No matching playlists.");
      const clear = node("button", "button quiet", "Clear search"); clear.type = "button";
      clear.onclick = () => { search.value = ""; playlistQuery = ""; updateList(); search.focus(); };
      empty.append(clear); list.append(empty);
    }
  };
  search.addEventListener("input", () => { playlistQuery = search.value; updateList(); });
  sort.addEventListener("change", () => { state.playlistSort = sort.value; updateList(); send("setPlaylistSort", { sort: sort.value }); });
  updateList();
  section.append(list);
  section.append(node("div", "library-note", "New tracks are added; your music is never removed."));
  return section;
}

function renderPlaylistRow(playlist) {
    const row = node("article", "playlist-row");
    row.dataset.key = playlist.id;
    const main = node("div", "playlist-main");
    main.append(node("div", `service-icon ${serviceClass(playlist.service)}`, playlist.service === "SoundCloud" ? "☁" : "▶"));
    const info = node("div", "playlist-info");
    const playlistTitle = playlist.title?.trim() || playlist.name;
    const titleLine = node("div", "playlist-title", playlistTitle);
    const url = safeExternalURL(playlist.url);
    const source = node(url ? "a" : "span", "playlist-service", playlist.service);
    if (url) { source.href = url; source.target = "_blank"; source.rel = "noopener"; source.title = "Open source playlist"; }
    info.append(titleLine, source);
    if (playlistTitle !== playlist.name) info.append(node("div", "playlist-folder-note", `Folder: ${playlist.name}`));
    const runStatus = playlistRunStatus(playlist.name);
    if (runStatus) info.append(node("span", `playlist-run-status ${runStatus.replaceAll(" ", "-")}`, runStatus));
    main.append(info);
    const actions = node("div", "row-actions");
    actions.append(button("Sync", "secondary", "runPlaylist", { id: playlist.id }, state.run.active || !state.dependencies.ready));
    const menu = node("details", "row-menu");
    const summary = node("summary", "", "•••"); summary.setAttribute("aria-label", `More actions for ${playlistTitle}`);
    const choices = node("div", "row-menu-items");
    choices.append(button("Edit playlist", "quiet", "editPlaylist", { id: playlist.id }, state.run.active),
      button("Older audio backups…", "quiet", "showAudioBackups", { id: playlist.id }),
    button("Audio QC reports", "quiet", "audioQCCatalog", { id: playlist.id }, libraryBusy()),
      button("Remove playlist", "quiet danger", "removePlaylist", { id: playlist.id }, state.run.active));
    menu.append(summary, choices);
    menu.addEventListener("keydown", (event) => { if (event.key === "Escape") { menu.open = false; summary.focus(); } });
    actions.append(menu);
    row.append(main, actions);
    return row;
}

function canApproveReplacement(item) {
  return ["pending", "failed"].includes(item.status) && ["drm", "youtube"].includes(item.kind) && Boolean(safeExternalURL(item.candidateURL));
}

function reviewIdentity(item) {
  const source = item.sourceID || item.originalURL || item.id;
  return JSON.stringify([item.kind, item.playlist, source, item.candidateURL]);
}

function reviewTitle(item) {
  if (item.title?.trim() && !["Unavailable track", "Unknown track"].includes(item.title)) return item.title;
  const service = item.kind === "drm" ? "SoundCloud" : "YouTube";
  let identifier = item.sourceID;
  if (!identifier && item.originalURL) {
    try { const url = new URL(item.originalURL); identifier = url.searchParams.get("v") || url.pathname.split("/").filter(Boolean).at(-1); } catch {}
  }
  return identifier ? `${service} track ${identifier}` : `Unidentified ${service} track`;
}

function visibleReviews() {
  const seen = new Set();
  const query = reviewQuery.trim().toLocaleLowerCase();
  return state.replacements.filter((item) => {
    if (!showReviewed && ["downloaded", "rejected", "declined"].includes(item.status)) return false;
    const identity = reviewIdentity(item);
    if (seen.has(identity)) return false;
    seen.add(identity);
    return !query || `${reviewTitle(item)} ${item.playlist} ${item.candidateTitle || ""} ${item.candidateService || ""} ${item.originalURL || ""} ${item.candidateURL || ""} ${item.notes || ""}`.toLocaleLowerCase().includes(query);
  }).sort((a, b) => a.playlist === b.playlist ? 0 : nameCollator.compare(a.playlist,b.playlist));
}

function renderReviews() {
  const section = node("section");
  reviewSection = section; reviewNodes = new Map(); reviewGroups = new Map(); reviewViewSignature=null;
  const head = node("div", "section-head");
  head.append(node("h2", "", "Replacement review"), node("div", "section-note", "Grouped by playlist · Nothing downloads without approval"));
  section.append(head);
  const search = node("input", "playlist-search review-search"); search.type = "search"; search.id = "review-search";
  search.placeholder = "Search songs, playlists, sources or track IDs"; search.value = reviewQuery;
  search.setAttribute("aria-label", "Search review songs, playlists, sources or track IDs");
  search.addEventListener("input", () => { reviewQuery = search.value; updateReviews(); });
  section.append(search);
  const reviewedCount = state.replacements.filter((item) => ["downloaded", "rejected", "declined"].includes(item.status)).length;
  reviewHistoryButton = node("button", "button quiet review-history-toggle"); reviewHistoryButton.type = "button";
  reviewHistoryButton.hidden = reviewedCount === 0;
  reviewHistoryButton.onclick = () => { showReviewed = !showReviewed; updateReviews(); };
  section.append(reviewHistoryButton);
  const toolbar = node("div", "review-toolbar");
  const selection = node("div", "review-selection");
  const label = node("label", "review-approval");
  const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.id = "review-select-all";
  label.append(checkbox, node("span", "", "Select all shown"));
  selection.append(label, node("p", "review-instructions", "Selection applies to the search results. Sync approved includes all saved approvals."));
  toolbar.append(selection, button("Sync approved (0)", "primary", "syncApprovedReplacements"));
  section.append(toolbar);
  reviewList = node("div", "review-list"); section.append(reviewList);
  reviewEmpty = node("div", "empty"); section.append(reviewEmpty);
  updateReviews();
  return section;
}

function reviewCardKey(item) {
  const { selectedForSync, ...content } = item;
  return JSON.stringify(content);
}

function updateReviews(forceSelection = false) {
  // An approval echo changes only selection. Avoid regrouping, searching and
  // moving rows when all saved card content still matches the attached cards.
  if (reviewSection && !reviewQuery && reviewViewSignature === `${reviewQuery}\0${showReviewed}` && state.replacements.length === reviewNodes.size &&
      state.replacements.every((item,index) => reviewSourceOrder[index] === item.id && reviewNodes.get(item.id)?.key === reviewCardKey(item))) {
    let available=0,selected=0;
    for (const item of state.replacements) {
      const entry=reviewNodes.get(item.id);
      if (entry.approvable) { available++; if (item.selectedForSync) selected++; }
      if (forceSelection || entry.selected !== Boolean(item.selectedForSync)) {
        const checkbox=entry.node.querySelector('input[type="checkbox"]');if (checkbox) checkbox.checked=Boolean(item.selectedForSync);
        setText(entry.node.querySelector('.status-label'),reviewStatus(item));entry.selected=Boolean(item.selectedForSync);
      }
    }
    updateApprovalControls(available,selected,selected);
    return;
  }
  if (reviewCountNode) setText(reviewCountNode,String(state.replacements.filter((item) => ["pending", "failed"].includes(item.status)).length));
  if (!reviewSection || !reviewList) return;
  const reviewedCount = state.replacements.filter((item) => ["downloaded", "rejected", "declined"].includes(item.status)).length;
  reviewHistoryButton.hidden = reviewedCount === 0;
  setText(reviewHistoryButton,showReviewed ? "Hide reviewed" : `Show reviewed (${reviewedCount})`);
  const visible = visibleReviews();
  const focusedID = document.activeElement?.id;
  const desired = new Set(visible.map((item) => item.id));
  for (const [id, entry] of reviewNodes) {
    if (!desired.has(id)) { if (!reviewQuery) leaveElement(entry.node); entry.node.remove(); reviewNodes.delete(id); }
  }
  const playlists = [...new Set(visible.map((item) => item.playlist))];
  for (const [name, group] of reviewGroups) if (!playlists.includes(name)) { group.node.remove(); reviewGroups.delete(name); }
  for (const name of playlists) {
    let group = reviewGroups.get(name);
    if (!group) {
      const container = node("section", "review-group"); const heading = node("h3", "review-group-heading", name);
      const list = node("div", "review-group-list"); container.append(heading, list);
      group = {node:container, list}; reviewGroups.set(name,group); reviewList.append(container);
    }
    // Move a group only when its order changes, leaving focus/scroll intact.
    const position = playlists.indexOf(name);
    if (reviewList.children[position] !== group.node) reviewList.insertBefore(group.node, reviewList.children[position] || null);
    let cursor = group.list.firstElementChild;
    for (const item of visible.filter((row) => row.playlist === name)) {
      const key = reviewCardKey(item); let entry = reviewNodes.get(item.id);
      if (!entry) {
        entry = {key,node:renderReviewCard(item),selected:Boolean(item.selectedForSync),approvable:canApproveReplacement(item)}; reviewNodes.set(item.id,entry);
        group.list.insertBefore(entry.node,cursor);
      } else if (entry.key !== key) {
        const replacement = renderReviewCard(item); if (cursor === entry.node) cursor = replacement;
        entry.node.replaceWith(replacement); entry = {key,node:replacement,selected:Boolean(item.selectedForSync),approvable:canApproveReplacement(item)}; reviewNodes.set(item.id,entry);
      }
      if (entry.node !== cursor) group.list.insertBefore(entry.node,cursor);
      if (forceSelection || entry.selected !== Boolean(item.selectedForSync)) {
        const checkbox = entry.node.querySelector('input[type="checkbox"]'); if (checkbox) checkbox.checked=Boolean(item.selectedForSync);
        entry.node.querySelector('.status-label').textContent = reviewStatus(item);
        entry.selected=Boolean(item.selectedForSync);
      }
      cursor=entry.node.nextElementSibling;
    }
  }
  reviewEmpty.hidden = visible.length > 0;
  if (!visible.length) {
    reviewEmpty.replaceChildren(node("div","empty-title",reviewQuery ? "No matching review items" : reviewedCount ? "All reviewed" : "Nothing to review"),
      node("p","empty-copy",reviewQuery ? "Search a song, playlist, source or track ID. Clear search to see the queue." : "Your decisions are saved. Unavailable tracks appear here when they need attention."));
    if (reviewQuery) { const clear=node('button','button quiet','Clear search');clear.onclick=()=>{reviewQuery='';const input=document.getElementById('review-search');input.value='';updateReviews();input.focus();};reviewEmpty.append(clear); }
  }
  const available = visible.filter(canApproveReplacement);
  const selected = available.filter((item) => item.selectedForSync).length;
  const allApproved = state.replacements.filter((item) => canApproveReplacement(item) && item.selectedForSync).length;
  updateApprovalControls(available.length,selected,allApproved);
  reviewViewSignature=`${reviewQuery}\0${showReviewed}`;reviewSourceOrder=state.replacements.map((item)=>item.id);
  if (focusedID) document.getElementById(focusedID)?.focus?.({preventScroll:true});
}

function updateApprovalControls(available,selected,allApproved) {
  const selectAll = reviewSection.querySelector('#review-select-all');
  selectAll.checked=available>0 && selected===available;selectAll.indeterminate=selected>0 && selected<available;
  selectAll.disabled=state.run.active || !available;
  const sync=reviewSection.querySelector('#syncApprovedReplacements');setText(sync,`Sync approved (${allApproved})`);
  sync.disabled=state.run.active || !state.dependencies.ready || allApproved===0;
}

function reviewStatus(item) {
  if (["pending","failed"].includes(item.status) && !canApproveReplacement(item)) return "Needs a link";
  if (item.selectedForSync && item.status==='pending') return 'approved';
  return item.status;
}

function renderReviewCard(item) {
  const card = node("article", "review-card");
  const detail = node("div");
  detail.append(node("div", "review-title", reviewTitle(item)), node("div", "review-meta", item.kind === "drm" ? "Original source: SoundCloud" : "Original source: YouTube"));
  if (item.originalURL) {
    const originalURL = safeExternalURL(item.originalURL);
    const playlistLink = item.kind === 'drm' && originalURL && new URL(originalURL).pathname.includes('/sets/');
    const original = node(originalURL ? "a" : "div", "review-url", originalURL ? playlistLink ? "Open source playlist" : "Open original track" : "Original link unavailable");
    if (originalURL) { original.href = originalURL; original.target = "_blank"; original.rel = "noopener"; }
    detail.append(original);
  }
  const sourcePlaylist = safeExternalURL(item.sourcePlaylistURL || state.playlists.find((playlist) => playlist.name === item.playlist)?.url);
  if (sourcePlaylist && sourcePlaylist !== safeExternalURL(item.originalURL)) {
    const link = node("a", "review-url", "Open source playlist");link.href=sourcePlaylist;link.target="_blank";link.rel="noopener";detail.append(link);
  }
  const candidateURL = safeExternalURL(item.candidateURL);
  const source = node("div", "review-source", candidateURL ? item.candidateTitle || `Suggested ${item.candidateService || "source"}` : "No usable replacement found");
  if (candidateURL) {
    const link=node("a","review-url",item.candidateURL);link.href=candidateURL;link.target="_blank";link.rel="noopener";source.append(link);
  } else {
    source.append(node("p", "review-explanation", reviewTitle(item).includes(" track ") || reviewTitle(item).startsWith("Unidentified")
      ? "The original service did not provide a song title. Use the source ID and playlist to identify it, then add a replacement link. Nothing can be approved until a link is supplied."
      : "Search could not identify a usable recording. Add a direct link to the same song, or dismiss this item."));
  }
  detail.append(source);
  if (item.notes || item.error) {
    const diagnostics=node("details","review-diagnostics");diagnostics.append(node("summary","","Why this needs attention"),node("div","review-meta",safeErrorText(item.error || item.notes)));detail.append(diagnostics);
  }
  const actions = node("div", "review-actions");
  const statusLabel = reviewStatus(item);
  actions.append(node("div", `status-label ${item.status}`, statusLabel));
  if (item.status === "pending" || item.status === "failed") {
    if (canApproveReplacement(item)) {
    const approval = node("label", "review-approval");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.id = `approval-${item.id}`;
    checkbox.checked = Boolean(item.selectedForSync);
    checkbox.disabled = state.run.active || !canApproveReplacement(item);
    checkbox.dataset.id = item.id;
    checkbox.setAttribute("aria-label", `Approve ${reviewTitle(item)}`);
    approval.append(checkbox, node("span", "", "Approved"));
    actions.append(approval);
    }
    actions.append(button(candidateURL ? "Change link…" : "Add replacement link…", "secondary", "editReplacement", {id:item.id},state.run.active));
    actions.append(button("Dismiss", "quiet danger", "declineReplacement", { id: item.id }, state.run.active));
  }
  card.append(detail, actions);
  return card;
}

function openReplacementModal(item) {
  if (!item) return;
  modalRoot.replaceChildren();modalRoot.dataset.requestId="";
  const scrim=node("div","modal-scrim"),modal=node("section","modal"),form=node("form");
  form.append(node("h2","","Replacement link"),node("p","",`Identify ${reviewTitle(item)} from ${item.playlist}. Saving a link does not approve or download it.`));
  const title=makeField("Song title, if known","text","replacement-title",["Unavailable track","Unknown track"].includes(item.title) ? "" : item.title || "", "Artist — song");title.input.required=false;
  const url=makeField(item.kind==='drm' ? "Direct YouTube video link" : "Direct YouTube, SoundCloud or Bandcamp track link","url","replacement-url",item.candidateURL || "","https://…");
  form.append(title.element,url.element,node("p","form-error"));
  const actions=node('div','modal-actions'),cancel=button('Cancel','secondary','closeModal');cancel.onclick=closeModal;
  const save=node('button','button primary','Save link for review');save.type='submit';actions.append(cancel,save);form.append(actions);
  form.addEventListener('submit',(event)=>{event.preventDefault();save.disabled=true;send('saveReplacementLink',{id:item.id,url:url.input.value.trim(),title:title.input.value.trim()});});
  modal.append(form);scrim.append(modal);mountModal(scrim,url.input);modalRoot.dataset.form='replacement';
}

function openAudioBackups(playlist) {
  if (!playlist) return;
  modalRoot.replaceChildren();modalRoot.dataset.requestId="";
  const scrim=node('div','modal-scrim'),modal=node('section','modal');
  modal.append(node('h2','','Older audio backups'),node('p','',`Earlier versions may have saved original downloads for ${playlist.name}. The folder contains those older copies. New downloads keep the finished song and its QC report.`));
  const actions=node('div','modal-actions'),cancel=button('Close','secondary','closeModal');cancel.onclick=closeModal;
  const open=button('Open backup folder','primary','openOriginals',{id:playlist.id});open.onclick=()=>{send('openOriginals',{id:playlist.id});closeModal();};
  actions.append(cancel,open);modal.append(actions);scrim.append(modal);mountModal(scrim,open);
}

function openPlaylistModal(playlist = null, droppedLinks = "") {
  modalRoot.replaceChildren();
  modalRoot.dataset.requestId = "";
  modalRoot.dataset.saveLabel = playlist ? "Save changes" : "Add playlist";
  const scrim = node("div", "modal-scrim");
  const modal = node("section", "modal");
  const form = document.createElement("form");
  form.append(node("h2", "", playlist ? "Edit playlist" : "Add a playlist"), node("p", "", "Paste one or more playlist links, one per line. You can mix Spotify, SoundCloud, YouTube, and YouTube Music. Spotify songs are matched to YouTube Music when you sync. Use public Spotify playlists."));
  const nameField = makeField(playlist ? "Folder name" : "Folder name (optional)", "text", "playlist-name", playlist?.name || "", state.capabilities?.automaticSync ? "Use a name from the link" : "Use the playlist title");
  nameField.input.required = Boolean(playlist);
  const urlField = makeField("Playlist links (one per line)", "text", "playlist-url-input", "", "https://…");
  const links = document.createElement("textarea");
  links.id = urlField.input.id; links.required = true; links.rows = 5;
  links.placeholder = "https://…\nhttps://…";
  links.value = (playlist?.sources || (playlist ? [{url:playlist.url}] : [])).map(source => source.url).join("\n");
  if (droppedLinks) links.value = droppedLinks;
  urlField.input.replaceWith(links); urlField.input = links;
  form.append(urlField.element, nameField.element);
  const error = node("div", "form-error");
  form.append(error);
  const actions = node("div", "modal-actions");
  const cancel = button("Cancel", "secondary", "closeModal");
  actions.append(cancel);
  const save = node("button", "button primary", playlist ? "Save changes" : "Add playlist");
  save.type = "submit"; actions.append(save); form.append(actions);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (modalRoot.dataset.requestId) return;
    const isLink = value => /^https?:\/\//i.test(value.trim());
    if (isLink(nameField.input.value) && !isLink(links.value) && !links.value.trim().includes("\n")) {
      [links.value, nameField.input.value] = [nameField.input.value.trim(), links.value.trim()];
    }
    if (!links.value.trim().split(/\r?\n/).filter(line => line.trim()).every(isLink)) {
      error.textContent = "Paste the playlist URL into Playlist links.";
      links.focus();
      return;
    }
    const requestID = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    modalRoot.dataset.requestId = requestID;
    save.disabled = true;
    save.textContent = state.capabilities?.automaticSync ? "Saving…" : "Checking…";
    error.textContent = state.capabilities?.automaticSync ? "" : "Checking playlist access…";
    send("savePlaylist", { requestID, id: playlist?.id || "", name: nameField.input.value.trim(), url: urlField.input.value.trim() });
  });
  scrim.addEventListener("click", (event) => { if (event.target === scrim) cancelPlaylistForm(); });
  form.addEventListener("click", (event) => { const target = event.target.closest("[data-action=closeModal]"); if (target) cancelPlaylistForm(); });
  modal.append(form); scrim.append(modal); mountModal(scrim, playlist ? nameField.input : urlField.input);
}

function openPreferencesModal() {
  modalRoot.replaceChildren();
  modalRoot.dataset.requestId = "";
  const preferences = { parallelDownloads: 3, audioProfile: "loudness", targetLoudness: -10, peakCeiling: -2, cleanSongNames:true,
    downloadRetries:5, concurrentFragments:1, sleepInterval:2, socketTimeout:30, rateLimitKbps:0, ...state.preferences };
  const scrim = node("div", "modal-scrim");
  const modal = node("section", "modal preferences-modal");
  const form = node("form");
  form.append(node("h2", "", "Download settings"), node("p", "", "Set your defaults once. Changes apply to future downloads."));
  function select(label, id, value, options, help) {
    const field = node("div", "field");
    const caption = node("label", "", label); caption.htmlFor = id;
    const input = node("select"); input.id = id;
    for (const [key, text] of options) { const option = node("option", "", text); option.value = key; input.append(option); }
    input.value = String(value);
    const note = node("p", "field-note", help); note.id = `${id}-help`;
    input.setAttribute("aria-describedby", note.id);
    field.append(caption, input, note); form.append(field);
    return input;
  }
  const workers = select("Simultaneous downloads", "parallel-downloads", preferences.autoParallelDownloads ? "auto" : preferences.parallelDownloads,
    [["auto", "Auto · up to 24"], ...Array.from({ length: 24 }, (_, index) => index + 1).map((number) => [String(number), `${number}${number === 3 ? " · Default" : ""}`])],
    "Auto starts at 3, tries up to 24 based on download speed, and backs off when a service throttles requests. Audio processing uses separate slots sized to this computer. Stop safely lets active songs finish.");
  const profile = select("Audio finishing", "audio-profile", preferences.audioProfile,
    [["balanced", "Balanced · Gentle EQ and matched loudness"], ["loudness", "Loudness only · Preserve tone and dynamics"], ["original", "Check only · No EQ or loudness changes"]],
    "New songs use 256 kbps AAC-LC. The app copies compatible audio when it can and converts it when needed. Balanced also adjusts tone by up to 2 dB.");
  const target = select("Loudness target", "target-loudness", preferences.targetLoudness,
    Array.from({length:19}, (_, index) => {
      const value = -6 - index;
      return [String(value), `−${-value} LUFS${value === -10 ? " · Default" : ""}`];
    }),
    "The app adjusts the whole track by one amount. Peaks may require a quieter result.");
  const ceiling = select("True-peak ceiling", "peak-ceiling", preferences.peakCeiling,
    Array.from({length:12}, (_, index) => {
      const value = -(index + 1) / 2;
      return [String(value), `−${-value} dBTP${value === -2 ? " · Default" : ""}`];
    }),
    "The app measures the AAC output and gives this ceiling priority over the loudness target.");
  const updateTarget = () => { target.disabled = ceiling.disabled = profile.value === "original"; };
  profile.addEventListener("change", updateTarget); updateTarget();
  const cleanupLabel=node('label','cleanup-label'),cleanup=node('input');cleanup.type='checkbox';cleanup.id='clean-song-names';cleanup.checked=preferences.cleanSongNames;
  cleanupLabel.append(cleanup,node('span','','Clean up song names'));form.append(cleanupLabel,
    node('p','field-note','On by default. Remove upload labels and artist prefixes from filenames and title tags. Keep remix, live and edit versions. Applies to M4A and FLAC songs; switching off keeps current names and does not undo earlier cleanup.'));
  const advanced=node('details','download-controls');advanced.append(node('summary','','Download controls · yt-dlp'));
  function number(label,id,key,min,max,help) {
    const field=makeField(label,'number',id,preferences[key],'');field.input.min=String(min);field.input.max=String(max);field.input.step='1';
    const note=node('p','field-note',help);note.id=`${id}-help`;field.input.setAttribute('aria-describedby',note.id);field.element.append(note);advanced.append(field.element);return field.input;
  }
  const retries=number('Download and fragment retries','download-retries','downloadRetries',0,20,'0–20. Five by default. Requests use bounded backoff; removed songs and DRM cannot be fixed by retries.');
  const fragments=number('Fragments per track','concurrent-fragments','concurrentFragments',1,4,'1–4. Keep 1 for reliable service pacing. More fragments multiply requests across simultaneous tracks.');
  const sleep=number('Wait before each download (seconds)','sleep-interval','sleepInterval',0,30,'0–30 seconds. Two by default to reduce rapid requests.');
  const timeout=number('Connection timeout (seconds)','socket-timeout','socketTimeout',5,120,'5–120 seconds. Thirty by default; applies to network connections, not the whole song. Account and playlist checks also have fixed safety timeouts.');
  const rate=number('Speed limit per track (KiB/s)','rate-limit-kbps','rateLimitKbps',0,100000,'0 means unlimited. Each active track has its own limit.');
  form.append(advanced,node('p','preservation-note','Each new song keeps its QC report and artwork. You can reopen the report from the playlist.'));
  const actions = node("div", "modal-actions");
  const cancel = node("button", "button secondary", "Cancel"); cancel.type = "button"; cancel.onclick = closeModal;
  const save = node("button", "button primary", "Save settings"); save.type = "submit";
  actions.append(cancel, save); form.append(actions);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    send("savePreferences", { parallelDownloads: workers.value === "auto" ? 24 : Number(workers.value), autoParallelDownloads: workers.value === "auto",
      audioProfile: profile.value, targetLoudness: Number(target.value), peakCeiling: Number(ceiling.value),
      cleanSongNames:cleanup.checked,downloadRetries:Number(retries.value),concurrentFragments:Number(fragments.value),sleepInterval:Number(sleep.value),socketTimeout:Number(timeout.value),rateLimitKbps:Number(rate.value) });
    closeModal();
  });
  scrim.addEventListener("click", (event) => { if (event.target === scrim) closeModal(); });
  modal.append(form); scrim.append(modal); mountModal(scrim, workers);
}

function makeField(labelText, type, id, value, placeholder) {
  const field = node("div", "field");
  const label = node("label", "", labelText); label.htmlFor = id;
  const input = document.createElement("input"); input.type = type; input.id = id; input.value = value; input.placeholder = placeholder; input.required = true;
  field.append(label, input);
  return { element: field, input };
}

function openSyncErrorsModal() {
  modalRoot.replaceChildren();
  const scrim = node("div", "modal-scrim");
  const modal = node("section", "modal sync-errors-modal");
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-label", "Sync errors");
  modal.append(node("h2", "", "Review sync errors"),
    node("p", "", "Errors from this sync run, including the affected playlist and song. Completed music stays saved. You can copy this report when asking for help."));
  const report = node("textarea", "sync-error-report");
  report.readOnly = true;
  report.setAttribute("aria-label", "Sync error report");
  const issues = state.run.issues || [];
  report.value = [`Playlist Sync — ${state.platform || "Mac"}`, `Run status: ${state.run.status}`,
    `New: ${state.run.downloaded || 0} · Skipped: ${state.run.skipped || 0} · Issues: ${state.run.failed || 0}`,
    "", ...issues.map((issue, index) => `${index + 1}. ${safeErrorText(issue)}`)].join("\n");
  const actions = node("div", "modal-actions");
  const copy = node("button", "button secondary", "Copy report");
  copy.type = "button";
  copy.addEventListener("click", async () => {
    try {
      if (!window.navigator?.clipboard?.writeText) throw new Error("Clipboard unavailable");
      await window.navigator.clipboard.writeText(report.value);
      showToast("Error report copied.");
    } catch {
      report.focus(); report.select();
      showToast(`Report selected. Press ${state.platform === "Windows" ? "Ctrl" : "Command"}+C to copy.`);
    }
  });
  const close = node("button", "button primary", "Close");
  close.type = "button";
  close.addEventListener("click", closeModal);
  scrim.addEventListener("click", (event) => { if (event.target === scrim) closeModal(); });
  actions.append(copy, close);
  modal.append(report, actions); scrim.append(modal); mountModal(scrim, report);
}

app.addEventListener("click", (event) => {
  const target = event.target.closest("[data-action]");
  if (!target || target.disabled) return;
  const { action, id } = target.dataset;
  if (action === "chooseLibrary") send("chooseLibrary");
  else if (action === "showAccounts") send("showAccounts");
  else if (action === "showPreferences") openPreferencesModal();
  else if (action === "openFolder") send("openFolder");
  else if (action === "openPlaylistFolder") send("openPlaylistFolder", { id });
  else if (action === "checkUpdates") send("checkUpdates", id ? { id } : {});
  else if (action === "cancelLibraryCheck") send("cancelLibraryCheck");
  else if (action === "viewLog") send("viewLog");
  else if (action === "openOriginals") send("openOriginals", { id });
  else if (action === "scanAudioFolder") openAudioQC({folder:true}, "scanFolder");
  else if (action === "audioQCCatalog") openAudioQC({playlistID:id},'catalog');
  else if (action === "showAudioBackups") openAudioBackups(state.playlists.find((item) => item.id === id));
  else if (action === "editReplacement") openReplacementModal(state.replacements.find((item) => item.id === id));
  else if (action === "addPlaylist") openPlaylistModal();
  else if (action === "editPlaylist") openPlaylistModal(state.playlists.find((item) => item.id === id));
  else if (action === "removePlaylist") send("removePlaylist", { id });
  else if (action === "runAll") send("runAll");
  else if (action === "runPlaylist") send("runPlaylist", { id });
  else if (action === "stopRun") send("stopRun");
  else if (action === "reviewSyncErrors") {
    if (state.capabilities?.playlistLibrary) { libraryFilter = "issues"; renderLibraryShell(); }
    else openSyncErrorsModal();
  }
  else if (action === "syncApprovedReplacements") send("syncApprovedReplacements");
  else if (action === "declineReplacement") send("declineReplacement", { id });
  target.closest(".row-menu")?.removeAttribute("open");
});

app.addEventListener("change", (event) => {
  const checkbox = event.target.closest('.review-approval input[type="checkbox"]');
  if (!checkbox || checkbox.disabled) return;
  if (checkbox.id === "review-select-all") send("setAllReplacementApprovals", { approved: checkbox.checked, ids: visibleReviews().filter(canApproveReplacement).map((item) => item.id) });
  else send("setReplacementApproval", { id: checkbox.dataset.id, approved: checkbox.checked });
});

window.receiveState = (newState) => {
  const previousState = state;
  const previousStatus = state?.run.status;
  state = { activeTab: state?.activeTab || "playlists", ...newState };
  if (previousState?.libraryPath !== state.libraryPath) {
    playlistQuery="";reviewQuery="";showReviewed=false;
    librarySelected.clear(); selectedPlaylists.clear(); songSorts.clear(); libraryExpanded.clear(); libraryRepairs.clear(); libraryFilter="all";
    if (state.playlists[0]) libraryExpanded.add(state.playlists[0].id);
  }
  if (state.capabilities?.playlistLibrary) {
    const key = JSON.stringify([structureKey(state), state.replacements]);
    if (key !== libraryRenderedKey) { renderLibraryShell(); libraryRenderedKey=key; }
    else updateLibraryActivity();
    return;
  }
  if (state.run.status !== previousStatus) {
    const announcer = document.getElementById("announcer");
    if (announcer) announcer.textContent = state.run.message || runHeading(state.run.status);
  }
  if (structureKey(state) !== renderedStructureKey) {
    const previousIDs = new Set(previousState?.playlists.map((item) => item.id) || []);
    const currentIDs = new Set(state.playlists.map((item) => item.id));
    const sameLibrary = previousState?.libraryPath === state.libraryPath;
    if (sameLibrary && state.activeTab !== "review") {
      for (const row of app.querySelectorAll(".playlist-row[data-key]")) if (!currentIDs.has(row.dataset.key)) leaveElement(row);
    }
    render();
    if (sameLibrary && state.activeTab !== "review") {
      for (const row of app.querySelectorAll(".playlist-row[data-key]")) if (!previousIDs.has(row.dataset.key)) enterElement(row);
    }
    return;
  }
  const replacementsKey = JSON.stringify(state.replacements);
  if (replacementsKey !== renderedReplacementsKey) {
    updateReviews();
    renderedReplacementsKey = replacementsKey;
  }
  const runKey = JSON.stringify(state.run);
  if (runKey !== renderedRunKey) {
    if (runRegion) {
      const audioOpen = runRegion.querySelector(".audio-results")?.open;
      const focusedID = runRegion.contains?.(document.activeElement) ? document.activeElement.id : null;
      if (state.run.active || state.run.status !== "ready") {
        const next = renderRunCard();
        if (runRegion.firstElementChild) patchDOM(runRegion.firstElementChild, next);
        else runRegion.append(next);
      } else runRegion.replaceChildren();
      const audioDetails = runRegion.querySelector(".audio-results");
      if (audioDetails && audioOpen) audioDetails.open = true;
      if (focusedID) document.getElementById(focusedID)?.focus?.({ preventScroll: true });
    }
    renderedRunKey = runKey;
  }
};
window.receiveNotice = (notice) => {
  if (notice?.message) {
    showToast(notice.message);
    if (modalRoot.dataset.form === 'replacement' && notice.message.startsWith('Replacement link saved')) { modalRoot.dataset.form='';closeModal(); }
  }
  if (notice?.error) {
    if (reviewSection) updateReviews(true);
    const error = document.querySelector(".form-error");
    const submit = modalRoot.querySelector('[type="submit"]');if (submit) submit.disabled=false;
    if (error) error.textContent = notice.error; else showToast(notice.error);
  }
};
window.receivePlaylistSaveResult = (result) => {
  if (!result || result.requestID !== modalRoot.dataset.requestId) return;
  if (result.error) {
    const error = modalRoot.querySelector(".form-error");
    const save = modalRoot.querySelector('button[type="submit"]');
    const cancel = modalRoot.querySelector('[data-action="closeModal"]');
    if (error) error.textContent = result.error;
    if (save) { save.disabled = false; save.textContent = modalRoot.dataset.saveLabel || "Save playlist"; }
    if (cancel) cancel.disabled = false;
    modalRoot.dataset.requestId = "";
    return;
  }
  closeModal();
  modalRoot.dataset.requestId = "";
  showToast(result.successMessage || "Playlist saved.");
};

// Windows account imports use a native file picker and encrypted current-user
// storage. Cookie contents never enter the web page or its persistent state.
window.openWindowsAccounts = (accounts) => {
  modalRoot.replaceChildren();
  const scrim = node("div", "modal-scrim");
  const modal = node("section", "modal");
  modal.append(node("h2", "", "Accounts"), node("p", "", "Public playlists work without an account. For signed-in access, import a Netscape cookies.txt export. Imports are encrypted for your Windows account. Reimport when a session expires."));
  for (const [service, label] of [["youtube", "YouTube / YouTube Music"], ["soundcloud", "SoundCloud"]]) {
    modal.append(node("h3", "", label), node("p", "", accounts[service] ? "Cookie export saved" : "Public access"));
    const actions = node("div", "modal-actions");
    const importButton = node("button", "button secondary", "Import cookies…");
    importButton.onclick = () => send("importAccountCookies", { service });
    const testButton = node("button", "button secondary", "Test connection");
    testButton.disabled = !accounts[service];
    testButton.onclick = () => { showToast("Checking account connection…"); send("testAccount", { service }); };
    actions.append(importButton, testButton);
    modal.append(actions);
  }
  const actions = node("div", "modal-actions");
  const disconnect = node("button", "button quiet danger", "Disconnect both accounts");
  disconnect.onclick = () => send("disconnectAccounts");
  const close = node("button", "button primary", "Done");
  close.onclick = closeModal;
  actions.append(disconnect, close); modal.append(actions);
  scrim.append(modal); mountModal(scrim, modal.querySelector("button"));
};

if (window.webkit?.messageHandlers?.bridge || window.pywebview?.api) send("getState");
else window.addEventListener("pywebviewready", () => send("getState"), { once: true });

// Playlist inventory UI is capability-gated. Older Windows hosts keep their
// supported playlist/review workflow and never receive new bridge actions.
const librarySelected = new Map();
const selectedPlaylists = new Set();
const songSorts = new Map();
function droppedPlaylistLinks(event) {
  return (event.dataTransfer?.getData("text/uri-list") || event.dataTransfer?.getData("text/plain") || "")
    .split(/\r?\n/).map(line => line.trim()).filter(line => /^https?:\/\//i.test(line)).join("\n");
}
app.addEventListener("dragover", event => {
  if (state?.capabilities?.automaticSync && !modalRoot.firstElementChild) event.preventDefault();
});
app.addEventListener("drop", event => {
  if (!state?.capabilities?.automaticSync || modalRoot.firstElementChild) return;
  event.preventDefault();
  const links = droppedPlaylistLinks(event);
  if (links) openPlaylistModal(null, links);
});
const libraryExpanded = new Set();
const libraryRepairs = new Set();
let libraryFilter = "all";
let libraryRenderedKey = null;

function libraryBusy() { return Boolean(state.run.active || state.libraryCheck?.active); }
function librarySnapshot(playlist) { return state.inventory?.playlists?.[playlist.id] || {}; }
function libraryTrackToken(playlistID, trackID) { return `${playlistID}\0${trackID}`; }
function libraryTrackReviews(playlist, track) {
  const expectedKind = playlist.service === "SoundCloud" ? "drm" : "youtube";
  return state.replacements.filter(item => item.playlist === playlist.name && item.kind === expectedKind &&
    ((track.reviewIDs || []).includes(item.id) || item.inventoryTrackID===track.id || track.sourceID && item.sourceID === track.sourceID || track.url && safeExternalURL(item.originalURL) === safeExternalURL(track.url)));
}
function libraryHasIssue(playlist, track) {
  return Boolean(track.issue || track.downloadState !== "downloaded" && libraryTrackReviews(playlist, track).some(item => ["pending", "failed"].includes(item.status)));
}
function libraryTrackMatches(playlist, track) {
  const q = playlistQuery.trim().toLocaleLowerCase();
  return (!q || `${playlist.name} ${playlist.title || ""} ${playlist.service} ${track.title} ${track.artist} ${track.sourceID}`.toLocaleLowerCase().includes(q)) &&
    (libraryFilter === "all" || libraryFilter === "missing" && track.downloadState === "missing" || libraryFilter === "issues" && libraryHasIssue(playlist, track));
}
function libraryAction(label, action, playlist, track, disabled = false, primary = false) {
  const control = button(label, primary ? "primary" : "secondary", action, {}, disabled);
  control.removeAttribute("id");
  if (playlist) control.dataset.playlistId = playlist.id;
  if (track) control.dataset.trackId = track.id;
  return control;
}
function libraryDate(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? `Checked ${date.toLocaleString([], {month:"short",day:"numeric",hour:"numeric",minute:"2-digit"})}` : "Not checked yet";
}
function renderLibraryShell() {
  if (!state) return;
  const focusedID = document.activeElement?.id;
  const caret = document.activeElement?.type === "search" ? [document.activeElement.selectionStart,document.activeElement.selectionEnd] : null;
  const detailsOpen = new Set([...app.querySelectorAll('details[data-persist][open]')].map(item=>item.dataset.persist));
  const currentTokens = new Set(state.playlists.flatMap(p=>(librarySnapshot(p).tracks || []).filter(t=>t.downloadState!=="downloaded").map(t=>libraryTrackToken(p.id,t.id))));
  for (const token of librarySelected.keys()) if (!currentTokens.has(token)) librarySelected.delete(token);
  for (const id of selectedPlaylists) if (!state.playlists.some(p => p.id === id)) selectedPlaylists.delete(id);
  const shell = node("div", "library-shell");
  const workspace = node("div", "workspace");
  const sidebar = node("aside", "sidebar library-sidebar");
  const brand = node("div", "brand");
  const icon = node("img", "brand-app-icon"); icon.src = "app-icon.png"; icon.alt = ""; icon.width = 32; icon.height = 32;
  brand.append(state.capabilities?.automaticSync ? icon : node("div", "brand-mark", "♫"),node("div","brand-name","Playlist Sync")); sidebar.append(brand);
  const busy = libraryBusy();
  sidebar.append(button("Your playlists", "quiet library-nav active", "libraryAll"),
    button(state.libraryCheck?.active && !state.run.active ? "Checking…" : "Check for updates", "secondary library-nav", "checkUpdates", {}, busy || !state.playlists.length || !state.dependencies.ready),
    button("Stop", "quiet library-nav", "stopRun", {}, !busy));
  if (!state.capabilities?.automaticSync) sidebar.append(button("Sync all", "primary library-nav", "runAll", {}, busy || !state.playlists.length || !state.dependencies.ready));
  sidebar.append(node("div", "sidebar-label library-manage-label", "MANAGE"),
    button("Account login", "quiet library-nav", "showAccounts", {}, busy),
    button("Download settings", "quiet library-nav", "showPreferences", {}, busy));
  if (state.capabilities?.automaticSync) sidebar.append(button("Scan audio folder…", "quiet library-nav", "scanAudioFolder", {}, busy || !state.dependencies.ready));
  const issues=state.playlists.reduce((count,p)=>count+(librarySnapshot(p).tracks||[]).filter(t=>t.present&&libraryHasIssue(p,t)).length,0);
  sidebar.append(button(`Review errors${issues ? ` (${issues})` : ""}`, "quiet library-nav", "reviewSyncErrors"),button("View log", "quiet library-nav", "viewLog"));
  const bottom = node("div", "sidebar-library");
  const accountStatus = renderAccountAccess(); accountStatus.querySelector('.account-login')?.remove();
  bottom.append(accountStatus,node("div","sidebar-label","MUSIC FOLDER"),node("div","library-path",folderDisplayName(state.libraryPath)),
    button("Open in Finder","quiet library-nav","openFolder"),button("Change folder…","quiet library-nav","chooseLibrary",{},busy));
  sidebar.append(bottom);workspace.append(sidebar);
  const main=node("main","main-content library-main");main.id="main-content";main.tabIndex=-1;
  const heading=node("div","library-heading");heading.append(node("h1","","Your playlists"),button("＋ Add playlist","secondary","addPlaylist",{},busy && !state.capabilities?.automaticSync));main.append(heading);
  const tracks=state.playlists.flatMap(p=>(librarySnapshot(p).tracks||[]).filter(t=>t.present));
  const downloaded = new Map(tracks.filter(t => t.downloadState === "downloaded" && t.localPath).map(t => [t.localPath, t]));
  const seconds = [...downloaded.values()].reduce((sum,t) => sum + (Number(t.localDuration || t.duration) || 0), 0);
  const metrics = node("div", "library-metrics");
  for (const [label, value] of [["Playlists",state.playlists.length], ["Listed songs",tracks.length], ["Saved files",downloaded.size], ["Minutes saved¹",Math.round(seconds/60)]]) {
    const tile = node("div", "library-metric");
    tile.append(node("strong", "", value.toLocaleString()), node("span", "", label)); metrics.append(tile);
  }
  metrics.title = "¹ Total duration of identified saved files with known durations. A file is counted once.";
  main.append(metrics);
  if (!state.libraryPath) {
    main.append(node("p","empty-copy","Choose a music folder to start your library."),button("Choose folder","primary","chooseLibrary"));
  } else {
    if(!state.dependencies.ready) main.append(node("p","dependency-banner",`Missing downloader tools: ${state.dependencies.missing.join(", ")}`));
    const check=state.libraryCheck || {};
    if (check.message || check.error) {
      const banner=node("div",`library-check${check.error?' has-error':''}`,check.error || check.message);banner.setAttribute("role","status");main.append(banner);
    }
    runRegion=node("div","run-region library-run-region");
    if(state.run.active || state.run.status!=="ready")runRegion.append(renderLibraryRun());
    main.append(runRegion);
    const controls=node("div","collection-controls library-controls");
    const search=node("input","playlist-search");search.type="search";search.id="library-search";search.placeholder="Search playlists, songs or artists";search.value=playlistQuery;search.setAttribute("aria-label","Search playlists, songs or artists");controls.append(search);
    const filters=node("div","library-filters");filters.setAttribute("aria-label","Filter songs");
    for(const [value,label] of [["all","All"],["missing","Missing"],["issues","Issues"]]) {const control=button(label,"quiet","libraryFilter");control.removeAttribute("id");control.dataset.filter=value;control.setAttribute("aria-pressed",String(libraryFilter===value));filters.append(control);}
    controls.append(filters);
    const sort=node("select","sort-select");sort.id="playlist-sort";sort.setAttribute("aria-label","Sort playlists");
    for(const [value,label] of [["name","Name"],["service","Service"],["added","Recently added"]]){const option=node("option","",label);option.value=value;sort.append(option);}sort.value=state.playlistSort||"name";controls.append(sort);main.append(controls);
    const selection=node("div","library-selection");selection.hidden=!librarySelected.size;
    selection.append(node("span","",`${librarySelected.size} ${librarySelected.size === 1 ? "song" : "songs"} selected, including hidden selections`),button("Clear selection","quiet","clearLibrarySelection"),button("Prioritize selected songs","primary","downloadSelected",{},busy && !state.capabilities?.automaticSync));main.append(selection);
    const group = node("div", "library-selection");
    group.hidden = selectedPlaylists.size === 0;
    group.append(node("span", "", `${selectedPlaylists.size} playlists selected`), button("Clear playlists","quiet","clearPlaylistSelection"), button("Queue selected playlists","primary","queuePlaylistSelection",{},!state.dependencies.ready));
    main.append(group);
    const list=node("div","playlist-list library-playlist-list");
    const sorted=[...state.playlists].sort((a,b)=>state.playlistSort==='service'?nameCollator.compare(a.service,b.service)||nameCollator.compare(a.name,b.name):state.playlistSort==='added'?(b.addedAt||'').localeCompare(a.addedAt||'')||state.playlists.indexOf(b)-state.playlists.indexOf(a):nameCollator.compare(a.name,b.name));
    for(const playlist of sorted){const card=renderLibraryPlaylist(playlist);if(card)list.append(card);}
    if(!state.playlists.length)list.append(node("div","empty-copy","Add a Spotify, SoundCloud, YouTube, or YouTube Music playlist to see its songs here."));
    else if(!list.children.length)list.append(node("div","search-empty","No songs or playlists match this filter."));
    main.append(list);
    const orphan=state.replacements.filter(item=>!state.playlists.some(p=>p.name===item.playlist));
    if(orphan.length){const history=node("details","library-other-reviews");history.dataset.persist="orphan-reviews";history.append(node("summary","",`Saved review items from removed playlists (${orphan.length})`));for(const item of orphan)history.append(renderReviewCard(item));main.append(history);}
    main.append(node("p","library-footnote","Check for updates refreshes song lists without downloading audio. Songs removed from a source playlist stay in your music folder."));
  }
  workspace.append(main);shell.append(workspace);
  if(app.firstElementChild?.classList.contains('library-shell'))patchDOM(app.firstElementChild,shell);else app.replaceChildren(shell);
  for(const details of app.querySelectorAll('details[data-persist]'))if(detailsOpen.has(details.dataset.persist))details.open=true;
  if(focusedID){const focus=document.getElementById(focusedID);focus?.focus({preventScroll:true});if(caret&&focus?.setSelectionRange)focus.setSelectionRange(...caret);}
  updateLibraryActivity();
}
function renderLibraryRun() {
  const card=node("section","library-run");card.setAttribute('aria-label','Download progress');
  card.append(node("span","",state.run.message||runHeading(state.run.status)));
  if (state.run.active && state.run.activeTracks?.length) {
    const active = state.run.activeTracks.find(track => track.waveform?.length) || state.run.activeTracks[0];
    const progress = Math.round(active.progress || 0);
    const visual = node("div", "download-visual");
    visual.append(node("strong", "download-visual-title", active.title), node("span", "download-visual-caption",
      active.phase ? (active.waveform?.length ? "Audio envelope · processing" : active.phase) : progress > 0 ? `Downloading · ${progress}%` : "Starting download"));
    if (active.waveform?.length) visual.append(waveformBars(active.waveform));
    else {
      const bar = node("progress", "download-meter"); bar.max = 100;
      if (!active.phase && progress > 0) bar.value = progress;
      bar.setAttribute("aria-label", "Track download progress"); visual.append(bar);
    }
    card.append(visual);
  }
  const detail=node("details","library-run-details");detail.dataset.persist="download-details";
  const report=renderRunCard();for(const control of report.querySelectorAll('[id]'))control.id=`run-detail-${control.id}`;
  detail.append(node("summary","","Run details"),report);card.append(detail);return card;
}
function renderLibraryPlaylist(playlist) {
  const snapshot=librarySnapshot(playlist),rows=snapshot.tracks||[],current=rows.filter(t=>t.present),removed=rows.filter(t=>!t.present);
  const q=playlistQuery.trim().toLocaleLowerCase(),playlistMatch=`${playlist.name} ${playlist.title||''} ${playlist.service}`.toLocaleLowerCase().includes(q);
  const songSort = songSorts.get(playlist.id) || "source";
  const shown=current.filter(t=>libraryTrackMatches(playlist,t));
  if (songSort !== "source") shown.sort((a,b) => songSort === "duration"
    ? (Number(b.duration) || 0) - (Number(a.duration) || 0)
    : songSort === "status" ? nameCollator.compare(a.downloadState,b.downloadState)
    : nameCollator.compare(a[songSort] || "", b[songSort] || ""));
  if((q&&!playlistMatch&&!shown.length)||(libraryFilter!=='all'&&!shown.length&&!snapshot.checkError))return null;
  const expanded=libraryExpanded.has(playlist.id)||Boolean(q)||libraryFilter!=='all';
  const card=node("article",`playlist-row library-playlist${expanded?' expanded':''}`);card.dataset.key=playlist.id;
  const head=node("header","library-playlist-head"),toggle=libraryAction('','toggleLibraryPlaylist',playlist);
  if (state.capabilities?.automaticSync) {
    const select = node("input", "library-playlist-select"); select.type = "checkbox";
    select.checked = selectedPlaylists.has(playlist.id); select.id = `select-playlist-${playlist.id}`;
    select.dataset.selectPlaylist = playlist.id;
    select.setAttribute("aria-label", `Select playlist ${playlist.name}`); head.append(select);
  }
  toggle.className='library-playlist-toggle';toggle.id=`library-playlist-${playlist.id}`;toggle.setAttribute('aria-expanded',String(expanded));toggle.setAttribute('aria-controls',`library-songs-${playlist.id}`);
  toggle.append(node('span','library-chevron','›'),node('span',`service-icon ${serviceClass(playlist.service)}`,playlist.service==='SoundCloud'?'☁':'▶'));
  const info=node('span','library-playlist-info');info.append(node('span','playlist-title',playlist.name),node('span','playlist-service',`${(playlist.sources?.length || 1) > 1 ? `${playlist.sources.length} sources` : playlist.service} · ${libraryDate(snapshot.checkedAt)}`));toggle.append(info);head.append(toggle);
  const actions=node('div','library-playlist-actions');
  actions.append(button('Edit','secondary','editPlaylist',{id:playlist.id},libraryBusy()&&!state.capabilities?.automaticSync),
    button('Check','secondary','checkUpdates',{id:playlist.id},libraryBusy()||!state.dependencies.ready));
  if (!state.capabilities?.automaticSync) actions.append(button('Sync','secondary','runPlaylist',{id:playlist.id},libraryBusy()||!state.dependencies.ready));
  const menu=node('details','row-menu');
  const summary=node('summary','','•••'); summary.setAttribute('aria-label', `More actions for ${playlist.name}`); menu.append(summary);
  const choices=node('div','row-menu-items');
  choices.append(button('Open in Finder','quiet','openPlaylistFolder',{id:playlist.id}),
    button('Audio QC reports','quiet','audioQCCatalog',{id:playlist.id},libraryBusy()),
    button('Older audio backups…','quiet','showAudioBackups',{id:playlist.id}),
    button('Remove playlist','quiet danger','removePlaylist',{id:playlist.id},libraryBusy()));
  menu.append(choices);actions.append(menu);head.append(actions);
  const counts=node('div','library-summary');
  const totals=[[`${current.length} songs`,''],[`${current.filter(t=>t.downloadState==='downloaded').length} downloaded`,'downloaded'],[`${current.filter(t=>t.downloadState==='missing').length} missing`,'missing'],[`${current.filter(t=>t.downloadState==='unverified').length} unverified`,'unverified'],[`${current.filter(t=>libraryHasIssue(playlist,t)).length} ${current.filter(t=>libraryHasIssue(playlist,t)).length===1?'issue':'issues'}`,'issues'],[`${current.filter(t=>t.isNew&&t.downloadState!=='downloaded').length} new`,'new']];
  for(const [label,type] of totals)if(type==='downloaded'||!label.startsWith('0 ')||!type)counts.append(node('span',type,label));head.append(counts);card.append(head);
  if(snapshot.checkError)card.append(node('p','library-check-error',`List not refreshed: ${safeErrorText(snapshot.checkError)}`));
  if(expanded){const songs=node('div','library-songs');songs.id=`library-songs-${playlist.id}`;
    if(!snapshot.checkedAt)songs.append(node('p','library-empty','Not checked yet. Check this playlist to load its complete song list.'));
    else if(!shown.length)songs.append(node('p','library-empty',current.length?'No matching songs.':'This source playlist is empty.'));
    if (shown.length) {
      const label = node("label", "song-sort", "Sort songs");
      const sort = node("select", "sort-select"); sort.dataset.songSort = playlist.id; sort.id = `song-sort-${playlist.id}`;
      for (const [value,text] of [["source","Playlist order"],["title","Title"],["artist","Artist"],["duration","Longest first"],["status","Download status"]]) {
        const option = node("option", "", text); option.value = value; sort.append(option);
      }
      sort.value = songSort; label.append(sort); songs.append(label);
    }
    for(const track of shown)songs.append(renderLibraryTrack(playlist,track));
    if(removed.length){const history=node('details','library-removed');history.dataset.persist=`removed-${playlist.id}`;history.append(node('summary','',`No longer in source playlist (${removed.length})`));for(const track of removed.filter(t=>libraryTrackMatches(playlist,t)))history.append(renderLibraryTrack(playlist,track));songs.append(history);}
    const linked=new Set(rows.flatMap(t=>libraryTrackReviews(playlist,t).map(item=>item.id)));
    const other=state.replacements.filter(item=>item.playlist===playlist.name&&!linked.has(item.id));
    if(other.length){const details=node('details','library-other-reviews');details.dataset.persist=`other-${playlist.id}`;details.append(node('summary','',`Other saved review items (${other.length})`));for(const item of other)details.append(renderReviewCard(item));songs.append(details);}
    card.append(songs);
  }
  return card;
}
function renderLibraryTrack(playlist,track) {
  const token=libraryTrackToken(playlist.id,track.id),row=node('div',`library-track${librarySelected.has(token)?' selected':''}`);row.dataset.key=token;
  const input=node('input','library-track-select');input.type='checkbox';input.id=`library-select-${playlist.id}-${track.id}`;input.checked=librarySelected.has(token);input.disabled=(libraryBusy()&&!state.capabilities?.automaticSync)||track.downloadState==='downloaded';input.dataset.playlistId=playlist.id;input.dataset.trackId=track.id;input.setAttribute('aria-label',`Select ${track.title}`);row.append(input);
  const artwork=node('div','library-artwork','♫');
  if(typeof track.artwork==='string'&&/^playlist-artwork:\/\/cover\/[a-f0-9]{64}$/.test(track.artwork)){const image=node('img');image.loading='lazy';image.src=track.artwork;image.alt='';if(/^playlist-artwork:\/\/cover\/[a-f0-9]{64}$/.test(track.artworkFallback||""))image.dataset.fallback=track.artworkFallback;image.width=38;image.height=38;artwork.replaceChildren(image);}row.append(artwork);
  const info=node('div','library-song-info'),title=node('div','library-song-title',track.title||`Unavailable track · ${track.sourceID||'Unknown ID'}`);if(track.isNew&&track.downloadState!=='downloaded')title.append(node('span','library-new','New'));info.append(title,node('div','library-artist',track.artist||'Artist unavailable'));row.append(info);
  const status=node('div',`library-song-status ${track.downloadState||'unverified'}`);status.append(node('span','library-status-label',track.downloadState==='downloaded'?'✓ Downloaded':track.downloadState==='missing'?'○ Not downloaded':'? Unverified'));
  if(track.replacement)status.append(node('span','library-status-note','Approved replacement'));
  else if(libraryHasIssue(playlist,track))status.append(node('span','library-status-issue','Needs attention'));
  else if(track.reusable&&track.downloadState!=='downloaded')status.append(node('span','library-status-note','Available in another playlist'));
  const activity=node('span','library-track-activity');activity.dataset.playlist=playlist.name;activity.dataset.sourceId=track.sourceID;status.append(activity);row.append(status);
  const open=libraryRepairs.has(token),action=libraryAction(open?'Close':libraryHasIssue(playlist,track)?'Fix':track.downloadState==='missing'?'Download':'Details',track.downloadState==='missing'&&!libraryHasIssue(playlist,track)?'downloadLibraryTrack':'toggleLibraryRepair',playlist,track,libraryBusy());action.classList.add('library-track-action');row.append(action);
  if(open){const detail=node('div','library-track-details');
    if(track.matchMethod){
      const method=({isrc:'ISRC match',musicbrainz_isrc:'MusicBrainz ISRC cross-reference',metadata:'Metadata match'})[track.matchMethod]||'Metadata match';
      detail.append(node('p','section-note',`Recording match: ${method}${track.matchISRCs?.length ? ' · '+track.matchISRCs.join(', ') : ''}`));
      if(track.matchMethod==='musicbrainz_isrc'&&/^https:\/\/musicbrainz\.org\/recording\/[a-f0-9-]{36}$/.test(track.matchEvidenceURL||'')){
        const evidence=node('a','library-source-link','View recording reference');evidence.href=track.matchEvidenceURL;evidence.target='_blank';evidence.rel='noopener';detail.append(evidence);
      }
    }
    if(track.issue)detail.append(node('p','library-issue-text',safeErrorText(track.issue)));
    if(track.localPath) {
      detail.append(node('p','library-local-path',`Saved file: ${track.localPath}`));
      const qc=node('button','button secondary','Audio QC');qc.disabled=libraryBusy();qc.onclick=()=>openAudioQC({playlistID:playlist.id,trackID:track.id});detail.append(qc);
      if(track.qcStatus==='legacy')detail.append(node('p','section-note','Previously downloaded; current QC and source quality unverified.'));
    }
    if(track.url){const link=node('a','library-source-link','Open original track');link.href=safeExternalURL(track.url)||'#';link.target='_blank';link.rel='noopener';detail.append(link);}
    if(track.downloadState!=='downloaded'){
      const repairs=node('div','library-repair-actions');repairs.append(libraryAction(track.downloadState==='unverified'?'Download again':'Retry original','retryLibraryOriginal',playlist,track,libraryBusy()),libraryAction('Account login','showAccounts',null,null,libraryBusy()),libraryAction('Find replacement','searchLibraryReplacement',playlist,track,libraryBusy()),libraryAction('Add replacement link…','addLibraryReplacement',playlist,track,libraryBusy()));detail.append(repairs);
    }
    for(const item of libraryTrackReviews(playlist,track)){
      const review = renderReviewCard(item);
      for (const control of review.querySelectorAll('[id]')) control.id += `-${encodeURIComponent(token)}`;
      detail.append(review);
      if(item.selectedForSync&&canApproveReplacement(item))detail.append(libraryAction('Download approved replacement','downloadLibraryTrack',playlist,track,libraryBusy(),true));
    }
    if(!track.issue&&track.downloadState==='downloaded')detail.append(node('p','section-note','This song is present in this playlist folder.'));
    row.append(detail);
  }
  return row;
}
function updateLibraryActivity() {
  if(!state?.capabilities?.playlistLibrary)return;
  for(const node of app.querySelectorAll('.library-track-activity')){
    const active=(state.run.activeTracks||[]).find(item=>item.playlist===node.dataset.playlist&&node.dataset.sourceId&&item.id.endsWith(':'+node.dataset.sourceId));
    setText(node,active?`${active.phase||'Downloading'} · ${Math.round(active.progress||0)}%`:'');
  }
  const region=app.querySelector('.library-run-region');
  if(region&&(state.run.active||state.run.status!=='ready')){const next=renderLibraryRun();if(region.firstElementChild)patchDOM(region.firstElementChild,next);else region.append(next);}
}
app.addEventListener('input',event=>{if(event.target.id==='library-search'){playlistQuery=event.target.value;renderLibraryShell();}});
app.addEventListener("error", event => {
  const image = event.target;
  if (!image.matches(".library-artwork img")) return;
  if (image.dataset.fallback && image.src !== image.dataset.fallback) image.src = image.dataset.fallback;
  else image.parentNode.textContent = "♫";
}, true);
app.addEventListener('change',event=>{
  const target=event.target;
  if(state?.capabilities?.playlistLibrary&&target.id==='playlist-sort'){state.playlistSort=target.value;send('setPlaylistSort',{sort:target.value});renderLibraryShell();}
  if (target.dataset.selectPlaylist) {
    if (target.checked) selectedPlaylists.add(target.dataset.selectPlaylist);
    else selectedPlaylists.delete(target.dataset.selectPlaylist);
    renderLibraryShell();
  }
  if (target.dataset.songSort) { songSorts.set(target.dataset.songSort, target.value); renderLibraryShell(); }
  if(target.classList.contains('library-track-select')&&!target.disabled){const value={playlistID:target.dataset.playlistId,trackID:target.dataset.trackId},token=libraryTrackToken(value.playlistID,value.trackID);if(target.checked)librarySelected.set(token,value);else librarySelected.delete(token);renderLibraryShell();}
});
app.addEventListener('click',event=>{
  if(!state?.capabilities?.playlistLibrary)return;
  const target=event.target.closest('[data-action]');if(!target||target.disabled)return;
  const {action,playlistId,trackId}=target.dataset,selection={playlistID:playlistId,trackID:trackId};
  if(target.closest('.library-playlist-actions'))event.preventDefault();
  if(action==='libraryAll'){libraryFilter='all';playlistQuery='';renderLibraryShell();}
  if(action==='libraryFilter'){libraryFilter=target.dataset.filter;renderLibraryShell();}
  if(action==='toggleLibraryPlaylist'){libraryExpanded.has(playlistId)?libraryExpanded.delete(playlistId):libraryExpanded.add(playlistId);renderLibraryShell();}
  if(action==='toggleLibraryRepair'){const token=libraryTrackToken(playlistId,trackId);libraryRepairs.has(token)?libraryRepairs.delete(token):libraryRepairs.add(token);renderLibraryShell();}
  if(action==='clearPlaylistSelection'){selectedPlaylists.clear();renderLibraryShell();}
  if(action==='queuePlaylistSelection'){send('queuePlaylists',{ids:[...selectedPlaylists]});selectedPlaylists.clear();renderLibraryShell();}
  if(action==='clearLibrarySelection'){librarySelected.clear();renderLibraryShell();}
  if(action==='downloadSelected')send('downloadTracks',{tracks:[...librarySelected.values()]});
  if(action==='downloadLibraryTrack')send('downloadTracks',{tracks:[selection]});
  if(action==='retryLibraryOriginal')send('retryOriginal',{tracks:[selection]});
  if(action==='searchLibraryReplacement')send('searchReplacement',{tracks:[selection]});
  if(action==='addLibraryReplacement')send('prepareReplacement',selection);
});
window.openLibraryReplacement=id=>openReplacementModal(state.replacements.find(item=>item.id===id));
window.receiveLibraryProgress=run=>{
  if(!state?.capabilities?.playlistLibrary||state.run.active!==run.active)return;
  state.run=run;
  updateLibraryActivity();
};

// Audio QC is persisted with each new download; this dialog never scans old songs.
let audioQCSelection = null;
let audioQCView = null;
let audioQCCandidate = null;
let audioQCBusy = false;
let audioQCMessage = "";
let audioQCRequestID = null;
let audioQCRequestSequence = 0;
let audioQCCatalog = null;
function waveformBars(peaks, findings = [], duration = 0) {
  const graph = node("div", "audio-waveform"); graph.setAttribute("aria-hidden", "true");
  for (const peak of peaks.slice(0, 96)) {
    const bar = node("span"); bar.style.height = `${Math.max(3, Math.min(100, 100 * Number(peak) || 0))}%`; graph.append(bar);
  }
  if (duration > 0) {
    for (const finding of findings) {
      if (finding.end - finding.start >= duration * 0.95) continue;
      const marker = node("i", "qc-wave-marker");
      marker.style.left = `${Math.max(0, Math.min(100, 100 * finding.start / duration))}%`;
      marker.title = `${finding.kind.replaceAll("_"," ")} at ${finding.start.toFixed(2)} s`;
      graph.append(marker);
    }
  }
  return graph;
}
function audioQCRequest(operation, values={}) {
  if (!audioQCSelection || audioQCBusy) return;
  audioQCBusy=true; audioQCMessage=operation==='prepare'?'Preparing a repair candidate…':operation==='apply'?'Verifying and applying reviewed repair…':'Loading audio QC…';
  audioQCRequestID = String(++audioQCRequestSequence);
  renderAudioQC();
  send(operation === "scanFolder" ? "scanAudioFolder" : "audioQC", {...audioQCSelection,operation,requestID:audioQCRequestID,...values});
}
function openAudioQC(selection,operation="details") {
  if (operation !== "details" || !selection.reportID) audioQCCatalog = null;
  audioQCSelection=selection;audioQCView=null;audioQCCandidate=null;audioQCMessage='';audioQCBusy=false;
  audioQCRequest(operation);
}
window.receiveAudioQC = function(result) {
  if (!audioQCSelection || (state?.capabilities?.automaticSync && result.requestID !== audioQCRequestID)) return;
  if (result.operation === "cancel") { closeModal(); return; }
  audioQCBusy=false;
  audioQCMessage=result.message || '';
  if (result.report) audioQCView=result.report;
  if (['prepare','preview'].includes(result.operation)) audioQCCandidate=result;
  if (['apply','discard'].includes(result.operation)) audioQCCandidate=null;
  renderAudioQC();
};
function audioOutcomeLabel(status) {
  return status === "headroom_limited" ? "Peak limited" : status.replaceAll("_", " ");
}

function renderLoudnessTimeline(input, output) {
  const tracks = [input, output];
  if (!tracks.some(track => track?.short_term_timeline_lufs?.length)) return null;
  const figure = node("figure", "qc-loudness");
  const caption = node("figcaption", "section-note", "Short-term loudness · input (gray) and output (blue)");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 420 100");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Three-second loudness over the track. Loudest window times are listed below.");
  const values = tracks.flatMap(track => track?.short_term_timeline_lufs || []).filter(Number.isFinite);
  if (!values.length) return null;
  const floor = Math.floor(Math.min(...values) / 10) * 10;
  const top = Math.ceil(Math.max(...values) / 10) * 10 + (floor === Math.max(...values) ? 10 : 0);
  for (const [index, track] of tracks.entries()) {
    const points = track?.short_term_timeline_lufs || [];
    const path = document.createElementNS(svg.namespaceURI, "path");
    let drawing = false;
    const segments = [];
    points.forEach((level, i) => {
      if (!Number.isFinite(level)) { drawing = false; return; }
      const x = 5 + 410 * (i + 0.5) / points.length;
      const y = 90 - 80 * (level - floor) / (top - floor);
      segments.push(`${drawing ? "L" : "M"}${x},${y}`);
      if (!drawing) segments.push(`l0.1,0`);
      drawing = true;
    });
    path.setAttribute("d", segments.join(" "));
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", index ? "#7dc5ff" : "#a0a9b9");
    path.setAttribute("stroke-width", "2");
    svg.append(path);
    if (Number.isFinite(track?.short_term_start_seconds) && Number.isFinite(track.short_term_peak_lufs) && track.duration > 0) {
      const marker = document.createElementNS(svg.namespaceURI, "circle");
      marker.setAttribute("cx", String(5 + 410 * track.short_term_start_seconds / track.duration));
      marker.setAttribute("cy", String(90 - 80 * (track.short_term_peak_lufs - floor) / (top - floor)));
      marker.setAttribute("r", "3");
      marker.setAttribute("fill", index ? "#7dc5ff" : "#a0a9b9");
      svg.append(marker);
    }
  }
  figure.append(caption, svg, node("p", "section-note", `0 s to ${Math.round(output?.duration || input?.duration || 0)} s · ${floor} to ${top} LUFS`));
  return figure;
}

function renderAudioQC() {
  if (!audioQCSelection) return;
  modalRoot.replaceChildren();
  const scrim=node('div','modal-scrim'),modal=node('section','modal audio-qc-modal');
  modal.append(node('h2','','Audio QC'),node('p','',audioQCView?.title || (audioQCSelection.folder ? "Folder scan" : "Stored download reports")));
  if(audioQCMessage){const status=node('p','qc-status',audioQCMessage);status.setAttribute('role','status');modal.append(status);}
  const view=audioQCView;
  const metric=(label,value)=>{const row=node('div','qc-metric');row.append(node('strong','',label),node('span','',value));modal.append(row);};
  const close=button('Close','secondary','closeModal'); close.onclick=closeModal;
  const toolbar=node('div','qc-toolbar'); toolbar.append(close);
  if (audioQCCatalog && view?.status !== "catalog") {
    const back=button("Back to reports","quiet","qcBack"); back.onclick=()=>{audioQCView=audioQCCatalog;audioQCMessage="";renderAudioQC();}; toolbar.prepend(back);
  }
  modal.append(toolbar);
  scrim.onclick=event=>{if(event.target===scrim)closeModal();};
  const number=(value,unit)=>Number.isFinite(value)?`${value.toFixed(2)} ${unit}`:'Unmeasurable';
  if(view?.status==='catalog') {
    audioQCCatalog = view;
    const entries = view.entries || [];
    const flagged = entries.filter(entry => entry.needsReview).length;
    const unreadable = entries.filter(entry => entry.outputStatus === "unreadable").length;
    modal.append(node('p','section-note',view.message));
    const summary = node("div","qc-overview");
    for (const [label,count] of [["Files checked",entries.length - unreadable],["Flagged for review",flagged - unreadable],["No flags",entries.length-flagged],...(unreadable ? [["Unreadable",unreadable]] : [])]) {
      const tile=node("div","library-metric");tile.append(node("strong","",String(count)),node("span","",label));summary.append(tile);
    }
    modal.append(summary);
    const list = node("div","qc-catalog");
    for(const entry of entries) {
      const control=node('button','button qc-report-row');
      control.append(node("span","",entry.title),node("span",entry.needsReview?"qc-flag":"qc-clear",entry.outputStatus === "unreadable" ? "Unreadable" : entry.needsReview?"Review":audioOutcomeLabel(entry.outputStatus || "checked")));
      control.onclick=()=>{
        if (entry.measurements) {
          audioQCView = {status:"checked",title:entry.title,...entry.measurements}; renderAudioQC();
        } else openAudioQC({...audioQCSelection,reportID:entry.reportID});
      };
      list.append(control);
    }
    if(!entries.length)list.append(node('p','','No current QC reports here yet.'));
    modal.append(list);
  }
  if(view?.status==='legacy')modal.append(node('p','',view.message));
  if(view?.status==='checked') {
    const source=view.source_quality || {};
    const overview=node("div","qc-overview");
    for (const [label,value] of [["Input loudness",number(view.input?.integrated_lufs,"LUFS")],["Output loudness",number(view.output?.integrated_lufs,"LUFS")],["True peak",number(view.output?.true_peak_dbtp,"dBTP")]]) {
      const tile=node("div","library-metric");tile.append(node("strong","",value),node("span","",label));overview.append(tile);
    }
    modal.append(overview);
    if (view.source_diagnostics?.waveform?.length) {
      const findings = view.source_diagnostics.findings || [];
      modal.append(node("p","section-note","Source amplitude · orange marks show passages flagged for review"),
        waveformBars(view.source_diagnostics.waveform, findings, view.input?.duration));
    }
    if(view.checked_at)metric('Recorded check',new Date(view.checked_at).toLocaleString());
    const qualityLabel = source.tier === 'hq_stream' ? 'High-quality stream' : (source.tier || 'quality_unverified').replaceAll('_', ' ');
    metric('Source',`${qualityLabel} · ${source.codec||'unknown'}${source.selected?.abr?' · '+source.selected.abr+' kbps':''}`);
    modal.append(node('p','section-note',source.verification_scope||''));
    metric('Format selection',`${(source.selection||'unverified').replaceAll('_',' ')}. ${source.reason||''}`);
    const formats=node('details','qc-formats');formats.append(node('summary','',`${source.alternatives?.length||0} listed audio formats`));
    for(const f of source.alternatives||[])formats.append(node('p','section-note',`${f.format_id||'?'} · ${f.acodec||f.ext||'unknown'} · ${f.abr||'?'} kbps · ${f.format_note||''}`));modal.append(formats);
    metric('Input',`${number(view.input?.integrated_lufs,'LUFS')} · ${number(view.input?.true_peak_dbtp,'dBTP')}`);
    metric('Output',`${number(view.output?.integrated_lufs,'LUFS')} · ${number(view.output?.true_peak_dbtp,'dBTP')} · ${view.output?.codec?.toUpperCase()||'unknown'} · ${view.output?.sample_rate||'?'} Hz · ${view.output?.channels||'?'} channels`);
    if(view.encoding_target_bitrate)metric('Encoding',view.audio_stream_copied?'Native AAC-LC stream copied':`AAC-LC · ${view.encoding_target_bitrate/1000} kbps target`);
    const result = view.output_status || "check_only";
    const ceiling = view.processing_peak_ceiling_dbtp ?? -2;
    if (result === "headroom_limited") {
      metric("Loudness result", `Peak limited · Finished at ${number(view.output?.integrated_lufs,"LUFS")}. The ${number(ceiling,"dBTP")} ceiling limited gain.`);
    } else metric("Loudness result", result.replaceAll("_", " "));
    if (result !== "check_only" && Number.isFinite(view.target_lufs)) {
      metric("Requested levels", `${number(view.target_lufs,"LUFS")} target · ${number(ceiling,"dBTP")} ceiling`);
    }
    const peakGap = (track, integrated) => Number.isFinite(track?.true_peak_dbtp)
      && (!integrated || Number.isFinite(track.integrated_lufs))
      ? (integrated ? track.true_peak_dbtp - track.integrated_lufs : -track.true_peak_dbtp) : null;
    const pair = (label, format) => metric(label, `In ${format(view.input)} · Out ${format(view.output)}`);
    const shortTerm = track => Number.isFinite(track?.short_term_peak_lufs)
      ? `${number(track.short_term_peak_lufs,"LUFS")} at ${number(track.short_term_start_seconds,"s")}` : "Unmeasured";
    pair("Loudest 3-second window", shortTerm);
    pair("File headroom", track => number(track?.peak_headroom_db ?? peakGap(track,false),"dB"));
    pair("Peak-to-loudness ratio", track => number(track?.plr_db ?? peakGap(track,true),"dB"));
    pair("Loudness range", track => number(track?.loudness_range_lu,"LU"));
    pair("Bass energy (30–120 Hz)", track => number(track?.bass_energy_percent,"%"));
    pair("Bass level change in mono", track => track?.bass_mono_cancelled ? "Cancels in mono" : number(track?.bass_mono_change_db,"dB"));
    const timeline = renderLoudnessTimeline(view.input,view.output);
    if (timeline) modal.append(timeline);
    metric('Applied gain',`${number(view.processing_gain_db,'dB')} · constant gain · no limiter`);
    metric('Tone',view.profile==='balanced'?'Optional balanced EQ selected':'Original tonal balance');
    for(const channel of view.source_diagnostics?.channels||[])metric(`Channel ${channel.channel}`,`Sample peak ${number(channel.sample_peak_dbfs,'dBFS')} · DC offset ${channel.dc_offset.toFixed(5)} · ${channel.overload_samples} full-scale samples`);
    for(const warning of view.warnings||[])modal.append(node('p','audio-warning',warning));
    const findings=view.source_diagnostics?.findings||[];
    modal.append(node('h3','','Source passages for review'),node('p','section-note',view.source_diagnostics?.limitation||'Experimental diagnostic rules; no universal clean-audio certification.'));
    if(!findings.length)modal.append(node('p','','No clipping or other passage warnings were detected by these checks.'));
    function findingRow(finding, canRepair) {
      const row=node('div','qc-finding');
      row.append(node('strong','',`${finding.kind.replaceAll('_',' ')} · ${finding.start.toFixed(3)}–${finding.end.toFixed(3)} s${finding.channel?' · channel '+finding.channel:''}`),node('p','section-note',finding.evidence));
      if(canRepair && finding.repairable){const control=node('button','button secondary','Create repair preview');control.disabled=audioQCBusy||Boolean(audioQCCandidate)||(view.repair_history||[]).some(f=>f.id===finding.id);control.onclick=()=>audioQCRequest('prepare',{findingID:finding.id});row.append(control);}
      return row;
    }
    for(const finding of findings)modal.append(findingRow(finding,!view.repair_from_output));
    if(view.source_diagnostics?.omitted_findings)modal.append(node('p','audio-warning',`${view.source_diagnostics.omitted_findings} additional findings omitted from this display.`));
    metric('Accepted repairs',String(view.repair_history?.length||0));
    const outputFlags=node('details','qc-output-flags');outputFlags.append(node('summary','',`Output diagnostic flags · ${view.output_diagnostics?.findings?.length||0}`));
    if(view.repair_from_output)outputFlags.append(node('p','section-note','Repair previews use the saved song and its current diagnostic flags.'));
    for(const finding of view.output_diagnostics?.findings||[])outputFlags.append(findingRow(finding,view.repair_from_output));
    modal.append(outputFlags);
    modal.append(node('p','section-note','Safe output peaks do not prove that earlier clipping was repaired. Finding fewer flags does not establish better sound.'));
  }
  if(audioQCCandidate) {
    const candidate=audioQCCandidate;
    modal.append(node('h3','','Compare before applying'),node('p','section-note',candidate.message));
    let current,cooked;
    for(const [label,src] of [['Current library file',candidate.current],['Repair candidate',candidate.candidate]]) {
      if(typeof src!=='string'||src.length>2200000||!src.startsWith('data:audio/wav;base64,'))continue;
      const box=node('div','qc-preview');const player=document.createElement('audio');player.controls=true;player.preload='metadata';player.src=src;
      player.setAttribute('aria-label',label);box.append(node('strong','',label),player);modal.append(box);
      if(!current)current=player;else cooked=player;
    }
    if(current&&cooked){for(const [a,b] of [[current,cooked],[cooked,current]]){a.onplay=()=>{b.pause();};a.ontimeupdate=()=>{if(b.paused&&Number.isFinite(a.currentTime)&&Math.abs(b.currentTime-a.currentTime)>.15)b.currentTime=a.currentTime;};}}
    const field=node('label','qc-seek','Preview start (seconds)');const start=node('input');start.type='number';start.min='0';start.max=String(Math.max(0,candidate.duration-.1));start.step='.1';start.value=String(candidate.start);field.append(start);modal.append(field);
    const load=node('button','button secondary','Load this passage');load.disabled=audioQCBusy;load.onclick=()=>audioQCRequest('preview',{token:candidate.token,start:Number(start.value)});modal.append(load);
    const actions=node('div','modal-actions');
    const apply=node('button','button primary','Apply reviewed repair');apply.disabled=audioQCBusy;apply.onclick=()=>audioQCRequest('apply',{token:candidate.token});
    const discard=node('button','button secondary','Discard candidate');discard.disabled=audioQCBusy;discard.onclick=()=>audioQCRequest('discard',{token:candidate.token});actions.append(apply,discard);modal.append(actions);
  }
  scrim.append(modal);mountModal(scrim,close);
}

document.addEventListener("click", event => {
  for (const menu of app.querySelectorAll(".row-menu[open]")) {
    if (!menu.contains(event.target)) menu.removeAttribute("open");
  }
});
