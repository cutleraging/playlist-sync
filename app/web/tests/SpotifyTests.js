"use strict";
async function runRenderTests() {
  const checks = [], calls = [];
  const expect = (value, label) => { if (!value) throw new Error(label); checks.push(label); };
  window.pywebview = { api: { dispatch: message => { calls.push(message); return Promise.resolve(); } } };
  window.receiveState({ libraryPath: "/Music", playlists: [], replacements: [], preferences: {},
    dependencies: { ready: true, missing: [] }, capabilities: { playlistLibrary: true },
    inventory: { playlists: {} }, libraryCheck: { active: false },
    run: { active: false, status: "ready", playlistStatuses: {}, issues: [] } });
  openPlaylistModal();
  expect(modalRoot.textContent.includes("Spotify"), "Add playlist explains Spotify support");
  expect(modalRoot.textContent.includes("YouTube Music when you sync"), "Internal conversion is explained");
  document.getElementById("playlist-url-input").value = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M";
  modalRoot.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  const save = calls.find(message => message.action === "savePlaylist");
  expect(save?.url === "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", "Spotify uses the normal playlist save action");
  expect(serviceClass("Spotify") === "spotify", "Spotify has its own service appearance");
  expect(!calls.some(message => /download|sync/i.test(message.action)), "Adding a Spotify link does not download songs");
  const style = document.createElement("style");
  style.textContent = ".modal-scrim, .modal { animation: none !important; }";
  document.head.append(style);
  await new Promise(resolve => setTimeout(resolve, 100));
  return { passed: checks.length, checks };
}
