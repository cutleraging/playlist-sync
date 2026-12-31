"use strict";

// Synthetic bridge snapshots: no accounts, network requests, or local library IO.
function benchmarkState(playlistCount, replacementCount, activeTab = "playlists") {
  return {
    activeTab, libraryPath: "/fixture/Music", platform: "Mac",
    dependencies: { ready: true, missing: [] },
    playlists: Array.from({ length: playlistCount }, (_, i) => ({
      id: `playlist-${i}`, name: `Playlist ${i}`, title: `Playlist ${i}`,
      service: "SoundCloud", url: `https://soundcloud.com/fixture/sets/playlist-${i}`,
    })),
    replacements: Array.from({ length: replacementCount }, (_, i) => ({
      id: `replacement-${i}`, kind: "youtube", title: `Track ${i}`, playlist: "Playlist 0",
      originalURL: `https://www.youtube.com/watch?v=original-${i}`,
      candidateURL: `https://www.youtube.com/watch?v=candidate-${i}`,
      candidateTitle: `Candidate ${i}`, status: "pending", selectedForSync: false,
    })),
    run: { active: true, status: "running", progressKnown: true, progress: 0,
      downloaded: 0, skipped: 0, failed: 0, currentPlaylist: "Playlist 0",
      currentTrack: "Track 0", message: "Downloading a track…",
      playlistStatuses: { "Playlist 0": "syncing" }, issues: [], soundcloudAudio: [] },
  };
}

function runRenderBenchmarks() {
  const results = [];
  const originalCreate = document.createElement.bind(document);
  let created = 0;
  document.createElement = (...args) => { created++; return originalCreate(...args); };
  try {
    for (const [name, playlists, replacements, tab, duplicate, approval] of [
      ["20 playlists: progress", 20, 200, "playlists", false],
      ["100 playlists: progress", 100, 1000, "playlists", false],
      ["200 reviews: progress", 20, 200, "review", false],
      ["1000 reviews: progress", 100, 1000, "review", false],
      ["1000 reviews: unchanged state", 100, 1000, "review", true],
      ["1000 reviews: approval toggle", 100, 1000, "review", false, true],
    ]) {
      const fixture = benchmarkState(playlists, replacements, tab);
      const trials = [];
      let nodesPerUpdate = 0;
      // A warm-up trial and five recorded trials, with layout forced after each
      // snapshot to include WebKit style/layout work. Bridge transport excluded.
      for (let trial = -1; trial < 5; trial++) {
        window.receiveState(structuredClone(fixture));
        document.getElementById("app").offsetHeight;
        created = 0;
        const start = performance.now();
        for (let update = 0; update < 30; update++) {
          const snapshot = structuredClone(fixture);
          if (approval) snapshot.replacements[0].selectedForSync = update % 2 === 0;
          else if (!duplicate) snapshot.run.progress = update + 1;
          window.receiveState(snapshot);
          document.getElementById("app").offsetHeight;
        }
        const msPerUpdate = (performance.now() - start) / 30;
        if (trial >= 0) trials.push(msPerUpdate);
        nodesPerUpdate = created / 30;
      }
      trials.sort((a, b) => a - b);
      results.push({ name, medianMs: trials[2], minMs: trials[0], maxMs: trials[4],
        nodesPerUpdate, trials: 5, updatesPerTrial: 30 });
    }
  } finally { document.createElement = originalCreate; }
  return results;
}
