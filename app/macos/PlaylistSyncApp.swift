import AppKit
import CryptoKit
import Foundation
import WebKit

// The page can request only artwork registered from its library inventory.
// Credentials never enter the WebKit process or artwork requests.
private final class LibraryArtworkHandler: NSObject, WKURLSchemeHandler {
    var sources: [String: URL] = [:]
    var cacheDirectory: URL?
    private var active: [ObjectIdentifier: URLSessionDataTask] = [:]
    private var stopped = Set<ObjectIdentifier>()
    private let session = URLSession(configuration: .ephemeral)

    func webView(_ webView: WKWebView, start urlSchemeTask: WKURLSchemeTask) {
        let key = ObjectIdentifier(urlSchemeTask as AnyObject)
        let token = urlSchemeTask.request.url?.lastPathComponent ?? ""
        guard token.count == 64, let source = sources[token], let directory = cacheDirectory else {
            urlSchemeTask.didFailWithError(NSError(domain: "Artwork", code: 404)); return
        }
        let cache = directory.appendingPathComponent(token + ".png")
        func finish(_ data: Data?) {
            guard self.stopped.remove(key) == nil else { return }
            self.active.removeValue(forKey: key)
            guard let data, data.count < 8 * 1024 * 1024, let image = NSImage(data: data) else {
                urlSchemeTask.didFailWithError(NSError(domain: "Artwork", code: 404)); return
            }
            let thumbnail = NSImage(size: NSSize(width: 96, height: 96))
            thumbnail.lockFocus()
            image.draw(in: NSRect(x: 0, y: 0, width: 96, height: 96))
            thumbnail.unlockFocus()
            guard let tiff = thumbnail.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
                  let png = bitmap.representation(using: .png, properties: [:]) else {
                urlSchemeTask.didFailWithError(NSError(domain: "Artwork", code: 404)); return
            }
            try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try? png.write(to: cache, options: .atomic)
            urlSchemeTask.didReceive(URLResponse(url: urlSchemeTask.request.url!, mimeType: "image/png", expectedContentLength: png.count, textEncodingName: nil))
            urlSchemeTask.didReceive(png); urlSchemeTask.didFinish()
        }
        if let data = try? Data(contentsOf: cache) { finish(data); return }
        if source.isFileURL { finish(try? Data(contentsOf: source)); return }
        var request = URLRequest(url: source)
        request.timeoutInterval = 12
        request.httpShouldHandleCookies = false
        let task = session.dataTask(with: request) { data, response, _ in
            let valid = (response as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
            DispatchQueue.main.async { finish(valid ? data : nil) }
        }
        active[key] = task; task.resume()
    }

    func webView(_ webView: WKWebView, stop urlSchemeTask: WKURLSchemeTask) {
        let key = ObjectIdentifier(urlSchemeTask as AnyObject)
        stopped.insert(key); active.removeValue(forKey: key)?.cancel()
    }
}

private enum SourceService: String, Codable, CaseIterable {
    case soundcloud = "SoundCloud"
    case youtube = "YouTube"
    case youtubeMusic = "YouTube Music"
    case spotify = "Spotify"

    var configValue: String {
        switch self {
        case .soundcloud: return "soundcloud"
        case .youtube: return "youtube"
        case .youtubeMusic: return "youtube-music"
        case .spotify: return "spotify"
        }
    }

    var runnerFilter: String {
        self == .spotify ? "spotify" : self == .soundcloud ? "soundcloud" : "youtube-music"
    }

    var archiveService: String {
        self == .spotify ? "spotify" : self == .soundcloud ? "soundcloud" : "youtube music"
    }
}

private struct PlaylistSource: Codable, Equatable {
    var url: String
    var service: SourceService
}

private struct SourcePlaylist: Codable, Identifiable, Equatable {
    var id: String
    var name: String
    var title: String?
    var url: String
    var service: SourceService
    var addedAt: String? = nil
    var additionalSources: [PlaylistSource]? = nil
    var sources: [PlaylistSource] { [PlaylistSource(url: url, service: service)] + (additionalSources ?? []) }
    var sourcePayload: [[String: String]] { sources.map { ["url": $0.url, "service": $0.service.rawValue] } }
}

private struct Replacement: Codable, Identifiable {
    var id: String
    var kind: String
    var title: String
    var playlist: String
    var originalURL: String
    var candidateURL: String
    var candidateTitle: String
    var candidateService: String
    var notes: String
    var status: String
    var reviewFile: String
    var fields: [String: String]
    var headers: [String]
    var error: String?
    var selectedForSync: Bool? = nil

    var canBeApproved: Bool {
        guard ["pending", "failed"].contains(status), ["drm", "youtube"].contains(kind),
              let url = URL(string: candidateURL), ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
              url.host?.isEmpty == false else { return false }
        return true
    }
}

private struct ActiveDownload: Codable {
    var id: String
    var title: String
    var playlist: String
    var progress: Double = 0
    var phase: String? = nil
    var waveform: [Double]? = nil
}

private struct SyncPreferences: Codable {
    var parallelDownloads = 3
    var autoParallelDownloads: Bool? = nil
    var audioProfile = "loudness"
    var audioQCVersion: Int? = nil
    var targetLoudness: Int? = nil
    var peakCeiling: Double? = nil
    var audioSettingsVersion: Int? = nil
    var cleanSongNames: Bool? = nil
    var downloadRetries: Int? = nil
    var concurrentFragments: Int? = nil
    var sleepInterval: Int? = nil
    var socketTimeout: Int? = nil
    var rateLimitKbps: Int? = nil

    var payload: [String: Any] {
        ["parallelDownloads": parallelDownloads, "autoParallelDownloads": autoParallelDownloads ?? false,
         "audioProfile": audioProfile, "targetLoudness": targetLoudness ?? -10, "peakCeiling": peakCeiling ?? -2.0, "audioQCVersion": audioQCVersion ?? 1,
         "cleanSongNames": cleanSongNames ?? true, "downloadRetries": downloadRetries ?? 5,
         "concurrentFragments": concurrentFragments ?? 1, "sleepInterval": sleepInterval ?? 2,
         "socketTimeout": socketTimeout ?? 30, "rateLimitKbps": rateLimitKbps ?? 0]
    }
}

private struct RunState: Codable {
    var active = false
    var status = "ready"
    var message = ""
    var currentPlaylist = ""
    var currentTrack = ""
    var progressKnown = false
    var progress = 0.0
    var downloaded = 0
    var skipped = 0
    var failed = 0
    var finishedPlaylists = 0
    var totalPlaylists = 0
    var issues: [String]? = nil
    var playlistStatuses: [String: String]? = nil
    var soundcloudAudio: [String]? = nil
    var activeTracks: [ActiveDownload]? = nil
    var audioResults: [[String: String]]? = nil
    var downloadWorkers: Int? = nil
    var maxDownloadWorkers: Int? = nil
    var audioProcessingSlots: Int? = nil
    var adaptiveDownloads: Bool? = nil

    mutating func finishPlaylistStatuses() {
        for (name, value) in playlistStatuses ?? [:] {
            if value == "waiting" { playlistStatuses?[name] = "not started" }
            else if value == "syncing" {
                playlistStatuses?[name] = status == "stopped" ? "stopped" : status == "success" ? "complete" : "needs attention"
            }
        }
    }
}

private struct PersistedState: Codable {
    var libraryPath: String?
    var playlists: [SourcePlaylist] = []
    var replacements: [Replacement] = []
    var run = RunState()
    var accounts: AccountSettings? = nil
    var preferences: SyncPreferences? = nil
    var libraryReviews: [String: [Replacement]]? = nil
    var libraryRuns: [String: RunState]? = nil
    var libraryStateVersion: Int? = 1
    var legacyLogLibraryID: String? = nil
    var playlistSort: String? = nil
}

@main
private struct PlaylistSyncMain {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
    }
}

private final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, NSWindowDelegate, WKNavigationDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var model = PersistedState()
    private var activeProcess: Process?
    private var activePipe: Pipe?
    private var outputBuffer = ""
    private var stopFile: URL?
    private var replacementSummaryURL: URL?
    private var activeReplacementDirectory: URL?
    private var activeReplacementArchive: URL?
    private var replacementQueue: [Replacement] = []
    private var replacementBatchTotal = 0
    private var runMetrics = RunMetrics()
    private var currentTrackIndex = 0
    private var currentTrackTotal = 0
    private var pythonPath = ""
    private var ytDlpPath = ""
    private var ffmpegPath = ""
    private var quickJSPath = ""
    private var dependencyIssues: [String] = []
    private var statePublicationScheduled = false
    private var pendingStateSave: DispatchWorkItem?
    private var audioMigrationNotice = false
    private var libraryInventory: [String: Any] = ["playlists": [:]]
    private var libraryCheck: [String: Any] = ["active": false]
    private var libraryOperation: String?
    private var pendingSyncIDs = Set<String>()
    private var priorityTracks: [[String: String]] = []
    private var pendingPlaylistEdits: [String: (name: String, url: String, service: SourceService, sources: [PlaylistSource])] = [:]
    private var quitAfterStop = false
    private var audioQCRequestID: String?
    private var activeAudioQCRequestID: String?
    private var audioQCResult: [String: Any]?
    private var libraryJob: [String: Any]?
    private var libraryConsole: URL?
    private var libraryTaskDirectory: URL?
    private let artworkHandler = LibraryArtworkHandler()
    private var isLibraryBusy: Bool { model.run.active || libraryOperation != nil }
    private let appName = "Playlist Sync"

    private var supportDirectory: URL {
        let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return root.appendingPathComponent(appName, isDirectory: true)
    }

    private var libraryURL: URL? {
        model.libraryPath.map { URL(fileURLWithPath: $0, isDirectory: true) }
    }

    private var libraryStateDirectory: URL? {
        guard let libraryURL else { return nil }
        let path = libraryURL.standardizedFileURL.resolvingSymlinksInPath().path
        let digest = SHA256.hash(data: Data(path.utf8))
            .map { String(format: "%02x", $0) }
            .joined()
        return supportDirectory
            .appendingPathComponent("libraries", isDirectory: true)
            .appendingPathComponent(digest, isDirectory: true)
    }

    private var libraryArchiveDirectory: URL {
        (libraryStateDirectory ?? supportDirectory)
            .appendingPathComponent(".playlist-archives", isDirectory: true)
    }

    private var libraryLogDirectory: URL {
        (libraryStateDirectory ?? supportDirectory).appendingPathComponent("logs", isDirectory: true)
    }

    private var latestRunPointer: URL {
        let current = libraryLogDirectory.appendingPathComponent("runs/latest_run.txt")
        if FileManager.default.fileExists(atPath: current.path) { return current }
        if model.legacyLogLibraryID != nil && model.legacyLogLibraryID == libraryStateDirectory?.lastPathComponent {
            return supportDirectory.appendingPathComponent("logs/runs/latest_run.txt")
        }
        return current
    }

    private var codeDirectory: URL {
        Bundle.main.resourceURL!.appendingPathComponent("code", isDirectory: true)
    }

    private var bundledRuntimeDirectory: URL {
        Bundle.main.resourceURL!.appendingPathComponent("runtime", isDirectory: true)
    }

    private var bundledPythonHome: String? {
        let bundledBin = bundledRuntimeDirectory.appendingPathComponent("bin", isDirectory: true).path + "/"
        guard pythonPath.hasPrefix(bundledBin) else { return nil }
        return bundledRuntimeDirectory.appendingPathComponent("Python.framework/Versions/Current", isDirectory: true).path
    }

    private var isReadyToSync: Bool {
        dependencyIssues.isEmpty && libraryURL != nil
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        loadState()
        prepareSupportFolders()
        AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
        try? FileManager.default.removeItem(at: supportDirectory.appendingPathComponent("account-checks", isDirectory: true))
        collectReplacementCandidates()
        resolveDependencies()
        reloadLibraryInventory()
        createWindow()
        publishState()
        if audioMigrationNotice { notice(message: "Audio settings updated. Review the loudness target and true-peak ceiling for future downloads.") }
        NSApp.activate(ignoringOtherApps: true)
        queueSync()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard isLibraryBusy else { return true }
        confirmStop(quitting: true)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if isLibraryBusy {
            confirmStop(quitting: true)
            return .terminateCancel
        }
        return .terminateNow
    }

    private func confirmStop(quitting: Bool = false) {
        guard isLibraryBusy, !quitAfterStop else { return }
        let alert = NSAlert()
        alert.messageText = quitting ? "Stop and close Playlist Sync?" : "Stop the current work?"
        alert.informativeText = "Completed music stays in your library. Incomplete downloads from this run are discarded."
        alert.addButton(withTitle: "Keep working")
        alert.addButton(withTitle: quitting ? "Stop and close" : "Stop")
        guard alert.runModal() == .alertSecondButtonReturn else { return }
        quitAfterStop = quitting
        if isLibraryBusy { requestStop() }
        else if quitting { DispatchQueue.main.async { NSApp.terminate(nil) } }
    }

    private func queueSync(_ ids: [String]? = nil) {
        pendingSyncIDs.formUnion(ids ?? model.playlists.map(\.id))
        advanceLibraryQueue()
    }

    private func updateActivePriorities() {
        guard let directory = libraryTaskDirectory, let ids = libraryJob?["playlistIDs"] as? [String],
              let snapshots = libraryInventory["playlists"] as? [String: [String: Any]] else { return }
        var byPlaylist: [String: [String]] = [:]
        for item in priorityTracks {
            guard let id = item["playlistID"], ids.contains(id),
                  let playlist = model.playlists.first(where: { $0.id == id }),
                  let rows = snapshots[id]?["tracks"] as? [[String: Any]],
                  let row = rows.first(where: { $0["id"] as? String == item["trackID"] }),
                  let sources = row["prioritySourceIDs"] as? [String] else { continue }
            byPlaylist[playlist.name, default: []].append(contentsOf: sources)
        }
        do {
            try JSONSerialization.data(withJSONObject: byPlaylist)
                .write(to: directory.appendingPathComponent("priority.json"), options: .atomic)
        } catch {
            notice(error: "Could not reprioritize the active queue. Selected songs will be checked after this run.")
        }
    }

    private func advanceLibraryQueue() {
        guard !isLibraryBusy else { return }
        let edits = pendingPlaylistEdits
        pendingPlaylistEdits.removeAll()
        for (id, edit) in edits {
            guard model.playlists.contains(where: { $0.id == id }) else { continue }
            if let error = applyPlaylistSave(id: id, name: edit.name, title: edit.name,
                                             url: edit.url, service: edit.service, additionalSources: edit.sources) {
                notice(error: error)
                pendingSyncIDs.remove(id)
            }
        }
        if quitAfterStop { NSApp.terminate(nil); return }
        guard isReadyToSync else { return }
        if !priorityTracks.isEmpty {
            let snapshots = libraryInventory["playlists"] as? [String: [String: Any]] ?? [:]
            let tracks = priorityTracks.filter { item in
                guard let id = item["playlistID"], let rows = snapshots[id]?["tracks"] as? [[String: Any]] else { return false }
                return rows.contains { $0["id"] as? String == item["trackID"] && $0["downloadState"] as? String != "downloaded" }
            }
            priorityTracks.removeAll()
            if !tracks.isEmpty {
                startLibraryOperation(mode: "download", tracks: tracks)
                if isLibraryBusy { return }
            }
        }
        let ids = model.playlists.map(\.id).filter { pendingSyncIDs.contains($0) }
        pendingSyncIDs.removeAll()
        if !ids.isEmpty { startLibraryOperation(mode: "sync", playlistIDs: ids) }
    }

    private func createWindow() {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(self, name: "bridge")
        configuration.setURLSchemeHandler(artworkHandler, forURLScheme: "playlist-artwork")
        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.setValue(false, forKey: "drawsBackground")
        webView.navigationDelegate = self

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1000, height: 790),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = appName
        window.minSize = NSSize(width: 720, height: 600)
        window.center()
        window.contentView = webView
        window.delegate = self

        let webRoot = Bundle.main.resourceURL!.appendingPathComponent("web", isDirectory: true)
        let index = webRoot.appendingPathComponent("index.html")
        webView.loadFileURL(index, allowingReadAccessTo: webRoot)
        buildMenu()
        window.makeKeyAndOrderFront(nil)
    }

    private func buildMenu() {
        let menu = NSMenu()
        let appMenuItem = NSMenuItem()
        menu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Playlist Sync", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Quit Playlist Sync", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        let fileItem = NSMenuItem()
        menu.addItem(fileItem)
        let fileMenu = NSMenu(title: "File")
        fileMenu.addItem(withTitle: "Choose Music Folder…", action: #selector(chooseLibraryFromMenu), keyEquivalent: "o")
        fileItem.submenu = fileMenu
        let editItem = NSMenuItem()
        menu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        NSApp.mainMenu = menu
    }

    @objc private func chooseLibraryFromMenu() { chooseLibrary() }

    private var accountRuntimeDirectory: URL { supportDirectory.appendingPathComponent("account-runtime", isDirectory: true) }

    @objc private func showAccounts() {
        guard !isLibraryBusy else {
            notice(error: "Wait for the current playlist check or sync to finish before changing accounts.")
            return
        }
        let editor = AccountSettingsEditor(settings: model.accounts ?? AccountSettings(), secrets: KeychainAccountSecrets()) { [weak self] service, account, overrides, completion in
            guard let self else { return }
            do {
                AccountConnectionRunner.test(service: service, account: account, overrides: overrides, secrets: KeychainAccountSecrets(),
                    python: self.pythonPath, script: self.codeDirectory.appendingPathComponent("account_connection.py").path,
                    environment: try self.processEnvironment(includeAuthentication: false),
                    root: self.supportDirectory.appendingPathComponent("account-checks", isDirectory: true), completion: completion)
            } catch { completion(.unavailable("The account test could not start. Check the app's runtime tools.")) }
        }
        if let settings = editor.show() {
            model.accounts = settings
            AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
            persistState(); publishState()
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        let mutations = ["chooseLibrary", "showAccounts", "savePreferences", "removePlaylist", "saveReplacementLink", "setReplacementApproval", "setAllReplacementApprovals", "declineReplacement", "prepareReplacement"]
        if isLibraryBusy && mutations.contains(action) {
            notice(error: "Wait for the current check or download to finish."); return
        }
        switch action {
        case "getState": publishState()
        case "chooseLibrary": chooseLibrary()
        case "showAccounts": showAccounts()
        case "savePreferences": savePreferences(body)
        case "setPlaylistSort":
            guard let sort = body["sort"] as? String, ["name", "service", "added"].contains(sort) else { return }
            let previous = model.playlistSort
            model.playlistSort = sort
            if !persistState() { model.playlistSort = previous }
            publishState()
        case "saveReplacementLink": saveReplacementLink(body)
        case "openFolder": openLibrary()
        case "openOriginals":
            guard let library = libraryURL, let playlist = model.playlists.first(where: { $0.id == body["id"] as? String }) else { return }
            let folder = library.appendingPathComponent(playlist.name, isDirectory: true).appendingPathComponent(".playlist-sync-originals", isDirectory: true)
            if FileManager.default.fileExists(atPath: folder.path) { NSWorkspace.shared.open(folder) }
            else { notice(message: "This playlist has no audio backups from earlier versions.") }
        case "savePlaylist": savePlaylist(body)
        case "removePlaylist": removePlaylist(id: body["id"] as? String ?? "")
        case "openPlaylistFolder": openPlaylistFolder(id: body["id"] as? String ?? "")
        case "viewLog":
            if let libraryConsole, FileManager.default.fileExists(atPath: libraryConsole.path) { NSWorkspace.shared.open(libraryConsole) }
            else { NSWorkspace.shared.open(libraryLogDirectory) }
        case "scanAudioFolder":
            audioQCRequestID = body["requestID"] as? String
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.message = "Choose a folder to scan for audio quality."
            guard panel.runModal() == .OK, let folder = panel.url else {
                deliverAudioQC(["operation": "cancel"]); return
            }
            startLibraryOperation(mode: "audioQC", playlistIDs: [], qc: ["operation": "scanFolder"], qcFolder: folder)
        case "audioQC":
            audioQCRequestID = body["requestID"] as? String
            guard let playlist = model.playlists.first(where: { $0.id == body["playlistID"] as? String || $0.name == body["playlist"] as? String }) else {
                deliverAudioQC(["operation": "error", "message": "Choose an existing playlist."]); return
            }
            var request = body
            request["playlistID"] = playlist.id
            startLibraryOperation(mode: "audioQC", playlistIDs: [playlist.id], qc: request)
        case "checkUpdates":
            startLibraryOperation(mode: "check", playlistIDs: (body["id"] as? String).map { [$0] })
        case "cancelLibraryCheck": confirmStop()
        case "downloadTracks", "retryOriginal", "searchReplacement":
            let tracks = body["tracks"] as? [[String: String]] ?? []
            if action == "downloadTracks", isLibraryBusy {
                for track in tracks where !priorityTracks.contains(track) { priorityTracks.append(track) }
                updateActivePriorities()
                notice(message: "Selected songs are next in the queue.")
                return
            }
            startLibraryOperation(mode: action == "searchReplacement" ? "search" : "download", tracks: tracks, retryOriginal: action == "retryOriginal")
        case "prepareReplacement": prepareLibraryReplacement(body)
        case "runAll": queueSync()
        case "queuePlaylists":
            let ids = body["ids"] as? [String] ?? []
            queueSync(ids)
            if isLibraryBusy { notice(message: "Selected playlists are in the queue.") }
        case "runPlaylist":
            let id = body["id"] as? String ?? ""
            guard model.playlists.contains(where: { $0.id == id }) else { return }
            queueSync([id])
        case "stopRun": confirmStop()
        case "setReplacementApproval":
            setReplacementApproval(id: body["id"] as? String ?? "", approved: body["approved"] as? Bool ?? false)
        case "setAllReplacementApprovals":
            setAllReplacementApprovals(approved: body["approved"] as? Bool ?? false, ids: body["ids"] as? [String])
        case "syncApprovedReplacements": syncApprovedReplacements()
        case "declineReplacement": declineReplacement(id: body["id"] as? String ?? "")
        default: notice(error: "That action is not available.")
        }
    }

    private func savePreferences(_ body: [String: Any]) {
        guard !isLibraryBusy else { notice(error: "Settings can be changed after the sync finishes."); return }
        guard let workers = body["parallelDownloads"] as? Int, (1...24).contains(workers),
              let profile = body["audioProfile"] as? String, ["balanced", "loudness", "original"].contains(profile),
              let target = body["targetLoudness"] as? Int, (-24 ... -6).contains(target) else {
            notice(error: "Choose a supported download and audio setting."); return
        }
        let previous = model.preferences
        let ceiling = (body["peakCeiling"] as? Double) ?? previous?.peakCeiling ?? -2.0
        guard (body["peakCeiling"] == nil || body["peakCeiling"] is Double),
              (-6.0 ... -0.5).contains(ceiling), (ceiling * 2).rounded() == ceiling * 2 else {
            notice(error: "Choose a true-peak ceiling from −6 to −0.5 dBTP in half-decibel steps."); return
        }
        let retries = body["downloadRetries"] as? Int ?? 5
        let fragments = body["concurrentFragments"] as? Int ?? 1
        let sleep = body["sleepInterval"] as? Int ?? 2
        let timeout = body["socketTimeout"] as? Int ?? 30
        let rate = body["rateLimitKbps"] as? Int ?? 0
        guard (0...20).contains(retries), (1...4).contains(fragments), (0...30).contains(sleep),
              (5...120).contains(timeout), (0...100000).contains(rate),
              body["autoParallelDownloads"] == nil || body["autoParallelDownloads"] is Bool,
              body["cleanSongNames"] == nil || body["cleanSongNames"] is Bool else {
            notice(error: "Choose download settings within the displayed limits."); return
        }
        model.preferences = SyncPreferences(parallelDownloads: workers, autoParallelDownloads: body["autoParallelDownloads"] as? Bool ?? false,
            audioProfile: profile, audioQCVersion: 1, targetLoudness: target, peakCeiling: ceiling, audioSettingsVersion: 1,
            cleanSongNames: body["cleanSongNames"] as? Bool ?? true, downloadRetries: retries,
            concurrentFragments: fragments, sleepInterval: sleep, socketTimeout: timeout, rateLimitKbps: rate)
        guard persistState() else { model.preferences = previous; publishState(); return }
        publishState()
        notice(message: "Download settings saved.")
    }

    private func chooseLibrary() {
        guard !isLibraryBusy else {
            notice(error: "Wait for the current run to finish before changing the music folder.")
            return
        }
        let panel = NSOpenPanel()
        panel.title = "Choose your music folder"
        panel.message = "Playlist Sync creates one folder inside this location for each playlist."
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose Folder"
        panel.directoryURL = libraryURL
        if libraryURL != nil {
            panel.message = "Future downloads will go here. Existing music stays in its current folder."
        }
        if panel.runModal() == .OK, let url = panel.url {
            do {
                try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
                selectLibrary(url)
            } catch {
                notice(error: "Could not use this folder: \(error.localizedDescription)")
            }
        }
    }

    private func selectLibrary(_ url: URL) {
        let previous = model
        let previousMetrics = runMetrics
        if model.libraryPath == url.standardizedFileURL.path { return }
        if let key = libraryStateDirectory?.lastPathComponent {
            let reviews = model.replacements
            let run = model.run
            if model.libraryReviews == nil { model.libraryReviews = [:] }
            if model.libraryRuns == nil { model.libraryRuns = [:] }
            model.libraryReviews?[key] = reviews
            model.libraryRuns?[key] = run
        }
        model.libraryPath = url.standardizedFileURL.path
        let key = libraryStateDirectory?.lastPathComponent ?? ""
        let reviews = model.libraryReviews?[key] ?? []
        let run = model.libraryRuns?[key] ?? RunState()
        model.replacements = reviews
        model.run = run
        model.run.active = false; model.run.activeTracks = []
        runMetrics = RunMetrics()
        if !persistState() { model = previous; runMetrics = previousMetrics; return }
        if previous.libraryPath != nil { pendingSyncIDs.removeAll(); priorityTracks.removeAll() }
        reloadLibraryInventory()
        publishState()
        advanceLibraryQueue()
    }

    private func openLibrary() {
        guard let url = libraryURL else { return }
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        NSWorkspace.shared.open(url)
    }

    private func savePlaylist(_ body: [String: Any]) {
        let requestID = body["requestID"] as? String ?? ""
        guard !requestID.isEmpty else { notice(error: "Could not check this playlist. Close the form and try again."); return }
        let id = body["id"] as? String ?? ""
        let name = (body["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let inputURL = (body["url"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard (name.isEmpty && id.isEmpty) || isSafePlaylistName(name) else {
            sendPlaylistSaveResult(requestID: requestID, error: "Choose a name without slashes, tabs, or line breaks.")
            return
        }
        let urls = Array(NSOrderedSet(array: inputURL.components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty })) as? [String] ?? []
        guard !urls.isEmpty, urls.count <= 50, urls.allSatisfy({ detectService($0) != nil }),
              let detected = urls.first.flatMap({ detectService($0) }) else {
            sendPlaylistSaveResult(requestID: requestID, error: "Use a public playlist link from Spotify, SoundCloud, YouTube, or YouTube Music.")
            return
        }
        let suggestedName = URLComponents(string: urls[0])?.path.split(separator: "/").last.map(String.init)
        let fallback = suggestedName.flatMap { $0 == "playlist" ? nil : $0 }
            ?? URLComponents(string: urls[0])?.queryItems?.first(where: { $0.name == "list" })?.value
            ?? "Playlist"
        let folderName = name.isEmpty ? PlaylistValidation.defaultFolderName(fallback) : name
        let sources = urls.dropFirst().compactMap { link in detectService(link).map { PlaylistSource(url: link, service: $0) } }
        if pendingPlaylistEdits.contains(where: { $0.key != id && fold($0.value.name) == fold(folderName) }) ||
            model.playlists.contains(where: { $0.id != id && fold($0.name) == fold(folderName) }) {
            sendPlaylistSaveResult(requestID: requestID, error: "Each playlist needs its own folder name. Choose a name not already in use.")
            return
        }
        if isLibraryBusy, !id.isEmpty {
            pendingPlaylistEdits[id] = (folderName, urls[0], detected, sources)
            pendingSyncIDs.insert(id)
            sendPlaylistSaveResult(requestID: requestID, error: nil, successMessage: "Edit queued. It will save when current work finishes.")
            return
        }
        if let error = applyPlaylistSave(id: id, name: folderName, title: folderName, url: urls[0], service: detected, additionalSources: sources) {
            sendPlaylistSaveResult(requestID: requestID, error: error)
        } else {
            sendPlaylistSaveResult(requestID: requestID, error: nil, successMessage: id.isEmpty ? "Playlist added." : "Playlist updated.")
            if let saved = model.playlists.first(where: { $0.name == folderName }) { queueSync([saved.id]) }
        }
    }

    private func applyPlaylistSave(id: String, name: String, title: String, url: String, service: SourceService, additionalSources: [PlaylistSource] = []) -> String? {
        let foldedName = fold(name)
        if model.playlists.contains(where: { $0.id != id && fold($0.name) == foldedName }) {
            return "Each playlist needs its own folder name. Choose a name not already in use."
        }
        let previousModel = model
        var migration: (SourcePlaylist, SourcePlaylist)?
        var archiveSnapshots: [(URL, Data?)] = []
        if !id.isEmpty, let index = model.playlists.firstIndex(where: { $0.id == id }) {
            var updated = model.playlists[index]
            let previous = updated
            updated.name = name
            updated.title = title
            updated.url = url
            updated.service = service
            updated.additionalSources = additionalSources
            do {
                let archives = Set([libraryArchiveDirectory.appendingPathComponent(archiveFilename(for: previous)),
                                    libraryArchiveDirectory.appendingPathComponent(archiveFilename(for: updated))])
                for path in archives {
                    archiveSnapshots.append((path, FileManager.default.fileExists(atPath: path.path) ? try Data(contentsOf: path) : nil))
                }
                try migratePlaylistFolder(from: previous, to: updated)
                migration = (previous, updated)
                updateReplacementPlaylistName(from: previous.name, to: updated.name)
                model.playlists[index] = updated
            } catch {
                return "The playlist was not changed: \(error.localizedDescription)"
            }
        } else {
            model.playlists.append(SourcePlaylist(id: UUID().uuidString, name: name, title: title, url: url, service: service, addedAt: ISO8601DateFormatter().string(from: Date()), additionalSources: additionalSources))
        }
        guard persistState() else {
            do {
                if let migration { try migratePlaylistFolder(from: migration.1, to: migration.0) }
                for (path, data) in archiveSnapshots {
                    if let data { try data.write(to: path, options: .atomic) }
                    else if FileManager.default.fileExists(atPath: path.path) { try FileManager.default.removeItem(at: path) }
                }
                model = previousModel
                publishState()
                return "The playlist was not changed because settings could not be saved. Check free space and try again."
            } catch {
                return "Settings could not be saved or fully restored. Your music is preserved; check its folder before closing the app: \(error.localizedDescription)"
            }
        }
        publishState()
        return nil
    }

    private func sendPlaylistSaveResult(requestID: String, error: String?, successMessage: String = "") {
        var result: [String: String] = ["requestID": requestID]
        if let error {
            result["error"] = error
        } else {
            result["successMessage"] = successMessage
        }
        webView?.callAsyncJavaScript("window.receivePlaylistSaveResult(result)", arguments: ["result": result], in: nil, in: .page) { _ in }
    }

    private func updateReplacementPlaylistName(from previousName: String, to updatedName: String) {
        for index in model.replacements.indices where model.replacements[index].playlist == previousName {
            model.replacements[index].playlist = updatedName
            model.replacements[index].fields["playlist"] = updatedName
            model.replacements[index].id = replacementID(
                kind: model.replacements[index].kind,
                playlist: updatedName,
                originalURL: model.replacements[index].originalURL,
                candidateURL: model.replacements[index].candidateURL
            )
        }
    }

    private func removePlaylist(id: String) {
        guard !isLibraryBusy else { notice(error: "Wait for the current sync to finish before editing playlists."); return }
        guard model.playlists.contains(where: { $0.id == id }) else { return }
        let alert = NSAlert()
        alert.messageText = "Remove this playlist?"
        alert.informativeText = "It will stop syncing. Its folder and downloaded music will stay where they are."
        alert.addButton(withTitle: "Remove Playlist")
        alert.addButton(withTitle: "Cancel")
        alert.alertStyle = .warning
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let previous = model
        model.playlists.removeAll { $0.id == id }
        model.run = RunState()
        if !persistState() { model = previous }
        publishState()
    }

    private func migratePlaylistFolder(from previous: SourcePlaylist, to updated: SourcePlaylist) throws {
        guard let root = libraryURL else { return }
        let oldFolder = root.appendingPathComponent(previous.name, isDirectory: true)
        let newFolder = root.appendingPathComponent(updated.name, isDirectory: true)
        let manager = FileManager.default
        var movedFolder = false
        if manager.fileExists(atPath: oldFolder.path), oldFolder.standardizedFileURL != newFolder.standardizedFileURL {
            if manager.fileExists(atPath: newFolder.path) {
                throw NSError(domain: appName, code: 1, userInfo: [NSLocalizedDescriptionKey: "A folder with the new playlist name already exists."])
            }
            try manager.moveItem(at: oldFolder, to: newFolder)
            movedFolder = true
        }
        let oldArchive = libraryArchiveDirectory.appendingPathComponent(archiveFilename(for: previous))
        let newArchive = libraryArchiveDirectory.appendingPathComponent(archiveFilename(for: updated))
        do {
            if manager.fileExists(atPath: oldArchive.path), oldArchive != newArchive {
                try mergeOrMoveArchive(from: oldArchive, to: newArchive)
            }
        } catch {
            if movedFolder { try? manager.moveItem(at: newFolder, to: oldFolder) }
            throw error
        }
    }

    private func mergeOrMoveArchive(from source: URL, to destination: URL) throws {
        let manager = FileManager.default
        try manager.createDirectory(at: destination.deletingLastPathComponent(), withIntermediateDirectories: true)
        guard manager.fileExists(atPath: destination.path) else {
            try manager.moveItem(at: source, to: destination)
            return
        }
        let current = try String(contentsOf: destination, encoding: .utf8)
        let incoming = try String(contentsOf: source, encoding: .utf8)
        let merged = Set((current + "\n" + incoming).split(whereSeparator: \.isNewline).map(String.init)).sorted().joined(separator: "\n")
        try (merged + (merged.isEmpty ? "" : "\n")).write(to: destination, atomically: true, encoding: .utf8)
        try manager.removeItem(at: source)
    }

    private func isSafePlaylistName(_ name: String) -> Bool {
        guard !name.isEmpty, name != ".", name != ".." else { return false }
        return !name.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) || $0 == "/" || $0 == "\\" || $0 == "\t" }
    }

    private func fold(_ value: String) -> String {
        value.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: .current)
    }

    private func detectService(_ value: String) -> SourceService? {
        guard let components = URLComponents(string: value), components.scheme?.lowercased() == "https",
              let host = components.host?.lowercased() else { return nil }
        let path = components.path.split(separator: "/").map(String.init)
        if ["open.spotify.com", "www.open.spotify.com"].contains(host), components.user == nil,
           components.password == nil, components.port == nil, path.count == 2, path[0] == "playlist",
           path[1].range(of: #"^[A-Za-z0-9]{6,64}$"#, options: .regularExpression) != nil {
            return .spotify
        }
        if ["soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"].contains(host),
           let sets = path.firstIndex(of: "sets"), sets + 1 < path.count {
            return .soundcloud
        }
        guard ["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"].contains(host),
              path.contains("playlist"),
              components.queryItems?.contains(where: { $0.name == "list" && !($0.value ?? "").isEmpty }) == true else { return nil }
        return host == "music.youtube.com" ? .youtubeMusic : .youtube
    }

    private func hasMusicDiskSpace() -> Bool {
        guard let library = libraryURL else { return false }
        for (folder, minimum, label) in [(library, Int64(256), "music disk"), (FileManager.default.temporaryDirectory, Int64(64), "system temporary disk")] {
            if let attributes = try? FileManager.default.attributesOfFileSystem(forPath: folder.path),
               let free = attributes[.systemFreeSize] as? NSNumber, free.int64Value < minimum * 1024 * 1024 {
                notice(error: "The \(label) has less than \(minimum) MB free. Free space for downloads and temporary files, then sync again.")
                return false
            }
        }
        return true
    }

    private func startRun(playlist: SourcePlaylist?) {
        guard !isLibraryBusy else { notice(error: "A sync is already running."); return }
        guard isReadyToSync, let library = libraryURL else {
            notice(error: dependencyIssues.isEmpty ? "Choose a music folder first." : "This app build is missing downloader tools.")
            return
        }
        let selected = playlist.map { [$0] } ?? model.playlists
        guard !selected.isEmpty else { notice(error: "Add a playlist before syncing."); return }
        guard hasMusicDiskSpace() else { return }
        do {
            runMetrics = RunMetrics()
            try FileManager.default.createDirectory(at: library, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: supportDirectory, withIntermediateDirectories: true)
            try writePlaylistConfig(selected)
            let stopURL = supportDirectory.appendingPathComponent("runs/stop-\(UUID().uuidString).flag")
            try FileManager.default.createDirectory(at: stopURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            self.stopFile = stopURL
            try startProcess(script: codeDirectory.appendingPathComponent("sync_v4.sh"), arguments: runArguments(for: playlist), isReplacement: false)
            currentTrackIndex = 0
            currentTrackTotal = 0
            model.run = RunState(active: true, status: "running", message: "Connecting to your playlists…", totalPlaylists: selected.count)
            model.run.issues = []
            model.run.playlistStatuses = Dictionary(uniqueKeysWithValues: selected.map { ($0.name, "waiting") })
            model.replacements = model.replacements.filter { $0.status != "pending" || FileManager.default.fileExists(atPath: $0.reviewFile) }
            persistState()
            publishState()
        } catch {
            if let stopFile { try? FileManager.default.removeItem(at: stopFile) }
            stopFile = nil
            model.run = RunState(active: false, status: "failed", message: error.localizedDescription)
            persistState(); publishState()
        }
    }

    private func writePlaylistConfig(_ playlists: [SourcePlaylist]) throws {
        let path = supportDirectory.appendingPathComponent("playlists.tsv")
        let rows = ["service\tplaylist_name\tplaylist_url"] + playlists.map { "\($0.service.configValue)\t\($0.name)\t\($0.url)" }
        try (rows.joined(separator: "\n") + "\n").write(to: path, atomically: true, encoding: .utf8)
    }

    private func runArguments(for playlist: SourcePlaylist?) -> [String] {
        var arguments = ["--config", supportDirectory.appendingPathComponent("playlists.tsv").path]
        if let playlist {
            arguments += ["--playlist", playlist.name, "--service", playlist.service.runnerFilter]
        }
        return arguments
    }

    private func startProcess(script: URL, arguments: [String], isReplacement: Bool, candidate: Replacement? = nil) throws {
        guard FileManager.default.isExecutableFile(atPath: script.path) || ["sh", "py"].contains(script.pathExtension) else {
            throw NSError(domain: appName, code: 2, userInfo: [NSLocalizedDescriptionKey: "The bundled sync script is missing."])
        }
        let process = Process()
        if isReplacement { replacementSummaryURL = nil }
        process.executableURL = URL(fileURLWithPath: script.pathExtension == "py" ? pythonPath : "/bin/bash")
        process.arguments = (script.pathExtension == "py" ? ["-B", script.path] : [script.path]) + arguments
        var environment = try processEnvironment(includeAuthentication: libraryOperation != "audioQC")
        environment["YT_DLP_REAL_BIN"] = ytDlpPath
        if let candidate { environment["APP_NORMALIZE_SOURCE_URL"] = candidate.candidateURL }
        process.environment = environment
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        activeProcess = process
        activePipe = pipe
        outputBuffer = ""
        try process.run()
        // One reader drains stdout through EOF before publishing completion.
        // A termination callback can otherwise overtake the final event batch.
        let fileHandle = pipe.fileHandleForReading
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var pending = Data()
            while true {
                let data = fileHandle.availableData
                if data.isEmpty { break }
                pending.append(data)
                if let newline = pending.lastIndex(of: 10) {
                    let text = String(decoding: pending.prefix(through: newline), as: UTF8.self)
                    pending.removeSubrange(...newline)
                    DispatchQueue.main.async { [weak self] in
                        guard self?.activeProcess === process else { return }
                        self?.receiveOutput(text)
                    }
                }
            }
            process.waitUntilExit()
            let tail = String(decoding: pending, as: UTF8.self)
            DispatchQueue.main.async { [weak self] in
                guard self?.activeProcess === process else { return }
                if !tail.isEmpty { self?.receiveOutput(tail) }
                self?.processFinished(process, isReplacement: isReplacement, candidate: candidate)
            }
        }
    }

    private func processEnvironment(includeAuthentication: Bool = true) throws -> [String: String] {
        var environment = ProcessInfo.processInfo.environment
        let commonPaths = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/miniconda3/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        let runtimePaths = [
            pythonPath.isEmpty ? "" : URL(fileURLWithPath: pythonPath).deletingLastPathComponent().path,
            ytDlpPath.isEmpty ? "" : URL(fileURLWithPath: ytDlpPath).deletingLastPathComponent().path,
            ffmpegPath.isEmpty ? "" : URL(fileURLWithPath: ffmpegPath).deletingLastPathComponent().path
        ].filter { !$0.isEmpty }
        environment["PATH"] = (runtimePaths + commonPaths + (environment["PATH"] ?? "").split(separator: ":").map(String.init)).joined(separator: ":")
        environment["TARGET_DIRECTORY"] = libraryURL?.path ?? supportDirectory.path
        environment["PLAYLIST_DIRECTORY"] = libraryURL?.path ?? supportDirectory.path
        environment["PLAYLIST_CONFIG_FILE"] = supportDirectory.appendingPathComponent("playlists.tsv").path
        environment["LOG_DIRECTORY"] = libraryLogDirectory.path
        environment["RUNS_DIRECTORY"] = libraryLogDirectory.appendingPathComponent("runs").path
        let libraryState = libraryStateDirectory ?? supportDirectory
        environment["PLAYLIST_ARCHIVE_DIRECTORY"] = libraryArchiveDirectory.path
        environment["ARCHIVE_FILE"] = libraryState.appendingPathComponent("archive.txt").path
        environment["CONTENT_INDEX_FILE"] = libraryState.appendingPathComponent("logs/content-dedup/content-index.jsonl").path
        environment["PYTHON_BIN"] = pythonPath
        environment["YT_DLP_BIN"] = ytDlpPath
        environment["YT_DLP_JS_RUNTIMES"] = quickJSPath.isEmpty ? "" : "quickjs:\(quickJSPath)"
        environment["FFMPEG_LOCATION"] = ffmpegPath
        environment["APP_YTDLP_WRAPPER"] = codeDirectory.appendingPathComponent("app_playlist_runner.py").path
        environment["YOUTUBE_COOKIE_FILE"] = supportDirectory.appendingPathComponent("no-cookies.txt").path
        environment["YOUTUBE_MUSIC_COOKIE_FILE"] = supportDirectory.appendingPathComponent("no-cookies.txt").path
        environment["YOUTUBE_COOKIE_BROWSER"] = ""
        environment["YOUTUBE_FRESH_COOKIE_RETRIES"] = "0"
        environment["APP_NO_YTDLP_CONFIG"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["REQUIRE_EXPLICIT_APPROVAL"] = "1"
        environment["MAX_PARALLEL"] = "1"
        environment["SOUNDCLOUD_MAX_PARALLEL"] = "1"
        environment["YOUTUBE_MUSIC_MAX_PARALLEL"] = "1"
        environment["CONTENT_DEDUP_SERIAL"] = "1"
        let preferences = model.preferences ?? SyncPreferences()
        environment["APP_DOWNLOAD_WORKERS"] = String(preferences.parallelDownloads)
        environment["APP_AUTO_DOWNLOAD_WORKERS"] = (preferences.autoParallelDownloads ?? false) ? "1" : "0"
        environment["APP_AUDIO_PROFILE"] = preferences.audioProfile
        environment["APP_TARGET_LUFS"] = String(preferences.targetLoudness ?? -10)
        environment["APP_PEAK_CEILING_DBTP"] = String(preferences.peakCeiling ?? -2.0)
        environment["NORMALIZE_TRACK_METADATA"] = (preferences.cleanSongNames ?? true) ? "1" : "0"
        environment["DOWNLOAD_RETRIES"] = String(preferences.downloadRetries ?? 5)
        environment["FRAGMENT_RETRIES"] = String(preferences.downloadRetries ?? 5)
        environment["CONCURRENT_FRAGMENTS"] = String(preferences.concurrentFragments ?? 1)
        environment["DOWNLOAD_SLEEP_INTERVAL"] = String(preferences.sleepInterval ?? 2)
        environment["DOWNLOAD_SOCKET_TIMEOUT"] = String(preferences.socketTimeout ?? 30)
        environment["DOWNLOAD_RATE_LIMIT_KBPS"] = String(preferences.rateLimitKbps ?? 0)
        if let stopFile {
            environment["SYNC_STOP_FILE"] = stopFile.path
            environment["APP_IMMEDIATE_STOP"] = "1"
        }
        if let libraryTaskDirectory {
            environment["APP_PRIORITY_FILE"] = libraryTaskDirectory.appendingPathComponent("priority.json").path
        }
        if let bundledPythonHome {
            environment["PYTHONHOME"] = bundledPythonHome
            environment.removeValue(forKey: "PYTHONPATH")
        }
        if let userSite = pythonUserSitePath() {
            environment["PYTHONPATH"] = [userSite, environment["PYTHONPATH"] ?? ""].filter { !$0.isEmpty }.joined(separator: ":")
        }
        if !includeAuthentication { return environment }
        do {
            return try AccountAuthentication.apply(model.accounts ?? AccountSettings(), secrets: KeychainAccountSecrets(), directory: accountRuntimeDirectory, to: environment)
        } catch {
            AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
            throw error
        }
    }

    private func pythonUserSitePath() -> String? {
        guard bundledPythonHome == nil else { return nil }
        let candidates = ["3.13", "3.12", "3.11", "3.10", "3.9", "3.8"]
        for version in candidates {
            let path = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Python/\(version)/lib/python/site-packages")
            if FileManager.default.fileExists(atPath: path.path) { return path.path }
        }
        return nil
    }

    private func receiveOutput(_ text: String) {
        outputBuffer += text
        let lines = outputBuffer.components(separatedBy: .newlines)
        outputBuffer = lines.last ?? ""
        for line in lines.dropLast() { processOutputLine(line) }
    }

    private func processOutputLine(_ line: String) {
        // Audio preview data belongs in memory, never in cumulative text logs.
        if line.hasPrefix("APP_EVENT\t"), let data = String(line.dropFirst(10)).data(using: .utf8),
           let event = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any], event["event"] as? String == "audioQC" {
            audioQCResult = event; return
        }
        if let libraryConsole, let data = (line + "\n").data(using: .utf8),
           let handle = try? FileHandle(forWritingTo: libraryConsole) {
            _ = try? handle.seekToEnd(); try? handle.write(contentsOf: data); try? handle.close()
        }
        if let quality = SoundCloudAudioQuality.read(line) {
            var entries = model.run.soundcloudAudio ?? []
            entries.append(quality)
            model.run.soundcloudAudio = Array(entries.suffix(12))
            scheduleStateSave(); publishState()
            return
        }
        let summaryPrefixes = ["Replacement download summary: ", "YouTube replacement download summary: "]
        if let prefix = summaryPrefixes.first(where: line.hasPrefix) {
            let path = String(line.dropFirst(prefix.count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !path.isEmpty { replacementSummaryURL = URL(fileURLWithPath: path) }
        }
        if line.hasPrefix("APP_EVENT\t") {
            let json = String(line.dropFirst("APP_EVENT\t".count))
            if let data = json.data(using: .utf8), let event = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                applyRunnerEvent(event)
                return
            }
        }
        if line.hasPrefix("Synchronizing "), let range = line.range(of: " playlist: ") {
            let tail = line[range.upperBound...]
            let name = String(tail.split(separator: "(", maxSplits: 1).first ?? "").trimmingCharacters(in: .whitespaces)
            model.run.currentPlaylist = name
            model.run.message = "Checking for new tracks…"
        }
        if line.hasPrefix("ERROR:") {
            model.run.message = "Some tracks need attention. Other playlists will keep going."
        }
        if (model.preferences ?? SyncPreferences()).parallelDownloads == 1, let percent = progressPercent(in: line) {
            updateProgressForCurrentTrack(percent: percent)
        }
        if line.hasPrefix("Status: SUCCESS") {
            model.run.status = "success"
            model.run.message = "Your library is up to date."
        } else if line.hasPrefix("Status: COMPLETED WITH ISSUES") { model.run.status = "issues" }
        else if line.hasPrefix("Status: STOPPED") { model.run.status = "stopped" }
        publishState()
    }

    private func openPlaylistFolder(id: String) {
        guard let library = libraryURL, let playlist = model.playlists.first(where: { $0.id == id }) else { return }
        let root = library.standardizedFileURL.resolvingSymlinksInPath()
        let folder = root.appendingPathComponent(playlist.name, isDirectory: true)
        guard folder.resolvingSymlinksInPath().deletingLastPathComponent() == root,
              FileManager.default.fileExists(atPath: root.path) else {
            notice(error: "The playlist folder is unavailable. Reconnect its disk first."); return
        }
        do {
            var isDirectory: ObjCBool = false
            if FileManager.default.fileExists(atPath: folder.path, isDirectory: &isDirectory) {
                guard isDirectory.boolValue else { notice(error: "A file is using this playlist folder name."); return }
            } else {
                try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            }
            NSWorkspace.shared.open(folder)
        } catch { notice(error: "Could not open this playlist folder: \(error.localizedDescription)") }
    }

    private func reloadLibraryInventory() {
        artworkHandler.sources = [:]
        guard let directory = libraryStateDirectory,
              let data = try? Data(contentsOf: directory.appendingPathComponent("playlist-library.json")),
              var value = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              value["version"] as? Int == 1 else {
            libraryInventory = ["playlists": [:]]; return
        }
        value.removeValue(forKey: "files")
        var snapshots = value["playlists"] as? [String: [String: Any]] ?? [:]
        for id in snapshots.keys {
            var snapshot = snapshots[id]!
            var tracks = snapshot["tracks"] as? [[String: Any]] ?? []
            for index in tracks.indices {
                let entry = tracks[index].removeValue(forKey: "entry") as? [String: Any]
                let matchedID = (entry?["youtube_match"] as? [String: Any])?["id"] as? String
                tracks[index]["prioritySourceIDs"] = [matchedID, tracks[index]["sourceID"] as? String].compactMap { $0 }
                let source = tracks[index]["artworkURL"] as? String ?? ""
                let filename = tracks[index]["artworkFile"] as? String ?? ""
                var artworkURLs: [URL] = []
                if !filename.isEmpty, filename == (filename as NSString).lastPathComponent {
                    artworkURLs.append(directory.appendingPathComponent("artwork").appendingPathComponent(filename))
                }
                if let url = URL(string: source), url.scheme == "https", url.user == nil, url.password == nil {
                    artworkURLs.append(url)
                }
                tracks[index]["artwork"] = nil
                tracks[index]["artworkFallback"] = nil
                for (position, artworkURL) in artworkURLs.enumerated() {
                    let token = SHA256.hash(data: Data(artworkURL.absoluteString.utf8)).map { String(format: "%02x", $0) }.joined()
                    artworkHandler.sources[token] = artworkURL
                    artworkHandler.cacheDirectory = directory.appendingPathComponent("artwork/thumbnails")
                    tracks[index][position == 0 ? "artwork" : "artworkFallback"] = "playlist-artwork://cover/\(token)"
                }
            }
            snapshot["tracks"] = tracks
            snapshots[id] = snapshot
        }
        value["playlists"] = snapshots
        libraryInventory = value
    }

    private func libraryReviewsPayload() -> [[String: Any]] {
        model.replacements.map { item in
            ["id": item.id, "playlist": item.playlist, "kind": item.kind, "status": item.status,
             "sourceID": item.fields[item.kind == "drm" ? "soundcloud_id" : "youtube_id"] ?? "",
             "originalURL": item.originalURL, "candidateURL": item.candidateURL,
             "trackID": item.fields["inventory_track_id"] ?? "",
             "selectedForSync": item.selectedForSync == true]
        }
    }

    private func startLibraryOperation(mode: String, playlistIDs: [String]? = nil,
                                       tracks: [[String: String]]? = nil, retryOriginal: Bool = false, qc: [String: Any]? = nil,
                                       qcFolder: URL? = nil) {
        func operationError(_ message: String) {
            if mode == "audioQC" { deliverAudioQC(["operation": "error", "message": message]) }
            else { notice(error: message) }
        }
        guard !isLibraryBusy else { operationError("Wait for the current operation to finish."); return }
        guard dependencyIssues.isEmpty, let library = qcFolder ?? libraryURL,
              let directory = qcFolder == nil ? libraryStateDirectory : supportDirectory.appendingPathComponent("folder-qc") else {
            operationError("Choose a music folder and check the downloader tools first."); return
        }
        let ids = playlistIDs ?? tracks.map { Array(Set($0.compactMap { $0["playlistID"] })) } ?? model.playlists.map { $0.id }
        guard qcFolder != nil || (!ids.isEmpty && ids.allSatisfy({ id in model.playlists.contains { $0.id == id } })) else {
            if mode != "reconcile" { notice(error: "Choose an existing playlist first.") }; return
        }
        if let tracks {
            let snapshots = libraryInventory["playlists"] as? [String: [String: Any]] ?? [:]
            guard !tracks.isEmpty, tracks.allSatisfy({ selection in
                guard let id = selection["playlistID"], let trackID = selection["trackID"], ids.contains(id),
                      let rows = snapshots[id]?["tracks"] as? [[String: Any]] else { return false }
                return rows.contains { $0["id"] as? String == trackID }
            }) else { notice(error: "Choose songs from the current playlist list."); return }
        }
        let downloads = ["sync", "download"].contains(mode)
        if downloads && !hasMusicDiskSpace() { return }
        do {
            let taskDirectory = directory.appendingPathComponent("jobs/\(UUID().uuidString)", isDirectory: true)
            try FileManager.default.createDirectory(at: taskDirectory, withIntermediateDirectories: true)
            let stop = taskDirectory.appendingPathComponent("stop.flag")
            var job: [String: Any] = ["mode": mode, "library": library.path, "state": directory.path, "stop": stop.path,
                "playlistIDs": ids, "reviews": libraryReviewsPayload(), "retryOriginal": retryOriginal,
                "playlists": model.playlists.map { ["id": $0.id, "name": $0.name, "url": $0.url,
                    "service": $0.service.rawValue, "sources": $0.sourcePayload, "archiveName": archiveFilename(for: $0)] }]
            if qcFolder != nil { job["playlists"] = [] }
            if let tracks { job["tracks"] = tracks }
            if let qc { job["qc"] = qc.filter { ["operation", "playlistID", "trackID", "reportID", "token", "findingID", "start"].contains($0.key) } }
            let jobURL = taskDirectory.appendingPathComponent("job.json")
            try JSONSerialization.data(withJSONObject: job).write(to: jobURL, options: .atomic)
            libraryTaskDirectory = taskDirectory
            libraryConsole = taskDirectory.appendingPathComponent("console.log")
            FileManager.default.createFile(atPath: libraryConsole!.path, contents: nil)
            libraryJob = job
            libraryOperation = mode
            audioQCResult = nil
            activeAudioQCRequestID = mode == "audioQC" ? audioQCRequestID : nil
            stopFile = stop
            libraryCheck = ["active": true, "mode": mode, "message": mode == "search" ? "Finding a replacement for review…" : mode == "reconcile" ? "Checking local files…" : "Checking your playlists…"]
            if downloads {
                runMetrics = RunMetrics()
                model.run = RunState(active: true, status: "running", message: "Preparing your selected songs…", totalPlaylists: ids.count)
                model.run.playlistStatuses = Dictionary(uniqueKeysWithValues: model.playlists.filter { ids.contains($0.id) }.map { ($0.name, "waiting") })
            }
            try startProcess(script: codeDirectory.appendingPathComponent("playlist_library.py"), arguments: ["--job", jobURL.path], isReplacement: false)
            persistState(); publishState()
        } catch {
            libraryOperation = nil; libraryJob = nil
            libraryCheck = ["active": false, "error": error.localizedDescription]
            if downloads { model.run.active = false; model.run.status = "failed" }
            AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
            operationError(error.localizedDescription); persistState(); publishState()
        }
    }

    private func deliverAudioQC(_ result: [String: Any]) {
        var response = result
        response["requestID"] = audioQCRequestID
        webView?.callAsyncJavaScript("window.receiveAudioQC(result)", arguments: ["result": response], in: nil, in: .page) { _ in }
    }

    private func finishLibraryOperation(_ operation: String, status: Int32) {
        let job = libraryJob ?? [:]
        defer { advanceLibraryQueue() }
        let stopped = status == 130 || stopFile.map { FileManager.default.fileExists(atPath: $0.path) } == true
        let error = libraryCheck["error"] as? String
        let lowSpace = stopFile.flatMap { try? String(contentsOf: $0, encoding: .utf8) }?.hasPrefix("disk-space") == true
        if lowSpace { pendingSyncIDs.removeAll(); priorityTracks.removeAll() }
        libraryOperation = nil; libraryJob = nil
        reloadLibraryInventory()
        if operation == "audioQC" {
            libraryCheck = ["active": false, "message": status == 0 ? "Audio QC operation complete." : "Audio QC operation did not finish; see the review message."]
            if let stopFile { try? FileManager.default.removeItem(at: stopFile) }; stopFile = nil
            publishState()
            audioQCRequestID = activeAudioQCRequestID
            deliverAudioQC(audioQCResult ?? ["operation": "error", "message": "Audio QC did not return a result. Reopen the report to check its current state."])
            audioQCResult = nil
            return
        }
        restoreMissingReplacementRetries()
        libraryCheck = ["active": false, "message": stopped ? "Check stopped. Previous song lists are kept for unfinished playlists." : status == 0 ? "Playlist and local file checks complete." : "Some playlists could not be checked. Their previous lists are kept."]
        if let error { libraryCheck["error"] = error }
        AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
        if let stopFile { try? FileManager.default.removeItem(at: stopFile) }
        stopFile = nil
        if ["sync", "download"].contains(operation) {
            libraryCheck["message"] = stopped ? "Downloads stopped safely." : status == 0 ? "Downloads complete." : "Downloads finished with issues. Check the affected songs."
            model.run.activeTracks = []
            model.run.active = false
            model.run.status = stopped ? "stopped" : status == 0 ? "success" : "issues"
            model.run.message = lowSpace ? "Stopped for low disk space. Completed music is saved." : stopped ? "Stopped. Completed music is saved." : status == 0 ? "Selected songs finished." : "Some songs need attention. Completed music is saved."
            model.run.finishPlaylistStatuses()
            model.run.failed = max(model.run.failed, status != 0 && !stopped ? 1 : 0)
            // Freeze the approvals and source scope captured when the job began.
            let frozen = Set((job["reviews"] as? [[String: Any]] ?? []).filter { $0["selectedForSync"] as? Bool == true || $0["status"] as? String == "downloaded" }.compactMap { $0["id"] as? String })
            let ids = Set(job["playlistIDs"] as? [String] ?? [])
            let selections = job["tracks"] as? [[String: String]]
            let snapshots = libraryInventory["playlists"] as? [String: [String: Any]] ?? [:]
            var allowed = Set<String>()
            for id in ids {
                guard let snapshot = snapshots[id], operation != "sync" || (snapshot["checkError"] as? String ?? "").isEmpty else { continue }
                for row in snapshot["tracks"] as? [[String: Any]] ?? [] {
                    let selected = selections.map { values in values.contains { $0["playlistID"] == id && $0["trackID"] == row["id"] as? String } } ?? (row["present"] as? Bool == true)
                    if selected && row["downloadState"] as? String != "downloaded" {
                        allowed.formUnion(row["reviewIDs"] as? [String] ?? [])
                    }
                }
            }
            if !stopped && job["retryOriginal"] as? Bool != true {
                replacementQueue = model.replacements.filter { frozen.contains($0.id) && allowed.contains($0.id) && $0.canBeApproved }
                if !replacementQueue.isEmpty {
                    replacementBatchTotal = replacementQueue.count
                    model.run.active = true
                    stopFile = supportDirectory.appendingPathComponent("runs/stop-\(UUID().uuidString).flag")
                    startNextApprovedReplacement(); return
                }
            }
        }
        libraryTaskDirectory = nil
        persistState(); publishState()
    }

    private func prepareLibraryReplacement(_ body: [String: Any]) {
        guard let playlistID = body["playlistID"] as? String, let trackID = body["trackID"] as? String,
              let playlist = model.playlists.first(where: { $0.id == playlistID }),
              let snapshots = libraryInventory["playlists"] as? [String: [String: Any]],
              let row = (snapshots[playlistID]?["tracks"] as? [[String: Any]])?.first(where: { $0["id"] as? String == trackID }) else { return }
        if let old = (row["reviewIDs"] as? [String])?.compactMap({ id in model.replacements.first { $0.id == id && ["pending", "failed"].contains($0.status) } }).first {
            webView?.callAsyncJavaScript("window.openLibraryReplacement(id)", arguments: ["id": old.id], in: nil, in: .page) { _ in }; return
        }
        let kind = playlist.service == .soundcloud ? "drm" : "youtube"
        let sourceID = row["sourceID"] as? String ?? ""
        let url = row["url"] as? String ?? ""
        let title = row["title"] as? String ?? sourceID
        var fields = ["playlist": playlist.name, "approval": "PENDING", "source_playlist_url": playlist.url, "notes": "Link needed. Review the recording before approving."]
        fields["inventory_track_id"] = trackID
        let prefix = kind == "drm" ? "soundcloud" : "youtube"
        fields[prefix + "_id"] = sourceID
        fields[prefix + "_url"] = url
        fields[prefix + "_title"] = title
        fields[prefix + "_artist"] = row["artist"] as? String ?? ""
        fields[prefix + "_duration_seconds"] = (row["duration"] as? NSNumber)?.stringValue ?? ""
        fields[kind == "drm" ? "youtube_url" : "replacement_url"] = ""
        let id = replacementID(kind: kind, playlist: playlist.name, originalURL: url.isEmpty ? (sourceID.isEmpty ? trackID : sourceID) : url, candidateURL: "")
        let item = Replacement(id: id, kind: kind, title: title, playlist: playlist.name, originalURL: url, candidateURL: "", candidateTitle: "", candidateService: "", notes: fields["notes"]!, status: "pending", reviewFile: "", fields: fields, headers: fields.keys.sorted(), error: nil)
        model.replacements.append(item)
        if !persistState() { model.replacements.removeAll { $0.id == id }; return }
        publishState()
        webView?.callAsyncJavaScript("window.openLibraryReplacement(id)", arguments: ["id": id], in: nil, in: .page) { _ in }
    }

    private func restoreMissingReplacementRetries() {
        let snapshots = libraryInventory["playlists"] as? [String: [String: Any]] ?? [:]
        let missing = Set(snapshots.values.flatMap { ($0["tracks"] as? [[String: Any]] ?? []).filter { $0["downloadState"] as? String != "downloaded" }.flatMap { $0["reviewIDs"] as? [String] ?? [] } })
        for index in model.replacements.indices where model.replacements[index].status == "downloaded" && missing.contains(model.replacements[index].id) {
            model.replacements[index].status = "failed"
            model.replacements[index].selectedForSync = true
            model.replacements[index].error = "The downloaded replacement file is missing. Retry the approved recording or change its link."
        }
    }

    private func progressPercent(in line: String) -> Double? {
        guard let regex = try? NSRegularExpression(pattern: #"\[download\]\s+(\d+(?:\.\d+)?)%"#),
              let match = regex.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)),
              let range = Range(match.range(at: 1), in: line) else { return nil }
        return Double(line[range])
    }

    private func applyRunnerEvent(_ event: [String: Any]) {
        let kind = event["event"] as? String ?? ""
        let playlist = event["playlist"] as? String ?? model.run.currentPlaylist
        if kind == "libraryChanged" { reloadLibraryInventory(); publishState(); return }
        if kind == "libraryChecking" {
            libraryCheck["message"] = "Checking \(playlist)…"
            libraryCheck["playlist"] = playlist
            publishState(); return
        }
        if kind == "libraryError" { libraryCheck["error"] = event["message"]; publishState(); return }
        if kind == "replacementSearchFinished", let path = event["runDirectory"] as? String {
            collectReplacementCandidates(from: URL(fileURLWithPath: path)); persistState(); publishState(); return
        }
        switch kind {
        case "phase":
            model.run.message = event["message"] as? String ?? model.run.message
            libraryCheck["message"] = model.run.message
        case "playlistStart":
            runMetrics.beginPlaylist(playlist)
            model.run.currentPlaylist = playlist
            model.run.playlistStatuses?[playlist] = "syncing"
            model.run.currentTrack = ""
            currentTrackIndex = 0
            currentTrackTotal = event["total"] as? Int ?? 0
            model.run.progressKnown = runMetrics.finishedPlaylistCount > 0
            model.run.finishedPlaylists = runMetrics.finishedPlaylistCount
            model.run.failed = runMetrics.failedCount
            model.run.issues = runMetrics.issues
            model.run.message = "Reading playlist…"
        case "trackStarted":
            model.run.currentPlaylist = playlist
            model.run.currentTrack = event["title"] as? String ?? ""
            currentTrackIndex = event["index"] as? Int ?? 0
            currentTrackTotal = event["total"] as? Int ?? currentTrackTotal
            model.run.progressKnown = false
            updateProgressForCurrentTrack(percent: 0)
            model.run.message = "Downloading a track…"
            let key = playlist + ":" + (event["trackKey"] as? String ?? model.run.currentTrack)
            var tracks = model.run.activeTracks ?? []
            tracks.removeAll { $0.id == key }
            tracks.append(ActiveDownload(id: key, title: model.run.currentTrack, playlist: playlist))
            model.run.activeTracks = tracks
        case "trackProgress":
            let key = playlist + ":" + (event["trackKey"] as? String ?? "")
            if let index = model.run.activeTracks?.firstIndex(where: { $0.id == key }) {
                model.run.activeTracks?[index].progress = min(100, max(0, event["progress"] as? Double ?? 0))
            }
        case "queueProgress":
            model.run.downloadWorkers = event["downloadWorkers"] as? Int
            model.run.maxDownloadWorkers = event["maxDownloadWorkers"] as? Int
            model.run.audioProcessingSlots = event["audioProcessingSlots"] as? Int
            model.run.adaptiveDownloads = event["adaptiveDownloads"] as? Bool
            if let completed = event["completed"] as? Int, let total = event["total"] as? Int, total > 0 {
                let count = max(1, model.run.totalPlaylists)
                model.run.progress = (Double(runMetrics.finishedPlaylistCount) + Double(completed) / Double(total)) / Double(count) * 100
                model.run.progressKnown = true
            }
        case "audioProcessing":
            model.run.message = "Checking audio and matching loudness…"
            let key = playlist + ":" + (event["trackKey"] as? String ?? "")
            if let index = model.run.activeTracks?.firstIndex(where: { $0.id == key }) {
                model.run.activeTracks?[index].phase = "Checking audio"
            }
        case "audioWaveform":
            let key = playlist + ":" + (event["trackKey"] as? String ?? "")
            if let index = model.run.activeTracks?.firstIndex(where: { $0.id == key }),
               let waveform = event["waveform"] as? [Double] {
                model.run.activeTracks?[index].waveform = Array(waveform.prefix(64))
            }
        case "audioAnalysis":
            let fields = ["title", "status", "profile", "loudness", "truePeak", "codec", "sampleRate", "warnings", "eq", "source", "reportID", "playlist", "outputStatus"]
            var results = model.run.audioResults ?? []
            results.append(Dictionary(uniqueKeysWithValues: fields.map { ($0, event[$0] as? String ?? "") }))
            model.run.audioResults = Array(results.suffix(12))
        case "trackFinished":
            let status = event["status"] as? String ?? "failed"
            let title = event["title"] as? String ?? "Track"
            let trackKey = event["trackKey"] as? String ?? title
            model.run.activeTracks?.removeAll { $0.id == playlist + ":" + trackKey }
            if status == "stopped" { publishState(); return }
            runMetrics.recordTrack(
                playlist: playlist,
                key: trackKey,
                title: title,
                status: status,
                message: event["message"] as? String
            )
            model.run.downloaded = runMetrics.downloadedCount
            model.run.skipped = runMetrics.skippedCount
            model.run.failed = runMetrics.failedCount
            model.run.issues = runMetrics.issues
            model.run.playlistStatuses?[playlist] = runMetrics.hasIssues(in: playlist) ? "needs attention" : runMetrics.isPlaylistFinished(playlist) ? "complete" : "syncing"
            if runMetrics.hasIssues(in: playlist) {
                model.run.message = "Some tracks need attention. Other playlists will keep going."
            }
            if let total = event["total"] as? Int, total > 0 {
                let count = max(1, model.run.totalPlaylists)
                let completed = runMetrics.finishedTrackCount(in: playlist)
                model.run.progress = max(model.run.progress, (Double(runMetrics.finishedPlaylistCount) + Double(completed) / Double(total)) / Double(count) * 100)
                model.run.progressKnown = true
            }
        case "playlistFinished", "playlistStopped":
            if kind == "playlistStopped" {
                runMetrics.stopPlaylist(playlist)
                model.run.playlistStatuses?[playlist] = "stopped"
            } else {
                runMetrics.finishPlaylist(playlist)
                model.run.playlistStatuses?[playlist] = runMetrics.hasIssues(in: playlist) ? "needs attention" : "complete"
            }
            model.run.finishedPlaylists = runMetrics.finishedPlaylistCount
            model.run.failed = runMetrics.failedCount
            model.run.issues = runMetrics.issues
            model.run.currentTrack = ""
            if model.run.totalPlaylists > 0 {
                model.run.progress = Double(runMetrics.finishedPlaylistCount) / Double(model.run.totalPlaylists) * 100
                model.run.progressKnown = true
            }
        case "playlistError":
            runMetrics.failPlaylist(playlist, message: event["message"] as? String ?? "Could not read this playlist.")
            model.run.failed = runMetrics.failedCount
            model.run.issues = runMetrics.issues
            model.run.playlistStatuses?[playlist] = "needs attention"
            model.run.message = "Some playlists need attention. Other playlists will keep going."
        default: break
        }
        if kind != "trackProgress" && kind != "queueProgress" { scheduleStateSave() }
        if ["trackProgress", "queueProgress", "audioProcessing", "audioWaveform"].contains(kind) {
            // Progress carries only run state; a large song inventory must not
            // be serialized across the native bridge several times per second.
            if let run = statePayload()["run"] as? [String: Any] {
                webView?.callAsyncJavaScript("window.receiveLibraryProgress(run)", arguments: ["run": run], in: nil, in: .page) { _ in }
            }
        } else { publishState() }
    }

    private func updateProgressForCurrentTrack(percent: Double) {
        if replacementBatchTotal > 0 {
            let finished = Double(model.run.downloaded + model.run.failed)
            model.run.progress = (finished + min(100, max(0, percent)) / 100) / Double(replacementBatchTotal) * 100
            model.run.progressKnown = true
            return
        }
        guard model.run.totalPlaylists > 0, currentTrackTotal > 0, currentTrackIndex > 0 else { return }
        let finishedPlaylists = Double(runMetrics.finishedPlaylistCount)
        let trackFraction = (Double(currentTrackIndex - 1) + min(100, max(0, percent)) / 100.0) / Double(currentTrackTotal)
        model.run.progress = min(100, (finishedPlaylists + trackFraction) / Double(model.run.totalPlaylists) * 100)
        model.run.progressKnown = percent > 0 || currentTrackIndex > 1 || runMetrics.finishedPlaylistCount > 0
    }

    private func processFinished(_ process: Process, isReplacement: Bool, candidate: Replacement?) {
        defer { advanceLibraryQueue() }
        activePipe?.fileHandleForReading.readabilityHandler = nil
        activeProcess = nil
        activePipe = nil
        if !outputBuffer.isEmpty { processOutputLine(outputBuffer); outputBuffer = "" }

        if let operation = libraryOperation {
            finishLibraryOperation(operation, status: process.terminationStatus)
            return
        }

        if isReplacement, let candidate, let index = model.replacements.firstIndex(where: { $0.id == candidate.id }) {
            let succeeded = replacementDownloadSucceeded(terminationStatus: process.terminationStatus)
            if !succeeded, stopFile.map({ FileManager.default.fileExists(atPath: $0.path) }) == true {
                model.replacements[index].status = "pending"
                model.replacements[index].error = nil
            } else {
                recordReplacementResult(index: index, error: succeeded ? nil : "The replacement could not be downloaded. You can select it and retry.")
            }
            startNextApprovedReplacement()
            return
        } else {
            model.run.active = false
            model.run.activeTracks = []
            model.run.downloaded = runMetrics.downloadedCount
            model.run.skipped = runMetrics.skippedCount
            model.run.failed = runMetrics.failedCount
            model.run.finishedPlaylists = runMetrics.finishedPlaylistCount
            model.run.issues = runMetrics.issues
            if stopFile.map({ FileManager.default.fileExists(atPath: $0.path) }) == true || process.terminationStatus == 130 {
                model.run.status = "stopped"
                model.run.message = "Stopped safely after active tracks finished. Completed music is saved."
            } else if model.run.status == "ready" || model.run.status == "running" {
                model.run.status = process.terminationStatus == 0 ? "success" : "issues"
                model.run.message = process.terminationStatus == 0 ? "Your library is up to date." : "Some tracks need attention. Completed music is saved."
            } else if model.run.status == "success" {
                model.run.message = "Your library is up to date."
            }
            if process.terminationStatus != 0, model.run.status != "stopped", runMetrics.failedCount == 0 {
                let pendingPlaylist = model.run.playlistStatuses?.keys.sorted().first {
                    let status = model.run.playlistStatuses?[$0]
                    return status == "waiting" || status == "syncing"
                }
                let affectedPlaylist = model.run.currentPlaylist.isEmpty ? pendingPlaylist : model.run.currentPlaylist
                if let affectedPlaylist {
                    model.run.playlistStatuses?[affectedPlaylist] = "needs attention"
                }
                model.run.failed = 1
                model.run.issues = [latestRunnerFailureIssue() ?? "The sync stopped before a playlist could finish. Check the run log for details."]
            }
            if model.run.status == "stopped" {
                for name in Array(model.run.playlistStatuses?.keys ?? Dictionary<String, String>().keys) where model.run.playlistStatuses?[name] == "waiting" {
                    model.run.playlistStatuses?[name] = "not started"
                }
            }
            collectReplacementCandidates()
            model.run.finishPlaylistStatuses()
            if let stopFile { try? FileManager.default.removeItem(at: stopFile) }
            self.stopFile = nil
        }
        AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
        persistState()
        publishState()
    }

    private func latestRunnerFailureIssue() -> String? {
        let latestRun = latestRunPointer
        guard let runPath = try? String(contentsOf: latestRun, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
              !runPath.isEmpty else { return nil }
        let summary = URL(fileURLWithPath: runPath).appendingPathComponent("error_summary.txt")
        guard let contents = try? String(contentsOf: summary, encoding: .utf8) else { return nil }
        for line in contents.split(whereSeparator: \.isNewline) {
            if let marker = line.range(of: "]: ") {
                let message = String(line[marker.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
                if !message.isEmpty { return message }
            }
            let message = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if !message.isEmpty { return message }
        }
        return nil
    }

    private func replacementDownloadSucceeded(terminationStatus: Int32) -> Bool {
        guard terminationStatus == 0,
              let summaryURL = findReplacementSummaryURL(),
              let summary = try? String(contentsOf: summaryURL, encoding: .utf8) else { return false }
        let fields = Dictionary(uniqueKeysWithValues: summary.split(whereSeparator: \.isNewline).compactMap { line -> (String, String)? in
            guard let separator = line.firstIndex(of: "=") else { return nil }
            return (String(line[..<separator]), String(line[line.index(after: separator)...]))
        })
        return fields["approved_rows"] == "1"
            && fields["successful_downloads"] == "1"
            && fields["failures"] == "0"
            && fields["dry_run"] == "false"
    }

    private func findReplacementSummaryURL() -> URL? {
        let manager = FileManager.default
        if let summaryURL = replacementSummaryURL, let root = activeReplacementDirectory {
            let rootPath = root.standardizedFileURL.path + "/"
            if summaryURL.standardizedFileURL.path.hasPrefix(rootPath), manager.fileExists(atPath: summaryURL.path) {
                return summaryURL
            }
        }
        guard let root = activeReplacementDirectory,
              let children = try? manager.contentsOfDirectory(at: root, includingPropertiesForKeys: [.isDirectoryKey]) else { return nil }
        for child in children.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let name = child.lastPathComponent
            guard name.hasPrefix("drm-download-") || name.hasPrefix("youtube-replacement-download-") else { continue }
            let summary = child.appendingPathComponent("summary.txt")
            if manager.fileExists(atPath: summary.path) { return summary }
        }
        return nil
    }

    private func requestStop() {
        guard isLibraryBusy, let stopFile else { return }
        do {
            try FileManager.default.createDirectory(at: stopFile.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data("cancel\n".utf8).write(to: stopFile, options: .atomic)
            pendingSyncIDs.removeAll()
            priorityTracks.removeAll()
            if model.run.active { model.run.message = "Stopping downloads…" }
            if libraryOperation != nil { libraryCheck["message"] = "Stopping current work…" }
            publishState()
        } catch {
            quitAfterStop = false
            notice(error: "Could not request a stop: \(error.localizedDescription)")
        }
    }

    private func collectReplacementCandidates(from directory: URL? = nil) {
        let latest = latestRunPointer
        let runPath = directory?.path ?? ((try? String(contentsOf: latest, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)) ?? "")
        guard !runPath.isEmpty else { return }
        let runURL = URL(fileURLWithPath: runPath)
        for (kind, filename) in [("drm", "drm_replacements.tsv"), ("youtube", "youtube_replacements.tsv")] {
            let file = runURL.appendingPathComponent(filename)
            guard let text = try? String(contentsOf: file, encoding: .utf8) else { continue }
            let rows = parseTSV(text)
            guard let headers = rows.first else { continue }
            for values in rows.dropFirst() {
                let fields = Dictionary(uniqueKeysWithValues: headers.enumerated().map { (headerIndex, header) in
                    (header, headerIndex < values.count ? values[headerIndex] : "")
                })
                let recordedTitle = fields[kind == "drm" ? "soundcloud_title" : "youtube_title"] ?? ""
                let originalTitle = recordedTitle.isEmpty ? "Unavailable track" : recordedTitle
                let originalURL = kind == "drm" ? (fields["soundcloud_url"] ?? "") : (fields["youtube_url"] ?? "")
                let replacementURL = kind == "drm" ? (fields["youtube_url"] ?? "") : (fields["replacement_url"] ?? fields["youtube_candidate_url"] ?? "")
                let playlist = fields["playlist"] ?? "Playlist"
                if kind == "drm", let sourceID = fields["soundcloud_id"] {
                    runMetrics.updateFailedTrackMetadata(
                        playlist: playlist,
                        sourceID: sourceID,
                        title: originalTitle,
                        replacementAvailable: !replacementURL.isEmpty
                    )
                }
                let sourceID = fields[kind == "drm" ? "soundcloud_id" : "youtube_id"] ?? ""
                let sourceIdentity = originalURL.isEmpty ? "\(kind):\(sourceID)" : originalURL
                let id = replacementID(kind: kind, playlist: playlist, originalURL: sourceIdentity, candidateURL: replacementURL)
                guard !model.replacements.contains(where: {
                    let oldID = $0.fields[kind == "drm" ? "soundcloud_id" : "youtube_id"] ?? ""
                    let sameSource = !sourceID.isEmpty ? oldID == sourceID : !originalURL.isEmpty && $0.originalURL == originalURL
                    return $0.id == id || ($0.kind == kind && $0.playlist == playlist && sameSource && ($0.candidateURL == replacementURL || replacementURL.isEmpty))
                }) else { continue }
                let candidate = Replacement(
                    id: id,
                    kind: kind,
                    title: originalTitle,
                    playlist: playlist,
                    originalURL: originalURL,
                    candidateURL: replacementURL,
                    candidateTitle: kind == "drm" ? (fields["youtube_title"] ?? "") : (fields["replacement_title"] ?? fields["youtube_candidate_title"] ?? ""),
                    candidateService: kind == "drm" ? "YouTube" : (fields["replacement_service"] ?? ""),
                    notes: fields["notes"] ?? fields["youtube_error"] ?? "",
                    status: "pending",
                    reviewFile: file.path,
                    fields: fields,
                    headers: headers,
                    error: nil
                )
                model.replacements.insert(candidate, at: 0)
            }
        }
        if !runMetrics.issues.isEmpty {
            model.run.issues = runMetrics.issues
        }
    }

    private func replacementID(kind: String, playlist: String, originalURL: String, candidateURL: String) -> String {
        let identity = [kind, playlist, originalURL, candidateURL].joined(separator: "\u{0}")
        let digest = SHA256.hash(data: Data(identity.utf8))
        return "\(kind):" + digest.map { String(format: "%02x", $0) }.joined()
    }

    private func setReplacementApproval(id: String, approved: Bool) {
        guard !isLibraryBusy, let index = model.replacements.firstIndex(where: { $0.id == id }) else { return }
        let candidate = model.replacements[index]
        guard candidate.canBeApproved else { return }
        let previous = model.replacements[index].selectedForSync
        model.replacements[index].selectedForSync = approved
        if !persistState() { model.replacements[index].selectedForSync = previous }
        publishState()
    }

    private func saveReplacementLink(_ body: [String: Any]) {
        guard !isLibraryBusy, let index = model.replacements.firstIndex(where: { $0.id == body["id"] as? String }),
              ["pending", "failed"].contains(model.replacements[index].status) else { return }
        let link = (body["url"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard let service = PlaylistValidation.replacementService(link, kind: model.replacements[index].kind) else {
            notice(error: "Enter a direct YouTube video link\(model.replacements[index].kind == "drm" ? "." : ", SoundCloud song link or Bandcamp track link.")"); return
        }
        let previous = model.replacements[index]
        var updated = previous
        updated.candidateURL = link
        updated.candidateTitle = "Manually supplied link"
        updated.candidateService = service == "youtube" ? "YouTube" : service == "soundcloud" ? "SoundCloud" : "Bandcamp"
        updated.selectedForSync = false; updated.status = "pending"; updated.error = nil
        updated.notes = "Link supplied manually. Listen and confirm the recording before approving. Download checks source metadata and compares duration when both durations are known."
        let title = (body["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !title.isEmpty {
            updated.title = title
            updated.fields[updated.kind == "drm" ? "soundcloud_title" : "youtube_title"] = title
        }
        updated.fields[updated.kind == "drm" ? "youtube_url" : "replacement_url"] = link
        updated.fields["approval"] = "PENDING"
        if updated.kind == "youtube" { updated.fields["replacement_service"] = service }
        for key in updated.fields.keys where !updated.headers.contains(key) { updated.headers.append(key) }
        model.replacements[index] = updated
        if !persistState() { model.replacements[index] = previous; publishState(); return }
        publishState(); notice(message: "Replacement link saved. Review it, then approve when ready.")
    }

    private func setAllReplacementApprovals(approved: Bool, ids: [String]? = nil) {
        guard !isLibraryBusy else { return }
        let previous = model.replacements
        let requested = ids.map { Set($0) }
        for index in model.replacements.indices where model.replacements[index].canBeApproved && (requested == nil || requested!.contains(model.replacements[index].id)) {
            model.replacements[index].selectedForSync = approved
        }
        if !persistState() { model.replacements = previous }
        publishState()
    }

    private func syncApprovedReplacements() {
        guard !isLibraryBusy else { return }
        guard isReadyToSync else { notice(error: "Choose a music folder and check the downloader tools first."); return }
        guard hasMusicDiskSpace() else { return }
        replacementQueue = model.replacements.filter {
            $0.selectedForSync == true && $0.canBeApproved
        }
        guard !replacementQueue.isEmpty else { notice(message: "Check the songs you approve before syncing."); return }
        replacementBatchTotal = replacementQueue.count
        let playlists = Set(replacementQueue.map { $0.playlist })
        model.run = RunState(active: true, status: "running", message: "Syncing \(replacementBatchTotal) approved songs…", progressKnown: true, totalPlaylists: playlists.count)
        model.run.issues = []
        model.run.playlistStatuses = Dictionary(uniqueKeysWithValues: playlists.map { ($0, "waiting") })
        stopFile = supportDirectory.appendingPathComponent("runs/stop-\(UUID().uuidString).flag")
        startNextApprovedReplacement()
    }

    private func startNextApprovedReplacement() {
        let stopped = stopFile.map { FileManager.default.fileExists(atPath: $0.path) } == true
        guard !replacementQueue.isEmpty, !stopped else {
            replacementQueue = []
            replacementBatchTotal = 0
            model.run.active = false
            model.run.status = stopped ? "stopped" : (model.run.failed == 0 ? "success" : "issues")
            model.run.message = stopped ? "Stopped. Remaining approvals are saved." : "Approved songs finished: \(model.run.downloaded) saved, \(model.run.failed) need attention."
            model.run.currentTrack = ""
            if !stopped { model.run.progress = 100 }
            model.run.finishPlaylistStatuses()
            if let stopFile { try? FileManager.default.removeItem(at: stopFile) }
            stopFile = nil
            AccountAuthentication.cleanRuntime(accountRuntimeDirectory)
            persistState(); publishState()
            if !quitAfterStop { startLibraryOperation(mode: "reconcile") }
            advanceLibraryQueue()
            return
        }
        var candidate = replacementQueue.removeFirst()
        guard let index = model.replacements.firstIndex(where: { $0.id == candidate.id }), let library = libraryURL else { return }
        candidate.status = "approved"
        candidate.error = nil
        model.replacements[index] = candidate
        model.run.currentPlaylist = candidate.playlist
        model.run.currentTrack = candidate.title
        model.run.message = "Syncing approved song \(replacementBatchTotal - replacementQueue.count) of \(replacementBatchTotal)…"
        if model.run.playlistStatuses?[candidate.playlist] != "needs attention" { model.run.playlistStatuses?[candidate.playlist] = "syncing" }
        activeReplacementDirectory = nil
        replacementSummaryURL = nil
        persistState(); publishState()
        do {
            let reviewDirectory = supportDirectory.appendingPathComponent("reviews/\(UUID().uuidString)", isDirectory: true)
            try FileManager.default.createDirectory(at: reviewDirectory, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: libraryArchiveDirectory, withIntermediateDirectories: true)
            activeReplacementDirectory = reviewDirectory
            let staged = reviewDirectory.appendingPathComponent("review.tsv")
            let attemptArchive = reviewDirectory.appendingPathComponent("archive.txt")
            activeReplacementArchive = attemptArchive
            var row = candidate.fields
            row["approval"] = "APPROVED"
            try writeTSV(headers: candidate.headers, rows: [row], to: staged)
            let scriptName = candidate.kind == "drm" ? "download_drm_replacements.sh" : "download_youtube_replacements.sh"
            let script = codeDirectory.appendingPathComponent(scriptName)
            var args = ["--file", staged.path, "--target-directory", library.path, "--archive-file", attemptArchive.path, "--yt-dlp", ytDlpPath]
            if candidate.kind == "youtube" { args += ["--limit", "1"] }
            try startProcess(script: script, arguments: args, isReplacement: true, candidate: candidate)
        } catch {
            recordReplacementResult(index: index, error: error.localizedDescription)
            DispatchQueue.main.async { [weak self] in self?.startNextApprovedReplacement() }
        }
    }

    private func recordReplacementResult(index: Int, error: String?) {
        let candidate = model.replacements[index]
        model.replacements[index].status = error == nil ? "downloaded" : "failed"
        model.replacements[index].selectedForSync = error != nil
        model.replacements[index].error = error
        if let error {
            model.run.failed += 1
            model.run.issues?.append("\(candidate.playlist) · \(candidate.title): \(error)")
            model.run.playlistStatuses?[candidate.playlist] = "needs attention"
        } else {
            model.run.downloaded += 1
            if let archive = activeReplacementArchive, FileManager.default.fileExists(atPath: archive.path) {
                do { try mergeOrMoveArchive(from: archive, to: libraryArchiveDirectory.appendingPathComponent("desktop-replacements.txt")) }
                catch { model.run.issues?.append("Replacement history could not be saved: \(error.localizedDescription)") }
            }
        }
        if !replacementQueue.contains(where: { $0.playlist == candidate.playlist }) {
            model.run.finishedPlaylists = min(model.run.totalPlaylists, model.run.finishedPlaylists + 1)
            if model.run.playlistStatuses?[candidate.playlist] != "needs attention" { model.run.playlistStatuses?[candidate.playlist] = "complete" }
        }
        model.run.progress = min(100, Double(model.run.downloaded + model.run.failed) / Double(max(1, replacementBatchTotal)) * 100)
        activeReplacementDirectory = nil
        activeReplacementArchive = nil
        replacementSummaryURL = nil
        persistState(); publishState()
    }

    private func declineReplacement(id: String) {
        guard !isLibraryBusy else { return }
        guard let index = model.replacements.firstIndex(where: { $0.id == id }) else { return }
        let previous = model.replacements[index]
        model.replacements[index].status = "rejected"
        model.replacements[index].selectedForSync = false
        if !persistState() { model.replacements[index] = previous }
        publishState()
    }

    private func writeTSV(headers: [String], rows: [[String: String]], to path: URL) throws {
        func escape(_ field: String) -> String {
            if field.contains("\t") || field.contains("\n") || field.contains("\r") || field.contains("\"") {
                return "\"" + field.replacingOccurrences(of: "\"", with: "\"\"") + "\""
            }
            return field
        }
        let lines = [headers.map(escape).joined(separator: "\t")] + rows.map { row in headers.map { escape(row[$0] ?? "") }.joined(separator: "\t") }
        try (lines.joined(separator: "\n") + "\n").write(to: path, atomically: true, encoding: .utf8)
    }

    private func parseTSV(_ input: String) -> [[String]] {
        var rows: [[String]] = []
        var row: [String] = []
        var field = ""
        var quoted = false
        let characters = Array(input)
        var index = 0
        while index < characters.count {
            let character = characters[index]
            if quoted {
                if character == "\"" {
                    if index + 1 < characters.count && characters[index + 1] == "\"" { field.append("\""); index += 1 }
                    else { quoted = false }
                } else { field.append(character) }
            } else if character == "\"" && field.isEmpty {
                quoted = true
            } else if character == "\t" {
                row.append(field); field = ""
            } else if character == "\n" || character == "\r" {
                row.append(field); field = ""
                if row.contains(where: { !$0.isEmpty }) { rows.append(row) }
                row = []
                if character == "\r" && index + 1 < characters.count && characters[index + 1] == "\n" { index += 1 }
            } else { field.append(character) }
            index += 1
        }
        if !field.isEmpty || !row.isEmpty { row.append(field); rows.append(row) }
        return rows
    }

    private func archiveFilename(for playlist: SourcePlaylist) -> String {
        let source = "\(playlist.service.archiveService)__\(playlist.name)".lowercased()
        var output = ""
        var previousUnderscore = false
        for scalar in source.unicodeScalars {
            if CharacterSet.alphanumerics.contains(scalar) || scalar == "." || scalar == "_" || scalar == "-" {
                output.unicodeScalars.append(scalar)
                previousUnderscore = false
            } else if !previousUnderscore {
                output.append("_")
                previousUnderscore = true
            }
        }
        output = output.trimmingCharacters(in: CharacterSet(charactersIn: "_."))
        return (output.isEmpty ? "playlist" : output) + ".txt"
    }

    private func resolveDependencies() {
        let resourceRuntime = Bundle.main.resourceURL!.appendingPathComponent("runtime/bin", isDirectory: true)
        let pathCandidates = [
            "/opt/homebrew/bin", "/usr/local/bin", "/opt/miniconda3/bin",
            "/Library/Developer/CommandLineTools/usr/bin", "/usr/bin", "/bin"
        ] + (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":").map(String.init)
        pythonPath = resolveExecutable("python3", resourceRuntime: resourceRuntime, directories: pathCandidates)
        ytDlpPath = resolveExecutable("yt-dlp", resourceRuntime: resourceRuntime, directories: pathCandidates)
        ffmpegPath = resolveExecutable("ffmpeg", resourceRuntime: resourceRuntime, directories: pathCandidates)
        quickJSPath = resolveExecutable("qjs", resourceRuntime: resourceRuntime, directories: pathCandidates)
        dependencyIssues = []
        if pythonPath.isEmpty || !pythonCanImportRequiredPackages() { dependencyIssues.append("Python media helpers") }
        if ytDlpPath.isEmpty { dependencyIssues.append("yt-dlp") }
        if ffmpegPath.isEmpty { dependencyIssues.append("FFmpeg") }
        if quickJSPath.isEmpty { dependencyIssues.append("YouTube compatibility tools") }
    }

    private func resolveExecutable(_ name: String, resourceRuntime: URL, directories: [String]) -> String {
        let bundled = resourceRuntime.appendingPathComponent(name).path
        if FileManager.default.isExecutableFile(atPath: bundled) { return bundled }
        for directory in directories {
            let candidate = URL(fileURLWithPath: directory).appendingPathComponent(name).path
            if FileManager.default.isExecutableFile(atPath: candidate) { return candidate }
        }
        return ""
    }

    private func pythonCanImportRequiredPackages() -> Bool {
        guard !pythonPath.isEmpty else { return false }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: pythonPath)
        process.arguments = ["-B", "-c", "import ssl, hashlib, certifi, mutagen, requests, urllib3, websockets, yt_dlp, yt_dlp_ejs"]
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        if let bundledPythonHome {
            environment["PYTHONHOME"] = bundledPythonHome
            environment.removeValue(forKey: "PYTHONPATH")
        } else if let userSite = pythonUserSitePath() {
            environment["PYTHONPATH"] = userSite
        }
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do { try process.run(); process.waitUntilExit(); return process.terminationStatus == 0 }
        catch { return false }
    }

    private func prepareSupportFolders() {
        let manager = FileManager.default
        for path in ["logs", "logs/runs", "libraries", ".playlist-archives", "reviews", "runs"] {
            try? manager.createDirectory(at: supportDirectory.appendingPathComponent(path, isDirectory: true), withIntermediateDirectories: true)
        }
    }

    private func loadState() {
        let stateURL = supportDirectory.appendingPathComponent("settings.json")
        guard let data = try? Data(contentsOf: stateURL), let loaded = try? JSONDecoder().decode(PersistedState.self, from: data) else { return }
        model = loaded
        let migratedDownloadSettings = model.preferences?.autoParallelDownloads == true && model.preferences?.parallelDownloads == 12
        if migratedDownloadSettings { model.preferences?.parallelDownloads = 24 }
        if model.preferences?.audioQCVersion == nil {
            audioMigrationNotice = true
            if model.preferences == nil { model.preferences = SyncPreferences() }
            if model.preferences?.audioProfile == "balanced" { model.preferences?.audioProfile = "loudness" }
            model.preferences?.audioQCVersion = 1
            model.run.message = "Audio QC defaults updated: EQ is off and loudness matching preserves dynamics. Existing music is unchanged."
            persistState()
        }
        let migratedAudioSettings = (model.preferences?.audioSettingsVersion ?? 0) < 1
        if migratedAudioSettings {
            if model.preferences?.targetLoudness == -16 {
                model.preferences?.targetLoudness = -10
                audioMigrationNotice = true
            }
            model.preferences?.audioSettingsVersion = 1
        }
        var migratedLibraryState = false
        if model.libraryStateVersion == nil {
            model.libraryStateVersion = 1
            model.legacyLogLibraryID = libraryStateDirectory?.lastPathComponent
            migratedLibraryState = true
        }
        if model.run.status == "success" {
            model.run.message = "Your library is up to date."
        }
        var recoveredInterruptedWork = false
        if !model.run.active,
           !model.run.currentPlaylist.isEmpty,
           !model.playlists.contains(where: { $0.name == model.run.currentPlaylist }) {
            model.run = RunState()
            recoveredInterruptedWork = true
        }
        if model.run.active {
            model.run.active = false
            model.run.status = "stopped"
            model.run.message = "The app closed during the last sync. Completed tracks remain saved; run it again to continue."
            recoveredInterruptedWork = true
        }
        for index in model.replacements.indices where model.replacements[index].status == "approved" {
            model.replacements[index].status = "failed"
            model.replacements[index].error = "The previous replacement attempt did not finish. Review and retry it."
            model.run.status = "issues"
            model.run.message = "A replacement attempt did not finish. Review and retry it."
            model.run.failed = 1
            recoveredInterruptedWork = true
        }
        if !model.run.active {
            model.run.activeTracks = []
            let previous = model.run.playlistStatuses
            model.run.finishPlaylistStatuses()
            recoveredInterruptedWork = recoveredInterruptedWork || previous != model.run.playlistStatuses
        }
        if recoveredInterruptedWork || migratedLibraryState || migratedDownloadSettings || migratedAudioSettings { persistState() }
    }

    private func scheduleStateSave() {
        guard pendingStateSave == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            self?.pendingStateSave = nil
            self?.persistState()
        }
        pendingStateSave = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3, execute: work)
    }

    @discardableResult
    private func persistState() -> Bool {
        pendingStateSave?.cancel(); pendingStateSave = nil
        do {
            try FileManager.default.createDirectory(at: supportDirectory, withIntermediateDirectories: true)
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            try encoder.encode(model).write(to: supportDirectory.appendingPathComponent("settings.json"), options: .atomic)
            return true
        } catch {
            NSLog("Could not save Playlist Sync settings: %@", error.localizedDescription)
            notice(error: "Settings could not be saved. Check free space and folder access, then try again.")
            return false
        }
    }

    private func statePayload() -> [String: Any] {
        [
            "capabilities": ["playlistLibrary": true, "audioQC": true, "automaticSync": true],
            "inventory": libraryInventory,
            "libraryCheck": libraryCheck,
            "accounts": (model.accounts ?? AccountSettings()).statusPayload,
            "preferences": (model.preferences ?? SyncPreferences()).payload,
            "playlistSort": model.playlistSort ?? "name",
            "libraryPath": model.libraryPath as Any? ?? NSNull(),
            "playlists": model.playlists.map { ["id": $0.id, "name": $0.name, "title": $0.title ?? "", "url": $0.url, "service": $0.service.rawValue, "sources": $0.sourcePayload, "addedAt": $0.addedAt ?? ""] },
            "replacements": model.replacements.map { item -> [String: Any] in
                ["id": item.id, "kind": item.kind, "title": item.title, "playlist": item.playlist,
                 "originalURL": item.originalURL, "candidateURL": item.candidateURL,
                 "candidateTitle": item.candidateTitle, "candidateService": item.candidateService,
                 "sourceID": item.fields[item.kind == "drm" ? "soundcloud_id" : "youtube_id"] ?? "",
                 "inventoryTrackID": item.fields["inventory_track_id"] ?? "",
                 "sourcePlaylistURL": item.fields["source_playlist_url"] ?? item.fields["source_url"] ?? "",
                 "notes": item.error ?? item.notes, "status": item.status, "selectedForSync": item.selectedForSync == true]
            },
            "run": ["active": model.run.active, "status": model.run.status, "message": model.run.message,
                    "currentPlaylist": model.run.currentPlaylist, "currentTrack": model.run.currentTrack,
                    "progressKnown": model.run.progressKnown, "progress": model.run.progress,
                    "downloaded": model.run.downloaded, "skipped": model.run.skipped, "failed": model.run.failed,
                    "issues": model.run.issues ?? [], "playlistStatuses": model.run.playlistStatuses ?? [:],
                    "soundcloudAudio": model.run.soundcloudAudio ?? [],
                    "activeTracks": (model.run.activeTracks ?? []).map { ["id": $0.id, "title": $0.title, "playlist": $0.playlist, "progress": $0.progress, "phase": $0.phase ?? "Downloading"] as [String: Any] },
                    "audioResults": model.run.audioResults ?? []],
            "dependencies": ["ready": isReadyToSync, "missing": dependencyIssues]
        ]
    }

    private func publishState() {
        guard webView != nil else { return }
        guard !statePublicationScheduled else { return }
        statePublicationScheduled = true
        // Drain each native event batch before sending its latest state. This
        // preserves every metric while avoiding one full bridge snapshot per log line.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.statePublicationScheduled = false
            self.webView?.callAsyncJavaScript("window.receiveState(state)", arguments: ["state": self.statePayload()], in: nil, in: .page) { _ in }
        }
    }

    private func notice(message: String? = nil, error: String? = nil) {
        var value: [String: String] = [:]
        if let message { value["message"] = message }
        if let error { value["error"] = error }
        webView?.callAsyncJavaScript("window.receiveNotice(notice)", arguments: ["notice": value], in: nil, in: .page) { _ in }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if url.isFileURL { decisionHandler(.allow); return }
        if ["https", "http"].contains(url.scheme?.lowercased() ?? "") { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }
}
