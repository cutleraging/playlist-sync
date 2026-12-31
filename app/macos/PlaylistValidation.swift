import Foundation

final class PlaylistAccessCheck {
    let process = Process()
    private let lock = NSLock()
    private var cancelled = false

    func start() throws -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard !cancelled else { return false }
        try process.run()
        return true
    }

    func cancel() {
        lock.lock(); defer { lock.unlock() }
        cancelled = true
        if process.isRunning { process.terminate() }
    }
}

enum PlaylistValidation {
    static func replacementService(_ value: String, kind: String) -> String? {
        guard let url = URLComponents(string: value), ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
              url.user == nil, url.password == nil, let host = url.host?.lowercased() else { return nil }
        let parts = url.path.split(separator: "/")
        let video = host == "youtu.be" ? parts.first.map(String.init) : url.queryItems?.first(where: { $0.name == "v" })?.value
        if ["youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"].contains(host),
           let video, video.range(of: #"^[A-Za-z0-9_-]{11}$"#, options: .regularExpression) != nil,
           host == "youtu.be" || url.path == "/watch" { return "youtube" }
        guard kind == "youtube" else { return nil }
        if ["soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"].contains(host), parts.count == 2,
           !["sets", "tracks"].contains(String(parts[0])), parts[1] != "sets" { return "soundcloud" }
        if host.hasSuffix(".bandcamp.com"), parts.count == 2, parts[0] == "track" { return "bandcamp" }
        return nil
    }

    static func defaultFolderName(_ title: String) -> String {
        var name = title.precomposedStringWithCanonicalMapping
            .replacingOccurrences(of: #"[<>:"/\\|?*\x00-\x1f]"#, with: "-", options: .regularExpression)
            .components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: " ")
            .trimmingCharacters(in: CharacterSet(charactersIn: " .-"))
        while name.count > 80 || name.utf8.count > 180 { name.removeLast() }
        if name.isEmpty { name = "Playlist" }
        let device = name.components(separatedBy: ".")[0].trimmingCharacters(in: .whitespaces).uppercased()
        let reserved = ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
            + ["COM", "LPT"].flatMap { prefix in "123456789¹²³".map { prefix + String($0) } }
        if reserved.contains(device) || ["logs", "code", "rekordbox"].contains(name.lowercased()) { name = "Playlist - " + name }
        while name.count > 80 || name.utf8.count > 180 { name.removeLast() }
        return name
    }

    private static let networkFailureMarkers = [
        "failed to resolve",
        "temporary failure in name resolution",
        "nodename nor servname",
        "name or service not known",
        "network is unreachable",
        "connection timed out",
        "connection timeout",
        "timed out",
        "connection reset",
        "failed to establish a new connection",
        "max retries exceeded with url",
        "connection refused",
        "could not connect to server",
        "couldn't connect to server",
    ]

    static func errorMessage(for output: String) -> String {
        let normalizedOutput = output.lowercased()
        if networkFailureMarkers.contains(where: normalizedOutput.contains) {
            return "Could not reach the music service. Check your internet connection and try again."
        }
        return "Could not verify this playlist. Check the link and your access settings in Accounts."
    }
}
