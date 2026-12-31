import Foundation

enum SoundCloudAudioQuality {
    static func read(_ line: String) -> String? {
        guard line.hasPrefix("APP_AUDIO\t"), let data = String(line.dropFirst(10)).data(using: .utf8),
              let audio = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              (audio["extractor_key"] as? String)?.lowercased() == "soundcloud" else { return nil }
        let rawCodec = audio["acodec"] as? String ?? ""
        let ext = audio["ext"] as? String ?? ""
        let codec: String
        if rawCodec.hasPrefix("mp4a") || rawCodec == "aac" { codec = "AAC" }
        else if rawCodec.lowercased().contains("opus") || ext == "opus" { codec = "Opus" }
        else if rawCodec == "mp3" || ext == "mp3" { codec = "MP3" }
        else { codec = "Codec not reported" }
        let bitrate = (audio["abr"] as? NSNumber)?.doubleValue ?? 0
        var parts = [codec, bitrate > 0 && bitrate < 100_000 ? "\(Int(bitrate.rounded())) kbps" : "Bitrate not reported"]
        if let rate = (audio["asr"] as? NSNumber)?.doubleValue, rate > 0 && rate < 1_000_000 {
            parts.append(String(format: "%g kHz", rate / 1000))
        }
        if (audio["format_note"] as? String)?.lowercased() == "premium" { parts.append("Premium stream") }
        if (audio["format_id"] as? String)?.lowercased().contains("preview") == true { parts.append("Preview only") }
        let title = (audio["title"] as? String ?? "Track").prefix(200)
        return "\(title) — " + parts.joined(separator: " · ")
    }
}

struct RunMetrics {
    private struct TrackOutcome {
        var playlist: String
        var key: String
        var title: String
        var status: String
        var message: String?
    }

    private var tracks: [String: TrackOutcome] = [:]
    private var playlistErrors: [String: String] = [:]
    private var completedPlaylists: Set<String> = []

    var downloadedCount: Int { tracks.values.filter { $0.status == "downloaded" }.count }
    var skippedCount: Int { tracks.values.filter { $0.status == "skipped" }.count }
    var failedCount: Int {
        tracks.values.filter { $0.status == "failed" }.count + playlistErrors.count
    }
    var finishedPlaylistCount: Int { completedPlaylists.count }

    func isPlaylistFinished(_ playlist: String) -> Bool { completedPlaylists.contains(playlist) }
    func finishedTrackCount(in playlist: String) -> Int { tracks.values.filter { $0.playlist == playlist }.count }

    var issues: [String] {
        let trackIssues = tracks.values
            .filter { $0.status == "failed" }
            .sorted { ($0.playlist, $0.key) < ($1.playlist, $1.key) }
            .map { "\($0.playlist) · \($0.title): \($0.message ?? "Could not download this track.")" }
        let playlistIssues = playlistErrors.keys.sorted().map { "\($0): \(playlistErrors[$0] ?? "Could not read the playlist.")" }
        return trackIssues + playlistIssues
    }

    mutating func beginPlaylist(_ playlist: String) {
        completedPlaylists.remove(playlist)
        playlistErrors.removeValue(forKey: playlist)
    }

    mutating func recordTrack(playlist: String, key: String, title: String, status: String, message: String?) {
        let identity = "\(playlist)\u{0}\(key)"
        let previous = tracks[identity]
        if previous?.status == "downloaded" && status != "downloaded" { return }
        tracks[identity] = TrackOutcome(playlist: playlist, key: key, title: title, status: status, message: message)
    }

    mutating func updateFailedTrackMetadata(
        playlist: String,
        sourceID: String,
        title: String,
        replacementAvailable: Bool
    ) {
        guard !sourceID.isEmpty else { return }
        let resolvedTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
        let matchingIdentities = tracks.keys.filter { identity in
            guard let track = tracks[identity] else { return false }
            return track.playlist == playlist && track.status == "failed" && track.key.hasSuffix(":\(sourceID)")
        }
        for identity in matchingIdentities {
            guard var track = tracks[identity] else { continue }
            if !resolvedTitle.isEmpty {
                track.title = resolvedTitle
            } else if track.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || track.title == sourceID {
                track.title = "SoundCloud track \(sourceID)"
            }
            if track.message?.localizedCaseInsensitiveContains("DRM protected") == true {
                track.message = replacementAvailable
                    ? "SoundCloud DRM protection prevented this download. A YouTube replacement is ready for your review."
                    : "SoundCloud DRM protection prevented this download, and no replacement was found."
            }
            tracks[identity] = track
        }
    }

    mutating func finishPlaylist(_ playlist: String) {
        completedPlaylists.insert(playlist)
    }

    mutating func stopPlaylist(_ playlist: String) {
        completedPlaylists.remove(playlist)
    }

    mutating func failPlaylist(_ playlist: String, message: String) {
        playlistErrors[playlist] = message
        completedPlaylists.remove(playlist)
    }

    func hasIssues(in playlist: String) -> Bool {
        playlistErrors[playlist] != nil || tracks.values.contains { $0.playlist == playlist && $0.status == "failed" }
    }
}
