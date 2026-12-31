import Foundation

@main
private enum RunMetricsTests {
    static func main() {
        var metrics = RunMetrics()
        metrics.beginPlaylist("Cafe")
        metrics.recordTrack(playlist: "Cafe", key: "track-1", title: "One", status: "failed", message: "Geo restricted")
        metrics.recordTrack(playlist: "Cafe", key: "track-1", title: "One", status: "downloaded", message: nil)
        metrics.recordTrack(playlist: "Cafe", key: "track-1", title: "One", status: "skipped", message: nil)
        metrics.recordTrack(playlist: "Cafe", key: "track-2", title: "Two", status: "failed", message: "Unavailable")
        metrics.recordTrack(playlist: "Cafe", key: "track-2", title: "Two", status: "failed", message: "Unavailable")
        metrics.finishPlaylist("Cafe")
        metrics.beginPlaylist("Cafe")
        metrics.recordTrack(playlist: "Cafe", key: "track-2", title: "Two", status: "skipped", message: nil)
        metrics.finishPlaylist("Cafe")

        expect(metrics.downloadedCount == 1, "a successful track is counted once across retries")
        expect(metrics.skippedCount == 1, "a failed track that is later present is no longer counted as failed")
        expect(metrics.failedCount == 0, "resolved track failures do not remain in the final count")
        expect(metrics.finishedPlaylistCount == 1, "a retried playlist is completed only once")
        expect(!metrics.hasIssues(in: "Cafe"), "resolved retry outcomes clear playlist issues")

        var blockedTrack = RunMetrics()
        blockedTrack.beginPlaylist("Glass Cafe")
        blockedTrack.recordTrack(
            playlist: "Glass Cafe",
            key: "soundcloudset:2287876871",
            title: "2287876871",
            status: "failed",
            message: "ERROR: [soundcloud] 2287876871: This video is DRM protected"
        )
        blockedTrack.updateFailedTrackMetadata(
            playlist: "Glass Cafe",
            sourceID: "2287876871",
            title: "BBFL",
            replacementAvailable: true
        )
        expect(
            blockedTrack.issues == ["Glass Cafe · BBFL: SoundCloud DRM protection prevented this download. A YouTube replacement is ready for your review."],
            "review metadata turns a DRM issue into a titled, plain-language review prompt"
        )
        expect(blockedTrack.failedCount == 1, "adding replacement context does not change failure counts")

        var blockedWithoutReplacement = RunMetrics()
        blockedWithoutReplacement.beginPlaylist("Glass Cafe")
        blockedWithoutReplacement.recordTrack(
            playlist: "Glass Cafe",
            key: "soundcloudset:2057297976",
            title: "2057297976",
            status: "failed",
            message: "ERROR: [soundcloud] 2057297976: This video is DRM protected"
        )
        blockedWithoutReplacement.updateFailedTrackMetadata(
            playlist: "Glass Cafe",
            sourceID: "2057297976",
            title: "Til The Color Fades",
            replacementAvailable: false
        )
        expect(
            blockedWithoutReplacement.issues == ["Glass Cafe · Til The Color Fades: SoundCloud DRM protection prevented this download, and no replacement was found."],
            "DRM issues explain when no replacement is available"
        )

        var blockedWithUnresolvedMetadata = RunMetrics()
        blockedWithUnresolvedMetadata.beginPlaylist("Glass Cafe")
        blockedWithUnresolvedMetadata.recordTrack(
            playlist: "Glass Cafe",
            key: "soundcloudset:2057297500",
            title: "2057297500",
            status: "failed",
            message: "ERROR: [soundcloud] 2057297500: This video is DRM protected"
        )
        blockedWithUnresolvedMetadata.updateFailedTrackMetadata(
            playlist: "Glass Cafe",
            sourceID: "2057297500",
            title: "",
            replacementAvailable: false
        )
        expect(
            blockedWithUnresolvedMetadata.issues == ["Glass Cafe · SoundCloud track 2057297500: SoundCloud DRM protection prevented this download, and no replacement was found."],
            "unresolved DRM metadata keeps the issue understandable and explains the missing replacement"
        )

        metrics.failPlaylist("Jazz", message: "Could not read the playlist.")
        metrics.failPlaylist("Jazz", message: "Still unavailable.")
        expect(metrics.failedCount == 1, "repeated playlist errors count once")
        expect(metrics.issues == ["Jazz: Still unavailable."], "the latest playlist error is displayed once")

        metrics.beginPlaylist("Jazz")
        metrics.finishPlaylist("Jazz")
        expect(metrics.failedCount == 0, "a successful playlist retry clears its earlier error")
        expect(metrics.finishedPlaylistCount == 2, "each completed playlist is counted once")
    }

    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        guard condition() else {
            fputs("FAIL: \(message)\n", stderr)
            exit(1)
        }
        print("PASS: \(message)")
    }
}
