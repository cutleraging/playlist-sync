import Foundation

private final class ConnectionFixtureSecrets: AccountSecretStore {
    var items: [String: Data] = [:]
    func read(_ name: String) throws -> Data? { items[name] }
    func write(_ data: Data, name: String) throws { items[name] = data }
    func remove(_ name: String) throws { items[name] = nil }
}

@main
private enum AccountConnectionTests {
    static func main() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("account-connection-tests-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let secrets = ConnectionFixtureSecrets()
        let python = ProcessInfo.processInfo.environment["TEST_PYTHON"] ?? "/usr/bin/python3"
        let script = root.appendingPathComponent("probe.py")
        try """
        import json, os, pathlib, sys
        sc = os.environ.get('SOUNDCLOUD_COOKIE_FILE', '')
        assert sc and 'fixture-unsaved-token' in pathlib.Path(sc).read_text()
        assert not os.environ.get('YOUTUBE_COOKIE_BROWSER')
        assert not pathlib.Path(os.environ['YOUTUBE_COOKIE_FILE']).exists()
        print(json.dumps({'status':'signedIn','message':'Listener plan: Go+.','checkedAt':'2026-10-15T00:00:00+00:00','accountName':'Fixture listener','plan':'Go+','planVerified':True}))
        """.write(to: script, atomically: true, encoding: .utf8)
        var received: AccountConnectionResult?
        AccountConnectionRunner.test(service: .soundcloud, account: ServiceAccount(source: .token),
            overrides: ["soundcloud.token": Data("fixture-unsaved-token".utf8)], secrets: secrets,
            python: python, script: script.path, environment: ["YOUTUBE_COOKIE_BROWSER": "firefox"], root: root.appendingPathComponent("runtime")) { received = $0 }
        wait(mode: RunLoop.Mode(rawValue: "NSModalPanelRunLoopMode")) { received != nil }
        expect(received?.status == "signedIn" && received?.plan == "Go+", "native connection runner tests current unsaved credentials with service isolation")
        expect(secrets.items.isEmpty, "testing does not save credentials to the secret store")
        expect((try FileManager.default.contentsOfDirectory(atPath: root.appendingPathComponent("runtime").path)).isEmpty, "native connection runner removes temporary credentials")
        let settings = AccountSettings(soundcloud: ServiceAccount(source: .token, verification: received))
        let displayed = settings.statusPayload["soundcloud"] as? [String: Any]
        let check = displayed?["verification"] as? [String: Any]
        expect(check?["accountName"] as? String == "Fixture listener" && check?["plan"] as? String == "Go+", "main-window status payload includes verified identity and plan")
        let displayJSON = String(decoding: try JSONSerialization.data(withJSONObject: settings.statusPayload), as: UTF8.self)
        expect(!displayJSON.contains("fixture-unsaved-token") && !displayJSON.contains("cookies"), "main-window status payload excludes credential contents")
        let saved = try JSONEncoder().encode(settings)
        expect(!String(decoding: saved, as: UTF8.self).contains("fixture-unsaved-token"), "saved verification contains no token")
        let restored = try JSONDecoder().decode(AccountSettings.self, from: saved)
        expect(restored.soundcloud.verification?.displayText.contains("Go+") == true, "saved test result restores account plan and check time")
        let old = try JSONDecoder().decode(AccountSettings.self, from: Data("{\"soundcloud\":{\"source\":\"browser\",\"browser\":\"chrome\"},\"youtube\":{\"source\":\"publicAccess\",\"browser\":\"chrome\"}}".utf8))
        expect(old.soundcloud.verification == nil, "old account settings remain readable")
        try """
        import json, os, pathlib
        pathlib.Path(os.environ['ACCOUNT_SESSION_EXPORT']).write_text('# Netscape HTTP Cookie File\\n.soundcloud.com\\tTRUE\\t/\\tTRUE\\t0\\toauth_token\\tPRIVATE_SNAPSHOT\\n')
        print(json.dumps({'status':'signedIn','message':'Signed in.','checkedAt':'2026-11-06T00:00:00Z'}))
        """.write(to: script, atomically: true, encoding: .utf8)
        received = nil
        AccountConnectionRunner.test(service: .soundcloud, account: ServiceAccount(source: .browser), overrides: [:], secrets: secrets,
            python: python, script: script.path, environment: [:], root: root.appendingPathComponent("runtime")) { received = $0 }
        wait { received != nil }
        expect(received?.sessionCookies?.isEmpty == false, "verified browser cookies reach only the native account editor")
        let safeJSON = String(decoding: try JSONEncoder().encode(received!), as: UTF8.self)
        expect(!safeJSON.contains("PRIVATE_SNAPSHOT") && !safeJSON.contains("sessionCookies"), "saved verification JSON never includes session credentials")
        expect(secrets.items.isEmpty, "testing a browser snapshot does not save credentials before Save")
        expect((try FileManager.default.contentsOfDirectory(atPath: root.appendingPathComponent("runtime").path)).isEmpty, "browser snapshot files are removed after the native handoff")
        try "print('SECRET_MALFORMED_OUTPUT')".write(to: script, atomically: true, encoding: .utf8)
        received = nil
        AccountConnectionRunner.test(service: .youtube, account: ServiceAccount(), overrides: [:], secrets: secrets,
            python: python, script: script.path, environment: [:], root: root.appendingPathComponent("runtime")) { received = $0 }
        wait { received != nil }
        expect(received?.status == "unverified" && received?.message.contains("SECRET") == false, "malformed helper output cannot become a verified login or leak into the UI")
        try "import time; time.sleep(120)".write(to: script, atomically: true, encoding: .utf8)
        received = nil
        let started = Date()
        AccountConnectionRunner.test(service: .youtube, account: ServiceAccount(), overrides: [:], secrets: secrets,
            python: python, script: script.path, environment: [:], root: root.appendingPathComponent("runtime"), timeout: 0.2) { received = $0 }
        wait { received != nil }
        expect(received?.status == "unverified" && Date().timeIntervalSince(started) < 5, "an account test timeout returns an unverified result promptly")
        let premium = "APP_AUDIO\t{\"extractor_key\":\"Soundcloud\",\"title\":\"Fixture track\",\"acodec\":\"mp4a.40.2\",\"abr\":256,\"asr\":44100,\"format_note\":\"Premium\",\"ext\":\"m4a\"}"
        let quality = SoundCloudAudioQuality.read(premium) ?? ""
        expect(quality.contains("AAC · 256 kbps · 44.1 kHz · Premium stream"), "SoundCloud source quality shows codec, bitrate, sample rate, and Premium designation")
        let missing = SoundCloudAudioQuality.read("APP_AUDIO\t{\"extractor_key\":\"Soundcloud\",\"ext\":\"opus\",\"format_id\":\"hls_opus_preview\"}") ?? ""
        expect(missing.contains("Opus · Bitrate not reported · Preview only"), "missing bitrate is explicit and previews are labelled")
        expect(SoundCloudAudioQuality.read("APP_AUDIO\t{\"extractor_key\":\"Soundcloud\",\"ext\":\"m4a\"}")?.contains("Codec not reported") == true, "an M4A container alone cannot establish the source codec")
        expect(SoundCloudAudioQuality.read(premium.replacingOccurrences(of: "Soundcloud", with: "Youtube")) == nil, "YouTube audio cannot appear as SoundCloud quality")
    }
    private static func wait(mode: RunLoop.Mode = .default, _ done: () -> Bool) {
        let deadline = Date().addingTimeInterval(10)
        while !done() && Date() < deadline { _ = RunLoop.current.run(mode: mode, before: Date().addingTimeInterval(0.02)) }
        expect(done(), "connection test completes")
    }
    private static func expect(_ condition: Bool, _ message: String) {
        guard condition else { fputs("FAIL: \(message)\n", stderr); exit(1) }
        print("PASS: \(message)")
    }
}
