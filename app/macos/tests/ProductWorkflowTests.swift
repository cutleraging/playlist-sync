// Appended to the actual controller by test-product-workflow.sh. All settings,
// account state, downloads and archives are isolated from the user's profile.
extension AppDelegate {
    static func runProductWorkflowTests() throws {
        let manager = FileManager.default
        let environment = ProcessInfo.processInfo.environment
        let root = URL(fileURLWithPath: environment["PRODUCT_TEST_ROOT"]!)
        let controller = AppDelegate()
        let library = root.appendingPathComponent("music", isDirectory: true)
        try manager.createDirectory(at: library, withIntermediateDirectories: true)
        controller.model.libraryPath = library.path
        let runtime = URL(fileURLWithPath: environment["PRODUCT_RUNTIME"]!)
        controller.pythonPath = runtime.appendingPathComponent("bin/python3").path
        controller.ffmpegPath = runtime.appendingPathComponent("bin/ffmpeg").path
        controller.quickJSPath = runtime.appendingPathComponent("bin/qjs").path
        controller.ytDlpPath = environment["PRODUCT_DOWNLOADER"]!
        controller.prepareSupportFolders()
        let oldPreferences = try JSONDecoder().decode(SyncPreferences.self,from:Data(#"{"parallelDownloads":3,"audioProfile":"balanced","targetLoudness":-16}"#.utf8))
        guard oldPreferences.payload["cleanSongNames"] as? Bool == true else { throw NSError(domain:"DefaultCleanup",code:1) }
        controller.createWindow()
        controller.window.title = "Playlist Sync — Product QA"

        func expect(_ value: Bool, _ message: String) throws {
            if !value { throw NSError(domain: "ProductWorkflow", code: 1, userInfo: [NSLocalizedDescriptionKey: message]) }
            print("PASS: \(message)")
        }
        try expect(controller.detectService("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=share") == .spotify,
                   "native playlist validation accepts Spotify playlist links")
        try expect(controller.detectService("https://open.spotify.com/track/1111111111111111111111") == nil,
                   "native playlist validation rejects Spotify track links")
        try expect(controller.detectService("https://open.spotify.com.evil.test/playlist/37i9dQZF1DXcBWIGoYBM5M") == nil,
                   "native playlist validation rejects lookalike Spotify hosts")
        func waitFor(_ message: String, seconds: TimeInterval = 30, _ condition: () -> Bool) throws {
            let deadline = Date().addingTimeInterval(seconds)
            while !condition() && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.02)) }
            try expect(condition(), message)
        }
        func js(_ script: String) throws -> Any? {
            var finished = false
            var value: Any?
            var failure: Error?
            controller.webView.evaluateJavaScript(script) { result, error in value = result; failure = error; finished = true }
            try waitFor("WebKit interaction completed", seconds: 10) { finished }
            if let failure { throw failure }
            return value
        }
        try waitFor("native WebKit page loads", seconds: 15) { !controller.webView.isLoading }
        controller.publishState()
        try waitFor("initial native state reaches the page") { (try? js("Boolean(document.getElementById('showPreferences'))")) as? Bool == true }
        _ = try js("document.getElementById('showPreferences').click(); document.getElementById('parallel-downloads').value='2'; document.querySelector('.preferences-modal form').requestSubmit();")
        try waitFor("settings travel through the real native bridge and persist") { controller.model.preferences?.parallelDownloads == 2 }
        try expect(controller.model.preferences?.audioProfile == "loudness" && controller.model.preferences?.audioQCVersion == 1, "fresh settings default to EQ off with versioned audio QC")
        _ = try js("document.getElementById('showPreferences').click(); document.getElementById('parallel-downloads').value='24'; document.querySelector('.preferences-modal form').requestSubmit();")
        try waitFor("twenty-four workers persist through the native bridge") { controller.model.preferences?.parallelDownloads == 24 }
        try expect(try controller.processEnvironment(includeAuthentication:false)["APP_DOWNLOAD_WORKERS"] == "24", "twenty-four workers reach the native download environment")
        controller.savePreferences(["parallelDownloads":25,"audioProfile":"balanced","targetLoudness":-16])
        try expect(controller.model.preferences?.parallelDownloads == 24, "native settings reject more than twenty-four workers")
        _ = try js("document.getElementById('showPreferences').click(); document.getElementById('parallel-downloads').value='auto'; document.querySelector('.preferences-modal form').requestSubmit();")
        try waitFor("Auto mode persists through the native bridge") { controller.model.preferences?.autoParallelDownloads == true }
        try expect(try controller.processEnvironment(includeAuthentication:false)["APP_AUTO_DOWNLOAD_WORKERS"] == "1", "Auto reaches the native worker environment")
        _ = try js("document.getElementById('showPreferences').click(); document.getElementById('target-loudness').value='-10'; document.getElementById('peak-ceiling').value='-1.5'; document.querySelector('.preferences-modal form').requestSubmit();")
        try waitFor("club loudness and the ceiling save through the native bridge") {
            controller.model.preferences?.targetLoudness == -10 && controller.model.preferences?.peakCeiling == -1.5
        }
        let clubEnvironment = try controller.processEnvironment(includeAuthentication: false)
        try expect(clubEnvironment["APP_TARGET_LUFS"] == "-10" && clubEnvironment["APP_PEAK_CEILING_DBTP"] == "-1.5",
                   "club audio settings reach the native download worker")
        let autoRestored = try JSONDecoder().decode(PersistedState.self, from: JSONEncoder().encode(controller.model))
        try expect(autoRestored.preferences?.autoParallelDownloads == true, "Auto mode survives settings serialization")
        controller.savePreferences(["parallelDownloads": 2,"audioProfile":"balanced","targetLoudness":-16,"cleanSongNames":false,
                                    "downloadRetries":7,"concurrentFragments":2,"sleepInterval":0,"socketTimeout":45,"rateLimitKbps":512])
        let downloadEnvironment = try controller.processEnvironment(includeAuthentication:false)
        try expect(downloadEnvironment["APP_AUTO_DOWNLOAD_WORKERS"] == "0", "fixed mode disables adaptive worker changes")
        try expect(downloadEnvironment["NORMALIZE_TRACK_METADATA"] == "0" && downloadEnvironment["DOWNLOAD_RETRIES"] == "7" && downloadEnvironment["DOWNLOAD_RATE_LIMIT_KBPS"] == "512", "cleanup and downloader settings reach the native worker environment")
        controller.savePreferences(["parallelDownloads":2,"audioProfile":"balanced","targetLoudness":-16,"cleanSongNames":true,"sleepInterval":0])
        controller.savePreferences(["parallelDownloads":24,"autoParallelDownloads":true,"audioProfile":"balanced","targetLoudness":-16,"cleanSongNames":true,"sleepInterval":0])
        _ = try js("document.getElementById('addPlaylist').click(); document.getElementById('playlist-name').value='Test playlist'; document.getElementById('playlist-url-input').value='https://www.youtube.com/playlist?list=PLfixture\\nhttps://www.youtube.com/playlist?list=PLsecond'; document.querySelector('#modal-root form').requestSubmit();")
        try waitFor("saving the playlist starts one automatic run") { controller.model.playlists.count == 1 && controller.model.run.active }
        try waitFor("automatic sync reaches a terminal state", seconds: 60) { !controller.isLibraryBusy }
        try expect(controller.model.playlists[0].sources.count == 2, "multiple links save through the native bridge into one folder")
        let restoredSources = try JSONDecoder().decode(PersistedState.self, from: JSONEncoder().encode(controller.model))
        try expect(restoredSources.playlists[0].sources.count == 2, "multiple links survive settings reload")
        try expect((try js("document.querySelector('.library-playlist .playlist-title').textContent")) as? String == "Test playlist", "playlist banner uses the configured name")
        try expect((try js("document.querySelectorAll('[data-action=runAll], [data-action=runPlaylist]').length")) as? Int == 0, "manual Sync buttons are removed")
        _ = try js("document.getElementById('playlist-sort').value='service';document.getElementById('playlist-sort').dispatchEvent(new Event('change',{bubbles:true}))")
        try waitFor("playlist sort persists through the actual native bridge") { controller.model.playlistSort == "service" }
        try expect(controller.model.run.adaptiveDownloads == true && controller.model.run.downloadWorkers == 1,
                   "Auto backs off after the native fixture's connection timeout and reports the lower limit")
        controller.savePreferences(["parallelDownloads":2,"audioProfile":"balanced","targetLoudness":-16,"cleanSongNames":true,"sleepInterval":0])
        try expect(controller.model.run.downloaded == 2 && controller.model.run.failed == 1, "one source failure does not stop concurrent successful tracks")
        try expect(controller.model.run.audioResults?.count == 2, "measured audio results reach the native model")
        let firstPlaylistID = controller.model.playlists[0].id
        _ = try js("if(document.getElementById('library-playlist-\(firstPlaylistID)').getAttribute('aria-expanded')==='false')document.getElementById('library-playlist-\(firstPlaylistID)').click()")
        try waitFor("embedded cover artwork loads through the native cache", seconds: 20) { (try? js("[...document.querySelectorAll('.library-artwork img')].some(image => image.naturalWidth > 0)")) as? Bool == true }

        let reportedRun = try String(contentsOf: controller.latestRunPointer).trimmingCharacters(in:.whitespacesAndNewlines)
        let failureReport = try String(contentsOf: URL(fileURLWithPath:reportedRun).appendingPathComponent("error_log.txt"))
        try expect(failureReport.contains("Artist C - Morning [4K]") && failureReport.contains("trackend003"), "download failure reports keep the failed track's own title and source during parallel downloads")
        let callsDirectory = root.appendingPathComponent("calls")
        let calls = try manager.contentsOfDirectory(at: callsDirectory, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "json" }.compactMap { try JSONSerialization.jsonObject(with: Data(contentsOf: $0)) as? [String: Any] }
        let successful = calls.filter { $0["end"] != nil }
        let first = successful[0], second = successful[1]
        try expect(max(first["start"] as! Double, second["start"] as! Double) < min(first["end"] as! Double, second["end"] as! Double), "actual native runner downloads overlap")
        try manager.removeItem(at: root.appendingPathComponent("fail.flag"))
        controller.queueSync()
        try waitFor("retry starts") { controller.model.run.active }
        try waitFor("retry finishes", seconds: 60) { !controller.model.run.active }
        try expect(controller.model.run.status == "success" && controller.model.run.downloaded == 1 && controller.model.run.skipped == 0, "retry downloads only the unfinished source")
        let playlistFolder = library.appendingPathComponent("Test playlist")
        let tracks = try manager.contentsOfDirectory(at: playlistFolder, includingPropertiesForKeys: nil).filter { $0.pathExtension == "m4a" && !$0.lastPathComponent.hasPrefix(".") }
        try expect(tracks.count == 3, "all three accepted audio files are present")
        try expect(tracks.allSatisfy { !$0.lastPathComponent.contains("Official") && !$0.lastPathComponent.contains("track") && !$0.lastPathComponent.contains("Artist") }, "automatic cleanup removes upload clutter, artist prefixes and source IDs")
        try expect(Set(tracks.map { $0.lastPathComponent }).count == 3, "same-title downloads keep distinct collision-safe filenames")
        let qcPlaylistID = controller.model.playlists[0].id
        _ = try js("openAudioQC({playlistID:'\(qcPlaylistID)'},'catalog')")
        try waitFor("QC catalog arrives through the real native bridge", seconds: 30) { !controller.isLibraryBusy && ((try? js("document.querySelector('.audio-qc-modal')?.textContent.includes('Stored reports')")) as? Bool == true) }
        try expect((try js("document.querySelectorAll('.audio-qc-modal button').length")) as? Int == 4, "persistent QC catalog lists all three downloaded tracks")
        _ = try js("document.querySelector('.qc-report-row').click()")
        try waitFor("stored per-track QC arrives through native IPC", seconds: 30) { !controller.isLibraryBusy && ((try? js("document.querySelector('.audio-qc-modal')?.textContent.includes('constant gain')")) as? Bool == true) }
        try expect((try js("document.querySelector('.audio-qc-modal').textContent.includes('AAC')")) as? Bool == true, "QC details show the verified AAC format")
        _ = try js("document.querySelector('.qc-toolbar [data-action=closeModal]').click()")
        try waitFor("QC closes through its visible Close button") { (try? js("!document.querySelector('.audio-qc-modal')")) as? Bool == true }
        try expect(!manager.fileExists(atPath: playlistFolder.appendingPathComponent(".playlist-sync-originals").path), "new downloads create no permanent backups")
        let archive = controller.libraryArchiveDirectory.appendingPathComponent(controller.archiveFilename(for: controller.model.playlists[0]))
        let lines = try String(contentsOf: archive).split(separator: "\n")
        try expect(lines.count == 3 && Set(lines).count == 3, "accepted archive contains each source once")
        controller.model.run.message = "Your library is up to date."
        controller.processOutputLine("Failed downloads: 0")
        try expect(controller.model.run.message == "Your library is up to date.", "zero-failure summaries never create a false issue message")

        let stopEntries: [[String: Any]] = (1...4).map { index in
            ["id": "stoptrack0\(index)", "title": "Artist - Stop Song \(index) [Official Audio]", "ie_key": "Youtube",
             "webpage_url": "https://www.youtube.com/watch?v=stoptrack0\(index)"]
        }
        try JSONSerialization.data(withJSONObject: stopEntries).write(to: root.appendingPathComponent("entries.json"))
        controller.queueSync()
        try waitFor("two concurrent tracks become active") { controller.model.run.activeTracks?.count == 2 }
        controller.requestStop()
        try waitFor("Stop finishes", seconds: 60) { !controller.model.run.active }
        try expect(controller.model.run.status == "stopped" && controller.model.run.downloaded == 0, "Stop cancels in-flight transfers and admits no queued tracks")
        controller.queueSync()
        try waitFor("resume starts") { controller.model.run.active }
        try waitFor("resume completes", seconds: 60) { !controller.model.run.active }
        try expect(controller.model.run.status == "success" && controller.model.run.downloaded == 4 && controller.model.run.skipped == 0, "the next run downloads the remaining songs")
        // Exercise read-only inventory and a selected recovery through the real bridge.
        let snapshots = controller.libraryInventory["playlists"] as! [String: [String: Any]]
        let playlistID = controller.model.playlists[0].id
        let inventoryRows = snapshots[playlistID]!["tracks"] as! [[String: Any]]
        let firstCurrent = inventoryRows.first { $0["present"] as? Bool == true && $0["downloadState"] as? String == "downloaded" }!
        let deletedPath = library.appendingPathComponent(firstCurrent["localPath"] as! String)
        try manager.removeItem(at: deletedPath)
        let beforeArchive = try Data(contentsOf: archive)
        controller.startLibraryOperation(mode: "check", playlistIDs: [playlistID])
        try waitFor("read-only inventory check finishes", seconds: 30) { controller.libraryOperation == nil }
        let archiveAfterCheck = try Data(contentsOf: archive)
        try expect(!manager.fileExists(atPath: deletedPath.path) && archiveAfterCheck == beforeArchive, "update checks do not restore audio or alter archive history")
        let refreshed = controller.libraryInventory["playlists"] as! [String: [String: Any]]
        let missing = (refreshed[playlistID]!["tracks"] as! [[String: Any]]).first { $0["id"] as? String == firstCurrent["id"] as? String }!
        try expect(missing["downloadState"] as? String == "missing", "a missing known file is reported as missing despite its archive entry")
        controller.startLibraryOperation(mode: "download", tracks: [["playlistID": playlistID, "trackID": firstCurrent["id"] as! String]])
        try waitFor("selected track recovery finishes", seconds: 60) { !controller.isLibraryBusy }
        try expect(controller.model.run.downloaded == 1 && manager.fileExists(atPath: deletedPath.path), "selected download recovers only the missing track")
        let archivedAfterRecovery = try String(contentsOf: archive).split(whereSeparator: \.isNewline)
        try expect(Set(archivedAfterRecovery).count == archivedAfterRecovery.count, "scoped recovery preserves unique archive entries")
        let mixedEntries = stopEntries + [
            ["id": "mixedsong01", "title": "Artist - Mixed original", "ie_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=mixedsong01"],
            ["id": "mixedorig01", "title": "Artist - Reviewed original", "ie_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=mixedorig01"]]
        try JSONSerialization.data(withJSONObject: mixedEntries).write(to: root.appendingPathComponent("entries.json"))
        let mixedFields = ["playlist": "Test playlist", "youtube_id": "mixedorig01", "youtube_title": "Reviewed original", "youtube_url": "https://www.youtube.com/watch?v=mixedorig01", "replacement_url": "https://www.youtube.com/watch?v=reviewcand1", "replacement_service": "youtube", "approval": "PENDING"]
        controller.model.replacements = [Replacement(id: "mixed-review", kind: "youtube", title: "Reviewed original", playlist: "Test playlist", originalURL: mixedFields["youtube_url"]!, candidateURL: mixedFields["replacement_url"]!, candidateTitle: "Replacement song", candidateService: "YouTube", notes: "", status: "pending", reviewFile: "fixture", fields: mixedFields, headers: mixedFields.keys.sorted(), error: nil, selectedForSync: true)]
        controller.startLibraryOperation(mode: "sync", playlistIDs: [playlistID])
        try waitFor("combined original and approved-replacement job finishes", seconds: 90) { !controller.isLibraryBusy }
        try expect(controller.model.run.downloaded == 2 && controller.model.run.failed == 0, "Sync includes one missing original and one previously approved replacement")
        try expect(controller.model.replacements[0].status == "downloaded" && controller.model.replacements[0].selectedForSync == false, "successful replacements leave the approval queue")
        let mixedInventory = controller.libraryInventory["playlists"] as! [String: [String: Any]]
        let replacementRow = (mixedInventory[playlistID]!["tracks"] as! [[String: Any]]).first { $0["sourceID"] as? String == "mixedorig01" }!
        try expect(replacementRow["downloadState"] as? String == "downloaded" && replacementRow["replacement"] as? Bool == true, "approved local replacement satisfies its source song in the inventory")
        try expect(!manager.fileExists(atPath: callsDirectory.appendingPathComponent("mixedorig01.json").path), "the original is not downloaded when an approved replacement is queued")
        let missingReplacement = library.appendingPathComponent(replacementRow["localPath"] as! String)
        try manager.removeItem(at: missingReplacement)
        controller.startLibraryOperation(mode: "sync", playlistIDs: [playlistID])
        try waitFor("a missing previously downloaded replacement is recovered", seconds: 90) { !controller.isLibraryBusy }
        try expect(controller.model.run.downloaded == 1 && controller.model.run.failed == 0 && manager.fileExists(atPath: missingReplacement.path), "Sync recovers a missing approved replacement despite its historical archive entry")
        let replacementArchive = try String(contentsOf: controller.libraryArchiveDirectory.appendingPathComponent("desktop-replacements.txt")).split(whereSeparator: \.isNewline)
        try expect(replacementArchive.count == Set(replacementArchive).count, "replacement recovery preserves unique history entries")
        let settings = controller.supportDirectory.appendingPathComponent("settings.json")
        let savedSettings = try Data(contentsOf: settings)
        let savedArchive = try Data(contentsOf: archive)
        try manager.removeItem(at: settings)
        try manager.createDirectory(at: settings, withIntermediateDirectories: false)
        controller.savePreferences(["parallelDownloads": 4, "audioProfile": "balanced", "targetLoudness": -16])
        try expect(controller.model.preferences?.parallelDownloads == 2, "failed preference saves roll back instead of claiming success")
        let existingPlaylist = controller.model.playlists[0]
        let renameError = controller.applyPlaylistSave(id: existingPlaylist.id, name: "Renamed test", title: "Late hours", url: existingPlaylist.url, service: existingPlaylist.service)
        try expect(renameError != nil && controller.model.playlists[0].name == "Test playlist", "failed playlist saves restore the previous model")
        try expect(manager.fileExists(atPath: playlistFolder.path) && !manager.fileExists(atPath: library.appendingPathComponent("Renamed test").path), "failed settings writes restore the original music folder")
        try expect(try Data(contentsOf: archive) == savedArchive, "failed rename restores exact download archive contents")
        try manager.removeItem(at: settings)
        try savedSettings.write(to: settings, options: .atomic)
        controller.model.replacements = [Replacement(id: "scoped", kind: "youtube", title: "Scoped song", playlist: "Test playlist",
            originalURL: "https://www.youtube.com/watch?v=original", candidateURL: "https://www.youtube.com/watch?v=candidate",
            candidateTitle: "Candidate", candidateService: "youtube", notes: "", status: "pending", reviewFile: "fixture",
            fields: [:], headers: [], error: nil, selectedForSync: true)]
        controller.saveReplacementLink(["id":"scoped","url":"https://www.youtube.com/watch?v=abcdefghijk","title":"Known song"])
        try expect(controller.model.replacements[0].fields["replacement_url"] == "https://www.youtube.com/watch?v=abcdefghijk" && controller.model.replacements[0].selectedForSync == false, "manual link persists source fields without approving or downloading")
        controller.setReplacementApproval(id:"scoped",approved:true)
        let alternateLibrary = root.appendingPathComponent("alternate-music", isDirectory: true)
        try manager.createDirectory(at: alternateLibrary, withIntermediateDirectories: true)
        controller.selectLibrary(alternateLibrary)
        controller.collectReplacementCandidates()
        try expect(controller.model.replacements.isEmpty && controller.model.run.status == "ready", "a new library never inherits old approvals, reports or completion status")
        controller.selectLibrary(library)
        try expect(controller.model.replacements.first?.selectedForSync == true && controller.model.run.status == "success", "switching back restores that library's own decisions and run status")
        let restored = AppDelegate(); restored.loadState()
        try expect(restored.model.preferences?.parallelDownloads == 2 && restored.model.playlists.count == 1 && restored.model.playlistSort == "service", "settings, playlist sort and playlists survive a native reload")
        let qcFixture = root.appendingPathComponent("qc-fixture", isDirectory: true)
        for folder in [".playlist-sync-audio"] {
            for item in try manager.contentsOfDirectory(at: qcFixture.appendingPathComponent(folder), includingPropertiesForKeys: nil) {
                try manager.copyItem(at: item, to: playlistFolder.appendingPathComponent(folder).appendingPathComponent(item.lastPathComponent))
            }
        }
        let repairFile = playlistFolder.appendingPathComponent("Review fixture.m4a")
        try manager.copyItem(at: qcFixture.appendingPathComponent(repairFile.lastPathComponent), to: repairFile)
        let beforeRepair = try Data(contentsOf: repairFile)
        let qcReportID = try String(contentsOf: root.appendingPathComponent("qc-report-id.txt"))
        _ = try js("openAudioQC({playlistID:'\(playlistID)', reportID:'\(qcReportID)'}); true")
        try waitFor("native QC loads the timestamped click finding") { !controller.isLibraryBusy && ((try? js("document.querySelector('.audio-qc-modal')?.textContent.includes('Create repair preview')")) as? Bool == true) }
        _ = try js("[...document.querySelectorAll('.audio-qc-modal button')].find(b=>b.textContent==='Create repair preview').click()")
        try waitFor("native bridge delivers two playable matched-level preview files") {
            !controller.isLibraryBusy && ((try? js("document.querySelectorAll('.audio-qc-modal audio').length===2 && [...document.querySelectorAll('.audio-qc-modal audio')].every(a=>a.readyState>=1)")) as? Bool == true)
        }
        try expect(try Data(contentsOf: repairFile) == beforeRepair, "preview leaves current library audio unchanged")
        let previewConsole = try String(contentsOf: controller.libraryConsole!)
        try expect(!previewConsole.contains("data:audio/wav;base64"), "preview audio is excluded from the run log")
        _ = try js("[...document.querySelectorAll('.audio-qc-modal button')].find(b=>b.textContent==='Apply reviewed repair').click()")
        try waitFor("explicit Apply publishes the reviewed repair through native IPC") {
            !controller.isLibraryBusy && ((try? js("document.querySelector('.audio-qc-modal')?.textContent.includes('Reviewed repair applied')")) as? Bool == true)
        }
        try expect(try Data(contentsOf: repairFile) != beforeRepair, "reviewed Apply replaces only the selected fixture audio")
        try expect(try Data(contentsOf: archive) == savedArchive, "reviewed Apply does not change download history")
        controller.queueSync([playlistID])
        try expect(controller.isLibraryBusy, "fixture sync is active while saving playlist edits")
        controller.savePlaylist(["requestID": "rename-while-busy", "id": playlistID, "name": "Renamed during sync",
                                 "url": controller.model.playlists[0].sources.map(\.url).joined(separator: "\n")])
        controller.savePlaylist(["requestID": "add-while-busy", "name": "Added during sync",
                                 "url": "https://www.youtube.com/playlist?list=PLnew"])
        try expect(manager.fileExists(atPath: playlistFolder.path) && controller.model.playlists.contains { $0.name == "Added during sync" },
                   "adding saves immediately while a rename waits for the current files")
        try waitFor("background playlist edits and their queued sync finish", seconds: 90) { !controller.isLibraryBusy }
        try expect(controller.model.playlists.contains { $0.name == "Renamed during sync" }
                   && manager.fileExists(atPath: library.appendingPathComponent("Renamed during sync").path)
                   && !manager.fileExists(atPath: playlistFolder.path),
                   "the queued rename moves the completed playlist folder after the worker finishes")
        controller.window.orderOut(nil)
        print("PASS: native WebKit, settings, source validation, parallel sync, measured audio, clean names, archives, failure/retry and Stop/resume")
    }
}

@main
private enum ProductWorkflowMain {
    static func main() {
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.accessory)
        do { try AppDelegate.runProductWorkflowTests() }
        catch { fputs("\(error)\n", stderr); exit(1) }
    }
}
