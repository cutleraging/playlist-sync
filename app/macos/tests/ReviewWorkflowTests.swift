// Appended to PlaylistSyncApp.swift by test-review-workflow.sh so the harness
// can exercise the actual private app controller without adding a test API.
extension AppDelegate {
    static func runReviewWorkflowTests() throws {
        try runSyncStatusRegression()
        let controller = AppDelegate()
        let manager = FileManager.default
        let root = controller.supportDirectory
        let library = root.appendingPathComponent("music")
        try manager.createDirectory(at: library, withIntermediateDirectories: true)
        controller.model.libraryPath = library.path
        controller.pythonPath = ProcessInfo.processInfo.environment["REVIEW_PYTHON"]!
        controller.ytDlpPath = ProcessInfo.processInfo.environment["REVIEW_YTDLP"]!
        controller.prepareSupportFolders()
        controller.model.accounts = AccountSettings(soundcloud: ServiceAccount(source: .browser, browser: "chrome"), youtube: ServiceAccount(source: .browser, browser: "firefox"))
        let accountPayload = controller.statePayload()["accounts"] as? [String: Any]
        expect((accountPayload?["soundcloud"] as? [String: Any])?["source"] as? String == "browser", "native bridge publishes account status for the main window")
        let accountEnvironment = try controller.processEnvironment()
        expect(accountEnvironment["SOUNDCLOUD_COOKIE_BROWSER"] == "chrome" && accountEnvironment["YOUTUBE_COOKIE_BROWSER"] == "firefox", "native controller passes configured sessions to the runner")
        expect(AccountAuthentication.arguments(for: .soundcloud, environment: accountEnvironment) == ["--cookies-from-browser", "chrome"], "playlist access checks use the SoundCloud account")
        controller.processOutputLine("APP_AUDIO\t{\"extractor_key\":\"Soundcloud\",\"title\":\"Quality fixture\",\"acodec\":\"mp4a.40.2\",\"abr\":256,\"format_note\":\"Premium\",\"ext\":\"m4a\"}")
        expect(controller.model.run.soundcloudAudio?.last?.contains("AAC · 256 kbps · Premium stream") == true, "real output parser publishes the selected SoundCloud quality")
        let qualityPayload = controller.statePayload()["run"] as? [String: Any]
        expect(qualityPayload?["soundcloudAudio"] as? [String] == controller.model.run.soundcloudAudio, "native-to-web payload includes the selected SoundCloud quality")
        RunLoop.current.run(until: Date().addingTimeInterval(0.35))
        let qualityReload = AppDelegate()
        qualityReload.loadState()
        expect(qualityReload.model.run.soundcloudAudio == controller.model.run.soundcloudAudio, "selected SoundCloud source quality survives a reload")
        controller.model.run.soundcloudAudio = nil
        expect(AccountAuthentication.arguments(for: .youtube, environment: accountEnvironment) == ["--cookies-from-browser", "firefox"], "playlist access checks use the YouTube account")
        let run = controller.libraryLogDirectory.appendingPathComponent("runs/fixture")
        try manager.createDirectory(at: run, withIntermediateDirectories: true)
        try (run.path + "\n").write(to: controller.libraryLogDirectory.appendingPathComponent("runs/latest_run.txt"), atomically: true, encoding: .utf8)
        let drmHeaders = ["approval", "playlist", "soundcloud_id", "soundcloud_title", "soundcloud_url", "soundcloud_duration_seconds", "youtube_url", "youtube_title"]
        let originals = ["unresolved", "decline", "download"]
        let rows = originals.map { name in
            ["approval": "PENDING", "playlist": "Review fixture", "soundcloud_id": name,
             "soundcloud_title": "Track \"\(name)\"", "soundcloud_url": "https://soundcloud.com/fixture/\(name)",
             "soundcloud_duration_seconds": "0.2", "youtube_url": name == "unresolved" ? "" : "https://www.youtube.com/watch?v=\(name == "decline" ? "decline0000" : "download000")",
             "youtube_title": "Candidate \(name)"]
        }
        let drmFile = run.appendingPathComponent("drm_replacements.tsv")
        try controller.writeTSV(headers: drmHeaders, rows: rows, to: drmFile)
        let ytHeaders = ["approval", "playlist", "youtube_url", "youtube_title", "replacement_url", "replacement_title", "replacement_service"]
        try controller.writeTSV(headers: ytHeaders, rows: [[
            "approval": "PENDING", "playlist": "Review fixture", "youtube_url": "https://www.youtube.com/watch?v=original000",
            "youtube_title": "YouTube original", "replacement_url": "https://www.youtube.com/watch?v=failure0000",
            "replacement_title": "Retry candidate", "replacement_service": "youtube"
        ]], to: run.appendingPathComponent("youtube_replacements.tsv"))
        controller.collectReplacementCandidates()
        expect(controller.model.replacements.count == 4, "both queues import, including a track with no candidate")
        controller.collectReplacementCandidates()
        expect(controller.model.replacements.count == 4, "reloading a queue does not duplicate rows")
        expect(controller.model.replacements.allSatisfy { $0.status == "pending" }, "import never approves candidates")
        expect(!manager.fileExists(atPath: callsPath), "import does not invoke the downloader")

        controller.syncApprovedReplacements()
        expect(!controller.model.run.active && !manager.fileExists(atPath: callsPath), "syncing with no approvals starts no download")
        let unresolved = controller.model.replacements.first { $0.candidateURL.isEmpty }!
        controller.setReplacementApproval(id: unresolved.id, approved: true)
        expect(controller.model.replacements.first { $0.id == unresolved.id }?.selectedForSync != true, "a missing candidate cannot be checked")
        controller.setAllReplacementApprovals(approved: true)
        expect(controller.model.replacements.filter { $0.selectedForSync == true }.count == 3, "Select all checks every available candidate and skips the missing link")
        expect(!manager.fileExists(atPath: callsPath), "Select all saves approvals without starting a download")
        controller.setAllReplacementApprovals(approved: false)
        expect(controller.model.replacements.allSatisfy { $0.selectedForSync != true }, "clearing Select all unchecks all available candidates")
        var invalid = controller.model.replacements.first { !$0.candidateURL.isEmpty }!
        invalid.id = "invalid-link"
        invalid.candidateURL = "javascript:alert(1)"
        controller.model.replacements.append(invalid)
        controller.setAllReplacementApprovals(approved: true)
        expect(controller.model.replacements.first { $0.id == invalid.id }?.selectedForSync != true, "Select all excludes invalid replacement links")
        controller.setAllReplacementApprovals(approved: false)
        controller.model.replacements.removeAll { $0.id == invalid.id }
        let declined = controller.model.replacements.first { $0.title.contains("decline") }!
        controller.setReplacementApproval(id: declined.id, approved: true)
        controller.setReplacementApproval(id: declined.id, approved: false)
        expect(controller.model.replacements.first { $0.id == declined.id }?.selectedForSync == false, "an approval can be unchecked")
        controller.declineReplacement(id: declined.id)
        expect(status(controller, declined.id) == "rejected" && !manager.fileExists(atPath: callsPath), "decline persists without downloading")

        let approved = controller.model.replacements.first { $0.title.contains("download") }!
        let retry = controller.model.replacements.first { $0.kind == "youtube" }!
        controller.setAllReplacementApprovals(approved: true)
        controller.setReplacementApproval(id: approved.id, approved: false)
        expect(controller.model.replacements.filter { $0.selectedForSync == true }.map { $0.id } == [retry.id], "individual songs can be unchecked after Select all")
        controller.setReplacementApproval(id: approved.id, approved: true)
        expect(!manager.fileExists(atPath: callsPath), "checking multiple approvals does not start any download")
        let checkedReload = AppDelegate()
        checkedReload.loadState()
        expect(checkedReload.model.replacements.filter { $0.selectedForSync == true }.count == 2, "checkbox approvals survive a reload")
        controller.syncApprovedReplacements()
        controller.setAllReplacementApprovals(approved: false)
        expect(controller.model.replacements.first { $0.id == approved.id }?.selectedForSync == true, "Select all cannot change approvals during a run")
        controller.setReplacementApproval(id: approved.id, approved: false)
        controller.declineReplacement(id: approved.id)
        waitForRun(controller)
        expect(status(controller, approved.id) == "downloaded", "a failed YouTube candidate does not stop the approved SoundCloud replacement")
        expect(status(controller, retry.id) == "failed", "failed batch items stay retryable")
        expect(controller.model.run.downloaded == 1 && controller.model.run.failed == 1, "batch totals retain successes and failures across both wrappers")
        expect(controller.model.run.progress == 100 && controller.model.run.finishedPlaylists == 1, "batch completion counts a shared playlist once")
        expect(controller.model.replacements.first { $0.id == retry.id }?.selectedForSync == true, "failed items keep their saved approval")
        expect(controller.model.replacements.first { $0.id == approved.id }?.selectedForSync == false, "successful items leave the checked queue")
        controller.setAllReplacementApprovals(approved: true)
        expect(controller.model.replacements.filter { $0.selectedForSync == true }.map { $0.id } == [retry.id], "Select all excludes completed and declined songs while retaining retryable failures")
        try expect(try String(contentsOf: drmFile, encoding: .utf8).contains("PENDING"), "batch approval preserves the discovery file")
        let stagedFiles = (manager.enumerator(at: root.appendingPathComponent("reviews"), includingPropertiesForKeys: nil)?.allObjects as? [URL] ?? []).filter { $0.lastPathComponent == "review.tsv" }
        expect(stagedFiles.count == 2, "a mixed batch stages exactly the two checked candidates")
        let authenticatedCalls = try String(contentsOfFile: callsPath, encoding: .utf8)
        expect(authenticatedCalls.contains("--cookies-from-browser") && authenticatedCalls.contains("firefox"), "replacement validation and downloads receive the configured YouTube session")
        for file in stagedFiles {
            let stagedRows = controller.parseTSV(try String(contentsOf: file, encoding: .utf8))
            expect(stagedRows.count == 2 && stagedRows[1][0] == "APPROVED", "each wrapper receives only its checked row")
        }
        try Data().write(to: URL(fileURLWithPath: ProcessInfo.processInfo.environment["REVIEW_RELEASE"]!))
        controller.syncApprovedReplacements()
        waitForRun(controller)
        expect(status(controller, retry.id) == "downloaded" && controller.model.run.downloaded == 1 && controller.model.run.failed == 0, "Sync approved retries only the remaining checked failure")
        let restored = AppDelegate()
        restored.loadState()
        expect(status(restored, declined.id) == "rejected" && status(restored, approved.id) == "downloaded", "review decisions survive a reload")
        let callsBefore = try String(contentsOfFile: callsPath, encoding: .utf8)
        controller.syncApprovedReplacements()
        try expect(try String(contentsOfFile: callsPath, encoding: .utf8) == callsBefore, "completed and declined items are never downloaded again by an empty batch")

        for (id, title) in [("stopfirst00", "First stop song"), ("stoplast000", "Last stop song")] {
            var candidate = approved
            candidate.id = id
            candidate.title = title
            candidate.playlist = "Stop fixture"
            candidate.status = "pending"
            candidate.selectedForSync = true
            candidate.candidateURL = "https://www.youtube.com/watch?v=\(id)"
            candidate.fields["youtube_url"] = candidate.candidateURL
            candidate.fields["playlist"] = candidate.playlist
            candidate.fields["soundcloud_title"] = title
            controller.model.replacements.append(candidate)
        }
        controller.syncApprovedReplacements()
        controller.requestStop()
        waitForRun(controller)
        expect(controller.model.run.status == "stopped" && controller.model.run.downloaded == 0, "Stop cancels the active approved song before ending the batch")
        expect(controller.model.run.playlistStatuses?["Stop fixture"] == "stopped", "a partially finished playlist is marked stopped")
        expect(status(controller, "stoplast000") == "pending" && controller.model.replacements.first { $0.id == "stoplast000" }?.selectedForSync == true, "Stop preserves the unstarted checked song")
        controller.syncApprovedReplacements()
        waitForRun(controller)
        expect(status(controller, "stoplast000") == "downloaded" && controller.model.run.downloaded == 2, "a later batch syncs both remaining approved songs")
        let summary = root.appendingPathComponent("false-success.txt")
        controller.activeReplacementDirectory = root
        controller.replacementSummaryURL = summary
        for body in ["approved_rows=0\nsuccessful_downloads=0\nfailures=0\ndry_run=false\n", "approved_rows=1\nsuccessful_downloads=1\nfailures=0\ndry_run=true\n"] {
            try body.write(to: summary, atomically: true, encoding: .utf8)
            expect(!controller.replacementDownloadSucceeded(terminationStatus: 0), "exit zero alone cannot report a completed replacement")
        }
        print("PASS: native review workflow completed with isolated fixture audio and no network")
    }

    private static func runSyncStatusRegression() throws {
        let controller = AppDelegate()
        controller.model.run = RunState(active: true, status: "running", message: "Fixture")
        controller.model.run.playlistStatuses = ["Jazz": "waiting"]
        controller.applyRunnerEvent(["event": "playlistStart", "playlist": "Jazz", "total": 1])
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/false")
        try process.run()
        process.waitUntilExit()
        controller.processFinished(process, isReplacement: false, candidate: nil)
        expect(controller.model.run.playlistStatuses?["Jazz"] != "syncing", "a finished run cannot leave a source playlist syncing")

        controller.model.run = RunState(active: true, status: "running", message: "Fixture")
        controller.model.run.playlistStatuses = ["Jazz": "waiting"]
        controller.applyRunnerEvent(["event": "playlistStart", "playlist": "Jazz", "total": 1])
        controller.applyRunnerEvent(["event": "playlistFinished", "playlist": "Jazz"])
        controller.applyRunnerEvent(["event": "trackFinished", "playlist": "Jazz", "title": "Song", "trackKey": "one", "status": "skipped", "index": 1, "total": 1])
        let success = Process()
        success.executableURL = URL(fileURLWithPath: "/usr/bin/true")
        try success.run()
        success.waitUntilExit()
        controller.processFinished(success, isReplacement: false, candidate: nil)
        expect(controller.model.run.playlistStatuses?["Jazz"] == "complete", "late track outcomes cannot leave a completed playlist syncing")
    }

    private static var callsPath: String { ProcessInfo.processInfo.environment["REVIEW_CALLS"]! }
    private static func status(_ controller: AppDelegate, _ id: String) -> String? {
        controller.model.replacements.first { $0.id == id }?.status
    }
    private static func waitForRun(_ controller: AppDelegate) {
        let deadline = Date().addingTimeInterval(20)
        while controller.model.run.active && Date() < deadline {
            RunLoop.current.run(until: Date().addingTimeInterval(0.02))
        }
        expect(!controller.model.run.active, "replacement run reaches a terminal state")
        if controller.model.run.failed > 0 { print("Fixture failure: \(controller.model.run.issues ?? [])") }
    }
    private static func expect(_ condition: @autoclosure () throws -> Bool, _ message: String) rethrows {
        guard try condition() else { fputs("FAIL: \(message)\n", stderr); exit(1) }
        print("PASS: \(message)")
    }
}

@main
private enum ReviewWorkflowTests {
    static func main() throws { try AppDelegate.runReviewWorkflowTests() }
}
