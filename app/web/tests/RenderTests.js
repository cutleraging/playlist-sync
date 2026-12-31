"use strict";

function runRenderTests() {
  const checks = [];
  function expect(value, message) {
    if (!value) throw new Error(message);
    checks.push(message);
  }
  const snapshot = {
    libraryPath: "/fixture/Music", dependencies: { ready: true, missing: [] },
    playlists: [{ id: "one", name: "Jazz", service: "SoundCloud", url: "https://soundcloud.com/fixture/sets/jazz" }],
    replacements: [{ id: "review", playlist: "Jazz", kind: "youtube", title: "Song", status: "pending",
      candidateURL: "https://www.youtube.com/watch?v=fixture", selectedForSync: false }],
    run: { active: true, status: "running", progressKnown: true, progress: 10,
      downloaded: 0, skipped: 0, failed: 0, playlistStatuses: { Jazz: "syncing" } },
  };
  window.receiveState(structuredClone(snapshot));
  const row = document.querySelector(".playlist-row");
  window.receiveState({ ...structuredClone(snapshot), run: { ...snapshot.run, progress: 25, currentTrack: "Song" } });
  expect(document.querySelector(".progress-fill").style.width === "25%", "progress reflects the latest snapshot");
  expect(document.querySelector(".run-track").textContent.includes("Song"), "current track updates");
  expect(document.querySelector(".playlist-row") === row, "progress preserves playlist DOM");
  const runCard = document.querySelector(".run-card");
  window.receiveState({ ...structuredClone(snapshot), run: { ...snapshot.run, progress: 25, currentTrack: "Song" } });
  expect(document.querySelector(".run-card") === runCard, "identical snapshots do no DOM work");
  const withIssues = structuredClone(snapshot);
  withIssues.run.issues = ["Jazz · Song: fixture issue"];
  withIssues.run.soundcloudAudio = ["Song · AAC · 256 kbps"];
  withIssues.run.audioResults = [{title:"Song",profile:"loudness",codec:"flac",loudness:"−16 LUFS",truePeak:"−2 dBTP",sampleRate:"48 kHz",eq:"Bass 0 dB · Treble 0 dB",source:"AAC · 256 kbps"}];
  withIssues.run.failed = 1;
  window.receiveState(withIssues);
  expect(document.querySelector(".run-card").textContent.includes("fixture issue"), "new run issues refresh");
  expect(document.querySelector(".soundcloud-quality").textContent.includes("256 kbps"), "audio quality refreshes");
  expect(document.querySelector(".audio-results").textContent.includes("FLAC · Lossless encoding"), "lossless output is shown separately from source quality");
  expect(document.querySelector(".stats").textContent.includes("1"), "run counters refresh");

  setTab("review");
  const approval = document.querySelector('.review-approval input[data-id="review"]');
  const focusedLink = document.querySelector(".review-card a");
  focusedLink.focus();
  window.receiveState({ ...structuredClone(snapshot), run: { ...snapshot.run, progress: 30 } });
  expect(document.querySelector('.review-approval input[data-id="review"]') === approval, "progress preserves review DOM");
  expect(document.activeElement === focusedLink, "progress preserves keyboard focus");
  const selected = structuredClone(snapshot);
  selected.replacements[0].selectedForSync = true;
  window.receiveState(selected);
  expect(document.querySelector('.review-approval input[data-id="review"]').checked, "approval changes refresh review controls");
  expect(document.querySelector('[data-action="syncApprovedReplacements"]').textContent.includes("1"), "approved count refreshes");

  const finished = structuredClone(selected);
  finished.run = { ...snapshot.run, active: false, status: "success", progress: 100 };
  window.receiveState(finished);
  expect(!document.querySelector('.review-approval input[data-id="review"]').disabled, "run completion enables approvals");
  setTab("playlists");
  expect(document.querySelector(".playlist-run-status").textContent === "complete", "inactive run resolves playlist status");
  expect(!document.querySelector('[data-action="runPlaylist"]').disabled, "run completion enables sync");
  const changed = structuredClone(finished);
  changed.playlists[0].name = "New Jazz";
  changed.dependencies.ready = false;
  changed.dependencies.missing = ["ffmpeg"];
  changed.accounts = { soundcloud: { source: "browser" } };
  window.receiveState(changed);
  expect(document.querySelector(".playlist-title").textContent.includes("New Jazz"), "playlist edits refresh");
  expect(document.querySelector('[data-action="runPlaylist"]').disabled, "dependency changes disable sync");
  expect(document.querySelector(".account-statuses").textContent.includes("Not tested"), "account changes refresh");
  window.receiveState({ ...changed, libraryPath: null });
  expect(!document.querySelector(".run-card"), "folder setup removes the run card");
  window.receiveState(snapshot);
  expect(Boolean(document.querySelector(".run-card")), "choosing a folder restores the run card");
  const statusChange = structuredClone(snapshot);
  statusChange.run.playlistStatuses.Jazz = "needs attention";
  window.receiveState(statusChange);
  expect(document.querySelector(".playlist-run-status").textContent === "needs attention", "playlist status updates during a run");
  const noCard = structuredClone(snapshot);
  noCard.run = { ...snapshot.run, active: false, status: "ready" };
  window.receiveState(noCard);
  expect(!document.querySelector(".run-card"), "ready state hides the run card");
  window.receiveState(snapshot);
  expect(Boolean(document.querySelector(".run-card")), "starting a run shows its card");
  return { passed: checks.length, checks };
}
