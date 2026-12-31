"use strict";

async function runRenderTests() {
  const checks = [];
  const calls = [];
  const expect = (condition, text) => { if (!condition) throw new Error(text); checks.push(text); };
  window.pywebview = { api: { dispatch: (message) => { calls.push(message); return Promise.resolve(); } } };
  const fixture = {
    libraryPath: "/Music", preferences: { parallelDownloads: 3, audioProfile: "balanced", targetLoudness: -16 },
    dependencies: { ready: true, missing: [] }, replacements: [],
    playlists: [
      { id: "jazz", name: "Jazz after dark", title: "Jazz after dark", service: "SoundCloud", url: "https://soundcloud.com/fixture/sets/jazz" },
      { id: "house", name: "Deep house", title: "Deep house", service: "YouTube Music", url: "https://music.youtube.com/playlist?list=fixture" },
      { id: "ambient", name: "Slow mornings", title: "Slow mornings", service: "YouTube", url: "https://www.youtube.com/playlist?list=fixture2" },
    ], run: { active: false, status: "ready", progressKnown: false, downloaded: 0, skipped: 0, failed: 0, playlistStatuses: {} },
  };
  window.receiveState(structuredClone(fixture));
  expect(document.querySelector(".settings-summary").textContent.includes("3 parallel"), "saved concurrency is visible");
  expect(document.querySelector('[aria-current="page"]').textContent.includes("Playlists"), "navigation exposes its current section");
  const search = document.getElementById("playlist-search"); search.focus(); search.value = "soundcloud"; search.dispatchEvent(new Event("input"));
  expect(document.querySelectorAll(".playlist-row").length === 1, "search filters by service");
  expect(document.activeElement === search, "search preserves focus while typing");
  search.value = "no results"; search.dispatchEvent(new Event("input"));
  expect(document.querySelector(".search-empty").textContent.includes("No matching playlists"), "empty search gives a clear recovery action");
  document.querySelector(".search-empty button").click();
  expect(document.querySelectorAll(".playlist-row").length === 3 && document.activeElement === search, "clearing search restores the collection and focus");
  const rowMenu = document.querySelector('[data-key="jazz"] .row-menu'); rowMenu.querySelector("summary").click();
  expect(rowMenu.open, "playlist actions open without cluttering the row");
  rowMenu.querySelector('[data-action="editPlaylist"]').click();
  expect(document.getElementById("playlist-name").value === "Jazz after dark", "edit opens with the existing folder name");
  document.getElementById("closeModal").click();
  await new Promise((resolve) => setTimeout(resolve, 250));
  expect(!document.querySelector('[role="dialog"]'), "Cancel animates out and closes the editor");
  const settingsButton = document.getElementById("showPreferences"); settingsButton.focus(); settingsButton.click();
  const modal = document.querySelector('[role="dialog"]');
  expect(modal?.getAttribute("aria-modal") === "true", "settings are a labelled modal dialog");
  expect(document.getElementById(modal.getAttribute("aria-labelledby")).textContent === "Download settings", "dialog has an accessible name");
  expect(document.activeElement.id === "parallel-downloads", "settings open with keyboard focus");
  const submit = modal.querySelector('[type="submit"]'); submit.focus();
  submit.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
  expect(document.activeElement.id === "parallel-downloads", "keyboard focus wraps inside the dialog");
  const profile = document.getElementById("audio-profile"); profile.value = "original"; profile.dispatchEvent(new Event("change"));
  expect(document.getElementById("target-loudness").disabled, "original audio disables the unused loudness target");
  profile.value = "balanced"; profile.dispatchEvent(new Event("change"));
  expect(document.getElementById("parallel-downloads").options.length === 25, "settings offer Auto and one to twenty-four simultaneous downloads");
  document.getElementById("parallel-downloads").value = "24";
  modal.querySelector("form").dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
  expect(calls.at(-1).action === "savePreferences" && calls.at(-1).parallelDownloads === 24 && calls.at(-1).audioProfile === "balanced", "settings submit twenty-four workers to the native bridge");
  await new Promise((resolve) => setTimeout(resolve, 250));
  expect(!document.querySelector('[role="dialog"]') && document.activeElement.id === "showPreferences", "settings close and restore focus to the opener");
  document.getElementById("showPreferences").click();
  document.getElementById("parallel-downloads").value = "auto";
  document.querySelector('.preferences-modal form').dispatchEvent(new Event("submit", {cancelable:true,bubbles:true}));
  expect(calls.at(-1).autoParallelDownloads === true && calls.at(-1).parallelDownloads === 24, "Auto submits a bounded ceiling and an explicit mode");
  await new Promise((resolve) => setTimeout(resolve, 250));
  const autoState = structuredClone(fixture);
  autoState.preferences = {...autoState.preferences, parallelDownloads:24, autoParallelDownloads:true};
  window.receiveState(autoState);
  expect(document.querySelector('.settings-summary').textContent.includes('Auto · up to 24'), "saved Auto mode is visible");
  document.getElementById('showPreferences').click();
  expect(document.getElementById('parallel-downloads').value === 'auto', "Auto selection survives reopening settings");
  closeModal();
  await new Promise((resolve) => setTimeout(resolve, 250));
  const review = structuredClone(fixture);
  review.activeTab = "review";
  review.replacements = ["one", "two", "three"].map((id) => ({ id, kind: "youtube", title: `Song ${id}`, playlist: "Jazz after dark",
    status: id === "three" ? "failed" : "pending", candidateURL: `https://www.youtube.com/watch?v=${id}`, selectedForSync: false }));
  window.receiveState(review);
  const unchangedCard = document.getElementById("approval-two").closest(".review-card");
  const unchangedLabelText = unchangedCard.querySelector(".status-label").firstChild;
  const approval = document.getElementById("approval-one"); approval.focus(); approval.click();
  expect(calls.at(-1).action === "setReplacementApproval" && calls.at(-1).approved === true, "approval is saved without starting a download");
  const selected = structuredClone(review); selected.replacements[0].selectedForSync = true;
  window.receiveState(selected);
  expect(document.getElementById("approval-one") === approval, "approval echoes keep the same checkbox and focus");
  expect(document.getElementById("approval-two").closest(".review-card") === unchangedCard, "approving one song preserves other review cards");
  expect(unchangedCard.querySelector(".status-label").firstChild === unchangedLabelText, "unchanged review labels do no DOM work");
  const rejectedApproval = document.getElementById("approval-two"); rejectedApproval.click();
  window.receiveNotice({ error: "Fixture: approval could not be saved." });
  expect(!rejectedApproval.checked, "a rejected approval is restored to the saved state");
  expect(document.getElementById("syncApprovedReplacements").textContent.includes("1"), "approval count updates without rebuilding the queue");
  const completed = structuredClone(selected);
  completed.replacements[0].status = "downloaded"; completed.replacements[1].status = "rejected";
  window.receiveState(completed);
  expect(document.querySelectorAll(".review-card").length === 1, "saved and declined items leave the active review queue");
  const leaving = document.querySelector(".exit-ghost");
  expect(!leaving || getComputedStyle(leaving).display === "grid", "departing cards retain their layout during the exit animation");
  document.querySelector(".review-history-toggle").click();
  expect(document.querySelectorAll(".review-card").length === 3, "review history remains available");
  document.querySelector(".review-history-toggle").click();
  expect(document.querySelectorAll(".review-card").length === 1, "review history can be hidden again");
  setTab("playlists");
  expect(!document.querySelector(".exit-ghost"), "navigation removes departing cards before showing another page");

  const running = structuredClone(fixture);
  running.run = { ...fixture.run, active: true, status: "running", message: "Downloading and checking your music…", progressKnown: true,
    adaptiveDownloads:true, downloadWorkers:4, maxDownloadWorkers:24, audioProcessingSlots:10,
    progress: 48, downloaded: 12, skipped: 8, failed: 0, currentPlaylist: "Jazz after dark", currentTrack: "A quiet place",
    playlistStatuses: { "Jazz after dark": "syncing", "Deep house": "waiting", "Slow mornings": "waiting" },
    activeTracks: [{ id: "one", title: "A quiet place", progress: 72, phase: "Downloading" },
      { id: "two", title: "Blue hour", progress: 100, phase: "Balancing audio" },
      { id: "three", title: "Night walk", progress: 34, phase: "Downloading" }],
    audioResults: [{ title: "Evening light", loudness: "−16.0 LUFS", truePeak: "−2.1 dBTP", sampleRate: "44.1 kHz",
      profile: "balanced", eq: "Bass −1.2 dB · Treble +0 dB", warnings: "" }] };
  window.receiveState(running);
  expect(document.querySelector('.adaptive-concurrency').textContent.includes('up to 4 downloads at once'), "run card shows the current adaptive limit");
  expect(document.querySelector(".run-card").textContent.includes("Audio processing slots · 10"), "run card shows the audio slot budget");
  expect(document.querySelectorAll(".active-download").length === 3, "all concurrent tracks are visible");
  expect(document.querySelector(".active-downloads").textContent.includes("Balancing audio"), "processing phase differs from downloading");
  expect(document.getElementById("showPreferences").disabled, "settings cannot change during a run");
  expect(document.querySelector('[role="progressbar"]').getAttribute("aria-valuenow") === "48", "progress exposes a numeric accessible value");
  const details = document.querySelector(".audio-results"); details.open = true;
  expect(details.textContent.includes("−16.0 LUFS") && details.textContent.includes("−2.1 dBTP"), "audio results display measured loudness and true peak");
  const stop = document.getElementById("stopRun"); stop.focus();
  const progressFill = document.querySelector(".progress-fill");
  const activeRow = document.querySelector(".active-download");
  const updated = structuredClone(running); updated.run.progress = 49;
  updated.run.downloadWorkers = 2;
  window.receiveState(updated);
  expect(document.querySelector('.adaptive-concurrency').textContent.includes('up to 2 downloads at once'), "adaptive limit changes refresh during the run");
  expect(document.querySelector(".audio-results").open, "audio details stay open across progress updates");
  expect(document.activeElement.id === "stopRun", "Stop retains keyboard focus across progress updates");
  expect(document.querySelector(".progress-fill") === progressFill, "progress keeps the same meter so its animation can continue");
  expect(document.querySelector(".active-download") === activeRow, "active track rows remain attached across progress updates");
  expect(!document.getElementById("app").hasAttribute("aria-live"), "progress does not announce the entire library repeatedly");
  document.getElementById("stopRun").click();
  expect(calls.at(-1).action === "stopRun", "Stop sends one safe-stop action");
  expect(document.documentElement.scrollWidth <= window.innerWidth, "desktop layout has no horizontal overflow");
  const longNames = structuredClone(running);
  longNames.playlists[0].name = "Été 🎵 東京 — " + "Long title ".repeat(24);
  longNames.run.activeTracks[0].title = "長い曲名".repeat(60);
  window.receiveState(longNames);
  expect(document.documentElement.scrollWidth <= window.innerWidth, "long Unicode playlist and song names stay within the layout");
  const actualMatchMedia = window.matchMedia;
  window.matchMedia = () => ({ matches: true });
  const animationTarget = document.querySelector(".active-download");
  const animationCount = animationTarget.getAnimations().length;
  enterElement(animationTarget); leaveElement(animationTarget);
  expect(animationTarget.getAnimations().length === animationCount && !document.querySelector(".exit-ghost"), "reduced-motion mode skips entry and exit motion");
  window.matchMedia = actualMatchMedia;
  window.receiveState(running);
  await new Promise((resolve) => setTimeout(resolve, 200));
  // Leave the realistic in-progress library visible for snapshot inspection.
  document.activeElement.blur();
  return { passed: checks.length, checks };
}
