"""Windows native shell for the shared Playlist Sync interface."""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SOURCE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE_ROOT / "code"))

import credentials
from download_settings import DEFAULTS, preferences_environment, validated_preferences, migrate_preferences
from datetime import datetime, timezone
from app_playlist_runner import safe_error_message
from desktop_platform import (archive_name, atomic_json, detect_service, exclusive_lock,
                              default_folder_name,
                              library_state, merge_archives, playlist_directory,
                              subprocess_options, validate_name)


def empty_run() -> dict[str, Any]:
    return dict(active=False, status="ready", message="", currentPlaylist="", currentTrack="",
                progressKnown=False, progress=0, downloaded=0, skipped=0, failed=0,
                issues=[], playlistStatuses={}, soundcloudAudio=[], activeTracks=[], audioResults=[])


def finish_playlist_statuses(run: dict[str, Any]) -> None:
    for name, status in run.get("playlistStatuses", {}).items():
        if status == "waiting":
            run["playlistStatuses"][name] = "not started"
        elif status == "syncing":
            run["playlistStatuses"][name] = {"stopped": "stopped", "success": "complete"}.get(run["status"], "needs attention")


def replacement_archive(state: Path, playlist_name: str) -> Path:
    identity = hashlib.sha256(playlist_name.casefold().encode("utf-8")).hexdigest()
    return state / "replacement-archives" / (identity + ".txt")


class Bridge:
    def __init__(self, support: Path, resources: Path, worker: Path):
        self._support, self._resources, self._worker = support, resources, worker
        self._window = None
        self._audio_busy = False
        self._audio_stop = None
        self._mutex = threading.RLock()
        self._playlist_check_mutex = threading.Lock()
        self._playlist_request_id: str | None = None
        self._stop = support / "stop-requested"
        self._accounts = support / "accounts.bin"
        self._track_results: dict[tuple[str, str], dict[str, Any]] = {}
        self._playlist_errors: dict[str, str] = {}
        self._notices: list[str] = []
        self._completed_playlists: set[str] = set()
        self._model: dict[str, Any] = dict(libraryPath=None, playlists=[], replacements=[], run=empty_run())
        path = support / "settings.json"
        if path.exists():
            self._model.update(json.loads(path.read_text(encoding="utf-8")))
        self._model.setdefault("accountStatus", {service: {"source": "unknown" if self._accounts.exists() else "publicAccess"}
                                                  for service in ("soundcloud", "youtube")})
        self._model["preferences"], migrated = migrate_preferences(self._model.get("preferences") or {})
        if migrated:
            self._model["run"]["message"] = "Audio settings updated. Review the loudness target and true-peak ceiling for future downloads."
        self._model.setdefault("playlistSort", "name")
        self._model.setdefault("libraryReviews", {})
        self._model.setdefault("libraryRuns", {})
        if self._model["run"].get("active"):
            self._model["run"].update(active=False, status="stopped",
                                      message="The last sync was interrupted. Completed tracks remain saved; sync again to continue.")
        if not self._model["run"].get("active"):
            finish_playlist_statuses(self._model["run"])
        self._save()

    def _save(self) -> None:
        atomic_json(self._support / "settings.json", self._model)

    def _call(self, function: str, value: Any) -> None:
        if self._window is not None:
            self._window.evaluate_js(f"window.{function}({json.dumps(value, ensure_ascii=True)})")

    def _publish(self) -> None:
        payload = copy.deepcopy({key: value for key, value in self._model.items() if key not in {"libraryReviews", "libraryRuns"}})
        payload["platform"] = "Windows"
        payload["capabilities"] = {"audioQC": True}
        payload["libraryCheck"] = {"active": self._audio_busy, "mode": "audioQC"}
        payload["accounts"] = payload.pop("accountStatus", {})
        missing = [name for name in ("ffmpeg.exe", "ffprobe.exe", "qjs.exe")
                   if not (self._resources / "runtime" / name).is_file()]
        if not self._worker.is_file():
            missing.append("sync worker")
        payload["dependencies"] = dict(ready=not missing, missing=missing)
        # Never send review-file paths or internal fields through the page bridge.
        for item in payload["replacements"]:
            fields = item.get("fields", {})
            item["sourceID"] = fields.get("soundcloud_id" if item.get("kind") == "drm" else "youtube_id", "")
            item["sourcePlaylistURL"] = fields.get("source_playlist_url", fields.get("source_url", ""))
            item.pop("fields", None)
            item.pop("headers", None)
        self._call("receiveState", payload)

    def _environment(self) -> dict[str, str]:
        result = dict(os.environ)
        # Credentials/configuration must come from this profile, not a shell's settings.
        for key in list(result):
            if key.startswith(("YOUTUBE_", "SOUNDCLOUD_", "YT_DLP_", "APP_", "DRM_")):
                result.pop(key)
        runtime = self._resources / "runtime"
        result.update(YT_DLP_REAL_BIN=str(self._worker), YT_DLP_BIN=str(self._worker),
                      FFMPEG_LOCATION=str(runtime), YT_DLP_JS_RUNTIMES="quickjs:" + str(runtime / "qjs.exe"),
                      APP_NO_YTDLP_CONFIG="1", APP_NO_REMOTE_COMPONENTS="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                      PATH=str(runtime) + os.pathsep + result.get("PATH", ""))
        preferences = self._model["preferences"]
        result.update(preferences_environment(preferences))
        return result

    def dispatch(self, body: dict[str, Any]) -> None:
        """The sole public JS API. All UI actions have backend validation."""
        if body.get("action") == "cancelPlaylistSave":
            with self._playlist_check_mutex:
                if self._playlist_request_id == body.get("requestID"):
                    self._playlist_request_id = None
            return
        if body.get("action") == "savePlaylist":
            # Network validation must not hold the UI/model mutex. A cancelled
            # check may finish in the background, but cannot save stale state.
            try:
                self._save_playlist(body)
                with self._mutex:
                    self._publish()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                self._call("receivePlaylistSaveResult", dict(requestID=body.get("requestID"), error=str(error)))
            return
        with self._mutex:
            rollback = copy.deepcopy(self._model) if body.get("action") in {"savePreferences", "setPlaylistSort", "saveReplacementLink", "setReplacementApproval", "setAllReplacementApprovals", "declineReplacement", "removePlaylist", "chooseLibrary"} else None
            try:
                action = body.get("action")
                if action == "getState":
                    self._publish()
                    return
                if action == "stopRun":
                    (self._audio_stop if self._audio_busy and self._audio_stop else self._stop).touch()
                    self._model["run"]["message"] = "Finishing active tracks before stopping…"
                    self._publish()
                    return
                if (self._model["run"]["active"] or self._audio_busy) and action not in {"openFolder", "openOriginals", "setPlaylistSort"}:
                    raise ValueError("Wait until this sync finishes before changing settings.")
                if action == "audioQC":
                    self._start_audio_qc(body)
                elif action == "chooseLibrary":
                    self._choose_library()
                elif action == "openFolder":
                    if self._model["libraryPath"]:
                        os.startfile(self._model["libraryPath"])
                elif action == "openOriginals":
                    playlist = next((item for item in self._model["playlists"] if item["id"] == body.get("id")), None)
                    if playlist and self._model["libraryPath"]:
                        originals = playlist_directory(Path(self._model["libraryPath"]), playlist["name"]) / ".playlist-sync-originals"
                        if originals.is_dir():
                            os.startfile(originals)
                        else:
                            self._call("receiveNotice", dict(message="This playlist has no audio backups from earlier versions."))
                elif action == "savePreferences":
                    self._model["preferences"] = validated_preferences({key: body[key] for key in DEFAULTS if key in body})
                elif action == "setPlaylistSort":
                    if body.get("sort") not in {"name", "service", "added"}:
                        raise ValueError("Choose a supported playlist order.")
                    self._model["playlistSort"] = body["sort"]
                elif action == "saveReplacementLink":
                    self._save_replacement_link(body)
                elif action == "removePlaylist":
                    if self._window.create_confirmation_dialog("Remove source playlist?", "Its music folder and download history will be kept."):
                        self._model["playlists"] = [p for p in self._model["playlists"] if p["id"] != body.get("id")]
                elif action in {"runAll", "runPlaylist", "syncApprovedReplacements"}:
                    self._start(action, body.get("id"))
                elif action in {"setReplacementApproval", "setAllReplacementApprovals", "declineReplacement"}:
                    for item in self._model["replacements"]:
                        if action == "setAllReplacementApprovals" and "ids" in body and item["id"] not in body["ids"]:
                            continue
                        if action != "setAllReplacementApprovals" and item["id"] != body.get("id"):
                            continue
                        if item["status"] in {"pending", "failed"} and (item["candidateURL"] or action == "declineReplacement"):
                            if action == "declineReplacement":
                                item.update(status="declined", selectedForSync=False)
                            else:
                                item["selectedForSync"] = body.get("approved") is True
                elif action == "showAccounts":
                    self._show_accounts()
                elif action == "importAccountCookies":
                    self._import_cookies(body.get("service"))
                elif action == "disconnectAccounts":
                    self._accounts.unlink(missing_ok=True)
                    self._model["accountStatus"] = {}
                    self._show_accounts()
                elif action == "testAccount":
                    self._test_account(body.get("service"))
                else:
                    raise ValueError("This action is unavailable.")
                self._save()
                self._publish()
                if action == "savePreferences":
                    self._call("receiveNotice", dict(message="Download settings saved."))
                elif action == "saveReplacementLink":
                    self._call("receiveNotice", dict(message="Replacement link saved. Review it, then approve when ready."))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                if rollback is not None:
                    self._model = rollback
                    self._publish()
                if body.get("action") == "savePlaylist":
                    self._call("receivePlaylistSaveResult", dict(requestID=body.get("requestID"), error=str(error)))
                elif body.get("action") == "audioQC":
                    self._call("receiveAudioQC", dict(operation="error", message=str(error)))
                else:
                    self._call("receiveNotice", dict(error=str(error)))

    def _start_audio_qc(self, body: dict[str, Any]) -> None:
        playlist = next((p for p in self._model["playlists"] if p["id"] == body.get("playlistID") or p["name"] == body.get("playlist")), None)
        if not playlist or not self._model.get("libraryPath"):
            raise ValueError("Choose a downloaded track from an existing playlist.")
        request = {key: body[key] for key in ("operation", "trackID", "reportID", "token", "findingID", "start") if key in body}
        request["playlistID"] = playlist["id"]
        state = self._state_directory()
        work = state / "jobs" / uuid.uuid4().hex
        work.mkdir(parents=True)
        stop = work / "stop.flag"
        self._audio_busy = True
        self._audio_stop = stop
        def run() -> None:
            result = dict(operation="error", message="Audio QC did not return a result. Reopen the report to check its current state.")
            try:
                job = dict(mode="audioQC", library=self._model["libraryPath"], state=str(state), stop=str(stop),
                           playlists=self._model["playlists"], qc=request, playlistIDs=[playlist["id"]])
                path = work / "job.json"
                atomic_json(path, job)
                env = dict(os.environ, FFMPEG_LOCATION=str(self._resources / "runtime"), APP_LIBRARY_JOB="1")
                process = subprocess.Popen([str(self._worker), "--audio-qc", "--job", str(path)], env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", **subprocess_options())
                for line in process.stdout:
                    if line.startswith("APP_EVENT\t"):
                        event = json.loads(line.split("\t", 1)[1])
                        if event.get("event") == "audioQC":
                            result = event
                process.wait()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
            finally:
                with self._mutex:
                    self._audio_busy = False
                    self._audio_stop = None
                    self._publish()
                self._call("receiveAudioQC", result)
        threading.Thread(target=run).start()

    def _choose_library(self) -> None:
        import webview
        chosen = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if chosen:
            path = Path(chosen[0]).resolve()
            if not path.is_dir():
                raise ValueError("Choose an existing music folder.")
            self._select_library(path)

    def _select_library(self, path: Path) -> None:
        previous = self._model["libraryPath"]
        if previous == str(path):
            return
        if previous:
            key = library_state(self._support, Path(previous)).name
            self._model["libraryReviews"][key] = copy.deepcopy(self._model["replacements"])
            self._model["libraryRuns"][key] = copy.deepcopy(self._model["run"])
        key = library_state(self._support, path).name
        self._model.update(libraryPath=str(path), replacements=copy.deepcopy(self._model["libraryReviews"].get(key, [])),
                           run=copy.deepcopy(self._model["libraryRuns"].get(key, empty_run())))

    def _state_directory(self) -> Path:
        if not self._model["libraryPath"]:
            raise ValueError("Choose your music folder first.")
        return library_state(self._support, Path(self._model["libraryPath"]))

    def _capture(self, arguments: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
        with credentials.environment(self._accounts, self._environment()) as environment:
            return subprocess.run([str(self._worker), *arguments], env=environment,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, **subprocess_options())

    def _playlist_request_is_current(self, request_id: str) -> bool:
        with self._playlist_check_mutex:
            return self._playlist_request_id == request_id

    @contextmanager
    def _playlist_check(self, request_id: str):
        with self._playlist_check_mutex:
            if self._playlist_request_id is not None:
                raise ValueError("A playlist check is already in progress.")
            self._playlist_request_id = request_id
        try:
            yield lambda: self._playlist_request_is_current(request_id)
        finally:
            with self._playlist_check_mutex:
                if self._playlist_request_id == request_id:
                    self._playlist_request_id = None

    def _save_playlist(self, body: dict[str, Any]) -> None:
        with self._mutex:
            if self._model["run"]["active"]:
                raise ValueError("Wait until this sync finishes before changing playlists.")
        with self._playlist_check(body.get("requestID") or str(uuid.uuid4())) as is_current:
            self._save_playlist_checked(body, is_current)

    def _save_playlist_checked(self, body: dict[str, Any], is_current) -> None:
        self._state_directory()
        name = body.get("name", "").strip()
        urls = list(dict.fromkeys(line.strip() for line in body["url"].splitlines() if line.strip()))
        if not 1 <= len(urls) <= 50:
            raise ValueError("Use between 1 and 50 playlist links, one per line.")
        sources = [{"url": link, "service": detect_service(link)} for link in urls]
        url = urls[0]
        if name or body.get("id"):
            name = validate_name(name)
        service = detect_service(url)
        library = Path(self._model["libraryPath"])
        old = copy.deepcopy(next((p for p in self._model["playlists"] if p["id"] == body.get("id")), None))
        for playlist in self._model["playlists"]:
            if playlist != old and playlist["name"].casefold() == name.casefold():
                raise ValueError("That music folder name is already used by another source playlist.")
        metadata = None
        for source in sources:
            with credentials.environment(self._accounts, self._environment()) as environment:
                prefix = "SOUNDCLOUD" if source["service"] == "SoundCloud" else "YOUTUBE"
                arguments = [str(self._worker), "--ignore-config", "--flat-playlist", "--dump-single-json",
                             "--playlist-end", "1", "--socket-timeout", "15", "--retries", "0", "--no-warnings"]
                if environment.get(prefix + "_COOKIE_FILE"):
                    arguments.extend(("--cookies", environment[prefix + "_COOKIE_FILE"]))
                if source["service"] == "Spotify":
                    arguments = [str(self._worker), "--spotify-catalog", "--playlist-url", source["url"], "--limit", "1"]
                else:
                    arguments.append(source["url"])
                result = subprocess.run(arguments, env=environment, capture_output=True, text=True,
                                        encoding="utf-8", errors="replace", timeout=45 if source["service"] == "Spotify" else 20, **subprocess_options())
            if not is_current():
                return
            if result.returncode:
                raise ValueError("Could not read this source playlist. Check the link, connection, and account cookies.")
            current_metadata = json.loads(result.stdout)
            if not isinstance(current_metadata, dict) or not isinstance(current_metadata.get("entries"), list):
                raise ValueError("This link did not return a source playlist.")
            metadata = metadata or current_metadata
        name = name or default_folder_name(str(metadata.get("title") or "Playlist"))
        target = playlist_directory(library, name)
        if any(item != old and item["name"].casefold() == name.casefold() for item in self._model["playlists"]):
            raise ValueError("That music folder name is already used. Enter a different folder name.")
        updated = dict(id=old["id"] if old else str(uuid.uuid4()), name=name, url=url,
                       service=service, sources=sources, title=metadata.get("title") or name,
                       addedAt=old.get("addedAt", "") if old else datetime.now(timezone.utc).isoformat())
        with self._mutex, exclusive_lock(library / ".playlist-sync.lock"):
            if not is_current():
                return
            if self._model["run"]["active"] or Path(self._model["libraryPath"]) != library:
                raise ValueError("The library changed during the playlist check. Try again.")
            if old and old not in self._model["playlists"]:
                raise ValueError("This playlist changed during the check. Open it and try again.")
            previous = copy.deepcopy(self._model)
            source, moved = None, False
            try:
                if old and old["name"] != name:
                    source = playlist_directory(library, old["name"])
                    if target.exists() and source != target:
                        raise ValueError("The destination folder already exists. Choose an unused name.")
                    if source.exists():
                        source.rename(target)
                        moved = True
                    state = self._state_directory()
                    archives = state / ".playlist-archives"
                    merge_archives(archives / archive_name(updated), archives / archive_name(old))
                    merge_archives(replacement_archive(state, name), replacement_archive(state, old["name"]))
                    for item in self._model["replacements"]:
                        if item["playlist"] == old["name"]:
                            item["playlist"] = name
                            item["fields"]["playlist"] = name
                if old:
                    self._model["playlists"][self._model["playlists"].index(old)] = updated
                else:
                    self._model["playlists"].append(updated)
                self._save()
            except (OSError, ValueError, RuntimeError):
                self._model = previous
                if moved:
                    try:
                        target.rename(source)
                    except OSError as recovery_error:
                        raise RuntimeError(f"Settings could not be saved. Your music is at {target}; restore its previous name before syncing again.") from recovery_error
                raise
        self._call("receivePlaylistSaveResult", dict(requestID=body.get("requestID"), successMessage="Playlist saved."))

    def _start(self, action: str, playlist_id: str | None) -> None:
        if self._model.get("libraryPath") and shutil.disk_usage(self._model["libraryPath"]).free < 256 * 1024 * 1024:
            raise ValueError("The music disk has less than 256 MB free. Free space for downloads and temporary files, then retry.")
        if shutil.disk_usage(tempfile.gettempdir()).free < 64 * 1024 * 1024:
            raise ValueError("The system temporary disk has less than 64 MB free. Free space for temporary files, then retry.")
        state_dir = self._state_directory()
        selected = [copy.deepcopy(p) for p in self._model["playlists"]
                    if action != "runPlaylist" or p["id"] == playlist_id]
        approved = [copy.deepcopy(r) for r in self._model["replacements"]
                    if r.get("selectedForSync") and r["status"] in {"pending", "failed"} and r["candidateURL"]]
        if action == "syncApprovedReplacements" and not approved:
            raise ValueError("Approve at least one replacement first.")
        if action != "syncApprovedReplacements" and not selected:
            raise ValueError("Add a source playlist before syncing.")
        self._stop.unlink(missing_ok=True)
        self._track_results.clear()
        self._playlist_errors.clear()
        self._notices.clear()
        self._completed_playlists.clear()
        self._model["run"] = empty_run()
        self._model["run"].update(active=True, status="running", message="Connecting to your music service…")
        self._model["run"]["playlistStatuses"] = ({p["playlist"]: "waiting" for p in approved}
                                                    if action == "syncApprovedReplacements" else
                                                    {p["name"]: "waiting" for p in selected})
        self._save()
        thread = threading.Thread(target=self._run, args=(selected, approved if action == "syncApprovedReplacements" else None, state_dir))
        thread.start()

    def _refresh_metrics(self) -> None:
        run = self._model["run"]
        for status in ("downloaded", "skipped", "failed"):
            run[status] = sum(result["status"] == status for result in self._track_results.values())
        run["failed"] += len(self._playlist_errors)
        run["issues"] = [f'{playlist} · {result["title"]}: {result["message"]}'
                         for (playlist, key), result in sorted(self._track_results.items()) if result["status"] == "failed"]
        run["issues"] += [(f"{playlist}: " if playlist else "") + message
                          for playlist, message in sorted(self._playlist_errors.items())]
        run["issues"] += self._notices

    def _consume(self, line: str) -> None:
        if line.startswith("APP_AUDIO\t"):
            quality = json.loads(line.split("\t", 1)[1])
            if isinstance(quality, dict):
                values = [str(quality.get("title") or "SoundCloud track"),
                          str(quality.get("acodec") or "codec unknown"),
                          str(quality.get("abr") or "bitrate unknown") + (" kbps" if quality.get("abr") else ""),
                          str(quality.get("format_note") or "quality designation unknown")]
                with self._mutex:
                    self._model["run"]["soundcloudAudio"] = (self._model["run"]["soundcloudAudio"] + [" · ".join(values)])[-12:]
                    self._publish()
            return
        if not line.startswith("APP_EVENT\t"):
            return
        event = json.loads(line.split("\t", 1)[1])
        with self._mutex:
            run = self._model["run"]
            kind = event["event"]
            if event.get("playlist"):
                run["currentPlaylist"] = event["playlist"]
            if kind == "playlistStart":
                self._completed_playlists.discard(event["playlist"])
                self._playlist_errors.pop(event["playlist"], None)
                run.update(progressKnown=True, progress=0)
                run["playlistStatuses"][event["playlist"]] = "syncing"
            elif kind == "trackStarted":
                run["currentTrack"] = event["title"]
                tracks = run.setdefault("activeTracks", [])
                identity = event["playlist"] + ":" + event.get("trackKey", event["title"])
                tracks[:] = [track for track in tracks if track["id"] != identity]
                tracks.append(dict(id=identity, playlist=event["playlist"], title=event["title"], progress=0))
            elif kind == "trackProgress":
                identity = event["playlist"] + ":" + event.get("trackKey", "")
                for track in run.get("activeTracks", []):
                    if track["id"] == identity:
                        track["progress"] = max(0, min(100, event.get("progress", 0)))
            elif kind == "queueProgress":
                for key in ("downloadWorkers", "maxDownloadWorkers", "adaptiveDownloads", "audioProcessingSlots"):
                    run[key] = event.get(key)
                fraction = (len(self._completed_playlists) + event["completed"] / max(1, event["total"])) / max(1, len(run["playlistStatuses"]))
                run.update(progressKnown=True, progress=max(run["progress"], min(100, 100 * fraction)))
            elif kind == "audioProcessing":
                run["message"] = "Checking audio and matching loudness…"
                identity = event.get("playlist", "") + ":" + event.get("trackKey", "")
                for track in run.get("activeTracks", []):
                    if track["id"] == identity:
                        track["phase"] = "Checking audio"
            elif kind == "audioAnalysis":
                fields = ["title", "status", "profile", "loudness", "truePeak", "codec", "sampleRate", "warnings", "eq", "source", "reportID", "playlist", "outputStatus"]
                run["audioResults"] = (run.get("audioResults", []) + [{key: event.get(key, "") for key in fields}])[-12:]
            elif kind == "trackFinished":
                status = event["status"]
                identity = (event["playlist"], event.get("trackKey") or event.get("title", "Track"))
                run["activeTracks"] = [track for track in run.get("activeTracks", []) if track["id"] != ":".join(identity)]
                previous = self._track_results.get(identity)
                if previous is None or previous["status"] != "downloaded":
                    self._track_results[identity] = dict(status=status, title=event.get("title", "Track"),
                        message=safe_error_message(event.get("message") or "Could not download this track."))
                completed = sum(1 for key in self._track_results if key[0] == event["playlist"])
                fraction = (len(self._completed_playlists) + completed / max(1, event["total"])) / max(1, len(run["playlistStatuses"]))
                run.update(progressKnown=True, progress=max(run["progress"], min(100, 100 * fraction)))
            elif kind == "playlistFinished":
                self._completed_playlists.add(event["playlist"])
                failed = event["failed"] or event["playlist"] in self._playlist_errors
                run["playlistStatuses"][event["playlist"]] = "needs attention" if failed else "complete"
            elif kind == "playlistStopped":
                run["playlistStatuses"][event["playlist"]] = "stopped"
            elif kind == "playlistError":
                playlist = event.get("playlist", "")
                self._playlist_errors[playlist] = safe_error_message(event.get("message") or "Playlist could not finish.")
                if playlist:
                    run["playlistStatuses"][playlist] = "needs attention"
            elif kind == "notice":
                message = safe_error_message(event.get("message") or "Playlist could not finish.")
                if message not in self._notices:
                    self._notices.append(message)
            elif kind == "phase":
                run.update(message=event["message"], progressKnown=False)
            self._refresh_metrics()
            self._publish()

    def _stream(self, arguments: list[str], environment: dict[str, str], log: Path) -> int:
        with log.open("a", encoding="utf-8") as handle:
            process = subprocess.Popen([str(self._worker), *arguments], env=environment,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace", **subprocess_options())
            for line in process.stdout:
                # Raw downloader output can contain signed URLs; retain only structured safe events.
                if line.startswith(("APP_EVENT\t", "APP_AUDIO\t")):
                    handle.write(line)
                    handle.flush()
                    self._consume(line)
            return process.wait()

    def _run(self, selected: list[dict], approved: list[dict] | None, state_dir: Path) -> None:
        code = 1
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            with credentials.environment(self._accounts, self._environment()) as environment:
                environment.update(TARGET_DIRECTORY=self._model["libraryPath"], LOG_DIRECTORY=str(state_dir / "logs"),
                                   PLAYLIST_DIRECTORY=self._model["libraryPath"], PYTHON_BIN=str(self._worker),
                                   SYNC_STOP_FILE=str(self._stop), APP_NO_YTDLP_CONFIG="1",
                                   OUTPUT_TEMPLATE="%(title)s.%(ext)s")
                if approved is not None:
                    code = self._run_approved(approved, state_dir, environment)
                else:
                    job = state_dir / "job.json"
                    atomic_json(job, dict(playlists=selected, library=self._model["libraryPath"],
                                          state=str(state_dir), stop=str(self._stop)))
                    code = self._stream(["--desktop-sync", "--job", str(job)], environment, state_dir / "events.log")
                    with self._mutex:
                        self._collect_reviews(state_dir)
        except Exception:
            with self._mutex:
                playlist = self._model["run"]["currentPlaylist"]
                self._playlist_errors[playlist] = "The sync could not finish. Check your music folder, account access, and bundled tools."
                self._refresh_metrics()
        finally:
            with self._mutex:
                run = self._model["run"]
                stopped = self._stop.exists() or code == 130
                if code and not stopped and not run["issues"]:
                    playlist = run["currentPlaylist"]
                    self._playlist_errors[playlist] = "The sync worker stopped before this playlist could finish. Completed music is saved."
                    self._refresh_metrics()
                status = "stopped" if stopped else "issues" if code or run["issues"] else "success"
                run.update(active=False, activeTracks=[], status=status, message={
                    "stopped": "Sync stopped safely. Completed tracks and approvals are saved.",
                    "issues": "Sync finished with issues. Review the details and try again.",
                    "success": "Your library is up to date."}[status])
                finish_playlist_statuses(run)
                self._save()
                self._publish()

    def _collect_reviews(self, state_dir: Path) -> None:
        latest = state_dir / "logs" / "runs" / "latest_run.txt"
        if not latest.exists():
            return
        run_dir = Path(latest.read_text(encoding="utf-8"))
        for kind, filename in (("drm", "drm_replacements.tsv"), ("youtube", "youtube_replacements.tsv")):
            path = run_dir / filename
            if not path.exists():
                continue
            with path.open(encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle, delimiter="\t")
                for fields in reader:
                    original = fields.get("soundcloud_url" if kind == "drm" else "youtube_url", "")
                    candidate = fields.get("youtube_url" if kind == "drm" else "replacement_url", "")
                    id_key = "soundcloud_id" if kind == "drm" else "youtube_id"
                    source_id = fields.get(id_key, "")
                    if any(r["kind"] == kind and r["playlist"] == fields["playlist"]
                           and (r.get("fields",{}).get(id_key)==source_id if source_id else bool(original) and r["originalURL"]==original)
                           and (r["candidateURL"]==candidate or not candidate) for r in self._model["replacements"]):
                        continue
                    self._model["replacements"].append(dict(
                        id=str(uuid.uuid4()), kind=kind, title=fields.get("soundcloud_title" if kind == "drm" else "youtube_title", "Unavailable track"),
                        playlist=fields["playlist"], originalURL=original, candidateURL=candidate,
                        candidateTitle=fields.get("youtube_title" if kind == "drm" else "replacement_title", ""),
                        candidateService="YouTube" if kind == "drm" else fields.get("replacement_service", ""),
                        notes=fields.get("notes", ""), status="pending", selectedForSync=False,
                        fields=fields, headers=reader.fieldnames))

    def _save_replacement_link(self, body: dict) -> None:
        from urllib.parse import urlparse, parse_qs
        import re
        item = next((row for row in self._model["replacements"] if row["id"] == body.get("id")), None)
        if not item or item["status"] not in {"pending", "failed"}:
            raise ValueError("This review item cannot be edited now.")
        link = str(body.get("url", "")).strip()
        parsed = urlparse(link)
        host = (parsed.hostname or "").lower()
        parts = parsed.path.strip("/").split("/")
        video = parts[0] if host == "youtu.be" else parse_qs(parsed.query).get("v", [""])[0]
        service = ""
        if parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password:
            if host in {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"} and re.fullmatch(r"[A-Za-z0-9_-]{11}", video) and (host == "youtu.be" or parsed.path == "/watch"):
                service = "youtube"
            elif item["kind"] == "youtube":
                if host in {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"} and len(parts) == 2 and parts[0] not in {"sets", "tracks"} and parts[1] != "sets": service = "soundcloud"
                elif host.endswith(".bandcamp.com") and len(parts) == 2 and parts[0] == "track": service = "bandcamp"
        if not service:
            raise ValueError("Enter a direct YouTube video link" + ("." if item["kind"] == "drm" else ", SoundCloud song or Bandcamp track link."))
        title = str(body.get("title", "")).strip()
        item.update(candidateURL=link, candidateTitle="Manually supplied link", candidateService={"youtube":"YouTube", "soundcloud":"SoundCloud", "bandcamp":"Bandcamp"}[service],
                    status="pending", selectedForSync=False, error=None,
                    notes="Link supplied manually. Listen and confirm before approving. Download checks metadata and compares duration when both durations are known.")
        fields = item["fields"]
        fields["youtube_url" if item["kind"] == "drm" else "replacement_url"] = link
        fields["approval"] = "PENDING"
        if item["kind"] == "youtube": fields["replacement_service"] = service
        if title:
            item["title"] = title
            fields["soundcloud_title" if item["kind"] == "drm" else "youtube_title"] = title
        item["headers"] = list(dict.fromkeys([*item["headers"], *fields]))

    def _run_approved(self, approved: list[dict], state_dir: Path, environment: dict[str, str]) -> int:
        codes = []
        with exclusive_lock(Path(self._model["libraryPath"]) / ".playlist-sync.lock"):
            for item in approved:
                if self._stop.exists():
                    return 130
                playlist_directory(Path(self._model["libraryPath"]), item["playlist"])
                already_present = self._has_replacement_audio(item)
                with self._mutex:
                    self._model["run"].update(currentPlaylist=item["playlist"], currentTrack=item.get("title") or item.get("candidateTitle", "Replacement"),
                                              message="Syncing approved replacements…", progressKnown=False)
                    self._model["run"]["playlistStatuses"][item["playlist"]] = "syncing"
                    self._publish()
                review = state_dir / "approved.tsv"
                fields = dict(item["fields"], approval="APPROVED")
                with review.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=item["headers"], delimiter="\t")
                    writer.writeheader()
                    writer.writerow(fields)
                flag = "--drm" if item["kind"] == "drm" else "--youtube-replacements"
                archive = replacement_archive(state_dir, item["playlist"])
                code = self._stream([flag, "download", "--file", str(review), "--target-directory",
                                     self._model["libraryPath"], "--archive-file", str(archive),
                                     "--yt-dlp", str(self._worker)], environment, state_dir / "events.log")
                if code == 0 and not self._has_replacement_audio(item):
                    code = 1
                codes.append(code)
                with self._mutex:
                    current = next(r for r in self._model["replacements"] if r["id"] == item["id"])
                    current.update(status="downloaded" if code == 0 else "failed", selectedForSync=code != 0)
                    counter = "failed" if code else "skipped" if already_present else "downloaded"
                    self._track_results[(item["playlist"], item["id"])] = dict(
                        status=counter, title=item.get("title") or item.get("candidateTitle", "Replacement"),
                        message="This replacement did not finish with a verified M4A. Review and retry it.")
                    self._model["run"].update(progressKnown=True, progress=100 * len(codes) / len(approved))
                    if code:
                        current["error"] = "This replacement did not finish with a verified M4A. Review and retry it."
                    else:
                        current.pop("error", None)
                    self._refresh_metrics()
                    playlist_failed = any(result["status"] == "failed" for (playlist, _), result in self._track_results.items()
                                          if playlist == item["playlist"])
                    self._model["run"]["playlistStatuses"][item["playlist"]] = "needs attention" if playlist_failed else "complete"
                    self._save()
                    self._publish()
        return 1 if any(codes) else 0

    def _has_replacement_audio(self, item: dict[str, Any]) -> bool:
        from content_dedup import source_keys
        from mutagen import MutagenError
        from mutagen.mp4 import MP4
        directory = playlist_directory(Path(self._model["libraryPath"]), item["playlist"])
        expected = set(source_keys(urls=[item["candidateURL"]]))
        for path in directory.glob("*.m4a"):
            if path.is_symlink() or path.name.startswith("."):
                continue
            try:
                audio = MP4(path)
                comments = [str(value) for value in audio.get("©cmt", [])]
                keys = set(source_keys(urls=comments))
                matches = bool(expected & keys) if expected else item["candidateURL"].rstrip("/") in [value.rstrip("/") for value in comments]
                if matches and audio.info.length > 0:
                    return True
            except (OSError, ValueError, MutagenError):
                continue
        return False

    def _show_accounts(self) -> None:
        accounts = credentials.load(self._accounts)
        for service in ("youtube", "soundcloud"):
            if accounts.get(service):
                self._model["accountStatus"].setdefault(service, {})["source"] = "cookies"
            else:
                self._model["accountStatus"][service] = {"source": "publicAccess"}
        self._call("openWindowsAccounts", {service: bool(accounts.get(service)) for service in ("youtube", "soundcloud")})

    def _import_cookies(self, service: str) -> None:
        if service not in {"youtube", "soundcloud"}:
            raise ValueError("Choose YouTube or SoundCloud.")
        import webview
        selected = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=("Cookie exports (*.txt)",))
        if selected:
            path = Path(selected[0])
            if path.stat().st_size > 5_000_000:
                raise ValueError("Choose a Netscape cookies.txt export for this service.")
            accounts = credentials.load(self._accounts)
            accounts[service] = credentials.filter_cookies(path.read_text(encoding="utf-8"), service)
            credentials.save(self._accounts, accounts)
            self._model["accountStatus"][service] = {"source": "cookies"}
            self._show_accounts()

    def _test_account(self, service: str) -> None:
        if service not in {"youtube", "soundcloud"}:
            raise ValueError("Choose YouTube or SoundCloud.")
        result = self._capture(["--account-check", service], timeout=65)
        response = json.loads(result.stdout) if result.returncode == 0 else dict(message="The account check could not finish.")
        allowed = {"status", "message", "checkedAt", "accountName", "plan", "planVerified"}
        account = self._model["accountStatus"].setdefault(service, {"source": "unknown"})
        account["verification"] = {key: value for key, value in response.items() if key in allowed}
        self._call("receiveNotice", dict(message=response["message"]))


def main() -> int:
    if sys.platform != "win32":
        raise RuntimeError("Build and run the Windows desktop host on Windows.")
    import webview
    support = Path(os.environ["LOCALAPPDATA"]) / "Playlist Sync"
    resources = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT / "app"))
    support.mkdir(parents=True, exist_ok=True)
    worker = Path(sys.executable).parent / "playlist-sync-worker.exe"
    with exclusive_lock(support / "profile.lock"):
        bridge = Bridge(support, resources, worker)
        # Inline only trusted packaged assets. No remote page receives native APIs.
        web = resources / "web"
        html = (web / "index.html").read_text(encoding="utf-8")
        html = html.replace('<link rel="stylesheet" href="styles.css">',
                            "<style>" + (web / "styles.css").read_text(encoding="utf-8") + "</style>")
        html = html.replace('<script src="app.js"></script>',
                            "<script>" + (web / "app.js").read_text(encoding="utf-8") + "</script>")
        window = webview.create_window("Playlist Sync", html=html, js_api=bridge, width=1180, height=800,
                                       min_size=(860, 600), background_color="#101114")
        bridge._window = window
        def closing() -> bool:
            if bridge._model["run"]["active"] or bridge._audio_busy:
                (bridge._audio_stop if bridge._audio_busy and bridge._audio_stop else bridge._stop).touch()
                bridge._call("receiveNotice", dict(message="Stopping safely. Close the window again after this track finishes."))
                return False
            return True
        window.events.closing += closing
        webview.start(gui="edgechromium", storage_path=str(support / "webview"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,
                "Playlist Sync could not open. Check that the full ZIP was extracted, that another copy is not running, "
                "and that Microsoft Edge WebView2 Runtime is installed. No runtime is installed automatically.\n\n" + str(error),
                "Playlist Sync", 0x10)
        else:
            raise
