"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(tag = "div") {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.textContent = "";
    const classes = new Set();
    this.classList = { add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name) };
  }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener() {}
  setAttribute() {}
  querySelectorAll(selector) {
    const matches = (element) => {
      const className = selector.match(/^\.([\w-]+)/)?.[1];
      if (className && !element.className?.split(" ").includes(className)) return false;
      if (!className && element.tagName !== selector.split("[")[0]) return false;
      const attribute = selector.match(/\[data-([\w-]+)\]/)?.[1];
      return !attribute || Object.hasOwn(element.dataset, attribute);
    };
    const visit = (element) => element.children.flatMap((child) => [...(matches(child) ? [child] : []), ...visit(child)]);
    return visit(this);
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0];
  }
  focus() {}
  select() {}
}

function text(element) {
  return element.textContent + element.children.map(text).join(" ");
}

function load(platform) {
  const nodes = new Map();
  const calls = [];
  const listeners = {};
  const window = { addEventListener: (event, callback) => { listeners[event] = callback; } };
  if (platform === "Mac") window.webkit = { messageHandlers: { bridge: { postMessage: (message) => calls.push(message) } } };
  const context = vm.createContext({ window, URL, setTimeout, clearTimeout, document: {
    documentElement: new Element("html"),
    addEventListener() {},
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); },
    createElement(tag) { return new Element(tag); },
    createTextNode(value) { const element = new Element(); element.textContent = value; return element; },
  } });
  const source = fs.readFileSync(path.join(__dirname, "../../web/app.js"), "utf8");
  vm.runInContext(source, context);
  if (platform === "Windows") {
    assert.equal(calls.length, 0, "Windows must wait for pywebview's bridge to be ready");
    window.pywebview = { api: { dispatch: (message) => { calls.push(message); return Promise.resolve(); } } };
    listeners.pywebviewready();
  }
  assert.equal(calls[0].action, "getState");
  vm.runInContext('send("runPlaylist", { id: "fixture" })', context);
  assert.equal(calls[1].action, "runPlaylist");
  assert.equal(calls[1].id, "fixture");
  const state = { libraryPath: "C:/Music", playlists: [], replacements: [], dependencies: { ready: true, missing: [] },
                  run: { active: false, status: "ready" } };
  if (platform === "Windows") state.platform = "Windows";
  window.receiveState(state);
  const output = text(nodes.get("app"));
  assert.ok(output.includes(platform === "Mac" ? "Open in Finder" : "Open in Explorer"));
  assert.ok(output.includes(platform === "Mac" ? "LOCAL LIBRARY · MAC" : "LOCAL LIBRARY · WINDOWS"));
  assert.ok(output.includes(platform === "Mac" ? "SAVED ON THIS MAC" : "SAVED ON THIS PC"));
  assert.ok(output.includes("Account login"));
  assert.ok(output.includes("Public access"));
  const fixtures = [
    [{ source: "browser" }, "Not tested"],
    [{ source: "cookies", verification: { status: "signedOut", checkedAt: "2026-10-16T12:00:00Z" } }, "Signed out"],
    [{ source: "token", verification: { status: "unverified", checkedAt: "2026-10-16T12:00:00Z" } }, "Could not verify"],
    [{ source: "token", verification: { status: "signedIn", accountName: "Fixture listener", plan: "Go+", planVerified: true, checkedAt: "2026-10-16T12:00:00Z" } }, "Signed in as Fixture listener · Go+"],
    [{ source: "token", verification: { status: "signedIn", plan: "Go+", planVerified: false, checkedAt: "2026-10-16T12:00:00Z" } }, "Plan unverified"],
    [{ source: "browser", verification: { status: "signedIn", accountName: "Old result", checkedAt: "invalid" } }, "Could not verify"],
  ];
  for (const [account, expected] of fixtures) {
    window.receiveState({ ...state, accounts: { soundcloud: account, youtube: { source: "publicAccess" } } });
    assert.ok(text(nodes.get("app")).includes(expected), expected);
  }
  window.receiveState({ ...state, libraryPath: null, accounts: { soundcloud: fixtures[3][0] } });
  assert.ok(text(nodes.get("app")).includes("Signed in as Fixture listener · Go+"), "status is visible before choosing a music folder");
  vm.runInContext('send("showAccounts")', context);
  assert.equal(calls.at(-1).action, "showAccounts");
  const errors = Array.from({ length: 8 }, (_, index) => `Jazz · Track ${index}: Download failed`);
  errors.push("Jazz · Private track: ERROR: https://cdn.example/audio?token=PRIVATE_TOKEN Authorization: Bearer PRIVATE_BEARER");
  window.receiveState({ ...state, playlists: [{ id: "one", name: "Jazz", service: "SoundCloud", url: "https://soundcloud.com/fixture/sets/jazz" }],
    run: { active: false, status: "issues", failed: 9, issues: errors, playlistStatuses: { Jazz: "syncing" } } });
  assert.ok(!text(nodes.get("app")).includes("syncing"), "an inactive run never renders a syncing label");
  assert.ok(text(nodes.get("app")).includes("Review errors"), "sync errors have a dedicated review action");
  vm.runInContext('openSyncErrorsModal()', context);
  const descendants = (element) => [element, ...element.children.flatMap(descendants)];
  const report = descendants(nodes.get("modal-root")).find((element) => element.className?.includes("sync-error-report"));
  assert.ok(report.value.includes("Track 7"), "the error report includes every error, beyond the compact preview");
  assert.ok(report.value.includes("Jazz"));
  assert.ok(!report.value.includes("PRIVATE_TOKEN") && !report.value.includes("PRIVATE_BEARER"), "copied reports redact signed URLs and credentials");
}

load("Mac");
load("Windows");
console.log("PASS: Mac bridge, Windows readiness/dispatch, and platform-specific UI labels");
