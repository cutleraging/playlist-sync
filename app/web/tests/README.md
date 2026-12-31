# WebKit UI performance checks

Run these commands from the repository root on macOS with the Xcode command-line tools installed:

```sh
swiftc -parse-as-library -O \
    -module-cache-path /private/tmp/playlist-sync-perf-module-cache \
    -framework AppKit -framework WebKit \
    app/web/tests/RunWebKitBenchmarks.swift \
    -o /private/tmp/playlist-sync-webkit-bench

# Correctness and unnecessary-render regressions; exits nonzero on failure.
/private/tmp/playlist-sync-webkit-bench app/web/app.js app/web/tests/RenderTests.js

# Timings and DOM element counts, printed as JSON.
/private/tmp/playlist-sync-webkit-bench
```

The harness loads the real HTML, CSS, and JavaScript in a 1200 × 900 native
WKWebView. It copies the page into a temporary folder and uses a nonpersistent
website data store. It does not connect accounts, send native bridge actions,
or access music. WebKit requires access to macOS system services; a restricted
command sandbox may prevent it from starting.

Each benchmark warms up once, then records five trials of 30 state updates.
Timings include synthetic snapshot copying, JavaScript state handling, and
forced style/layout after every update. They exclude native bridge transport,
screen painting, network operations, and downloads. The JSON reports median,
minimum, and maximum trial averages, plus element creations per update.
Absolute timings vary with machine load; compare both sources sequentially on
the same host. Element counts and retained DOM identity give stable regression
signals without a fragile wall-clock threshold.

An optional first argument selects a different `app.js`, which allows an A/B
comparison without changing the working source:

```sh
/private/tmp/playlist-sync-webkit-bench .scratch/app-performance/baseline-app.js
/private/tmp/playlist-sync-webkit-bench app/web/app.js
```

`RenderTests.js` checks that progress and duplicate snapshots preserve list
nodes, that progress preserves focus, and that approvals, account status,
dependency changes, run completion, and playlist status changes still render.
The saved baseline fails on `progress preserves playlist DOM`.

Recorded measurements and validation limits are in
[the performance report](../../../.scratch/app-performance/RESULTS.md).
