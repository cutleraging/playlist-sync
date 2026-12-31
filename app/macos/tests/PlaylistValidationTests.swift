import Foundation

@main
private enum PlaylistValidationTests {
    static func main() throws {
        expect(PlaylistValidation.defaultFolderName("Late / hours:  ") == "Late - hours", "source titles become safe default folder names")
        expect(PlaylistValidation.defaultFolderName("CON") == "Playlist - CON", "automatic folders avoid reserved device names")
        expect(PlaylistValidation.defaultFolderName(String(repeating: "🎵", count: 100)).utf8.count <= 180, "automatic folder names fit the filesystem byte limit")
        let cancelled = PlaylistAccessCheck()
        cancelled.process.executableURL = URL(fileURLWithPath: "/usr/bin/true")
        cancelled.cancel()
        let cancelledStarted = try cancelled.start()
        expect(!cancelledStarted, "cancelled checks never launch a subprocess")
        let running = PlaylistAccessCheck()
        running.process.executableURL = URL(fileURLWithPath: "/bin/sleep")
        running.process.arguments = ["10"]
        let runningStarted = try running.start()
        expect(runningStarted, "a current playlist check can start")
        running.cancel(); running.process.waitUntilExit()
        expect(running.process.terminationStatus != 0, "cancel terminates an active playlist check")
        let networkFailure = "ERROR: [soundcloud] example: Failed to resolve 'api-v2.soundcloud.com' ([Errno 8] nodename nor servname provided)"
        expect(
            PlaylistValidation.errorMessage(for: networkFailure)
                == "Could not reach the music service. Check your internet connection and try again.",
            "network failures are distinct from public-playlist validation"
        )
        expect(
            PlaylistValidation.errorMessage(for: "ERROR: fixture playlist is private")
                == "Could not verify this playlist. Check the link and your access settings in Accounts.",
            "non-network access failures retain the public-playlist guidance"
        )
    }

    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        guard condition() else {
            fputs("FAIL: \(message)\n", stderr)
            exit(1)
        }
        print("PASS: \(message)")
    }
}
