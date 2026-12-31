import Foundation

private final class FixtureSecrets: AccountSecretStore {
    var items: [String: Data] = [:]
    func read(_ name: String) throws -> Data? { items[name] }
    func write(_ data: Data, name: String) throws { items[name] = data }
    func remove(_ name: String) throws { items[name] = nil }
}

@main
private enum AccountAuthenticationTests {
    static func main() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("account-tests-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        let secrets = FixtureSecrets()
        let inherited = ["SOUNDCLOUD_AUTHORIZATION": "fixture-inherited-token", "YOUTUBE_COOKIE_BROWSER": "chrome"]
        let publicEnvironment = try AccountAuthentication.apply(AccountSettings(), secrets: secrets, directory: root, to: inherited)
        expect(publicEnvironment["SOUNDCLOUD_AUTHORIZATION"] == "" && publicEnvironment["YOUTUBE_COOKIE_BROWSER"] == "", "public mode explicitly clears inherited authentication")
        expect(AccountAuthentication.arguments(for: .youtube, environment: publicEnvironment).isEmpty, "public access adds no cookie arguments")
        let browsers = AccountSettings(soundcloud: ServiceAccount(source: .browser, browser: "chrome"), youtube: ServiceAccount(source: .browser, browser: "firefox"))
        let browserEnvironment = try AccountAuthentication.apply(browsers, secrets: secrets, directory: root, to: [:])
        expect(AccountAuthentication.arguments(for: .soundcloud, environment: browserEnvironment) == ["--cookies-from-browser", "chrome"], "SoundCloud uses its selected browser")
        expect(AccountAuthentication.arguments(for: .youtube, environment: browserEnvironment) == ["--cookies-from-browser", "firefox"], "YouTube uses its own selected browser")
        let separate = AccountSettings(soundcloud: ServiceAccount(), youtube: ServiceAccount(source: .youtubeSession))
        let separateEnvironment = try AccountAuthentication.apply(separate, secrets: secrets, directory: root, to: inherited)
        expect(AccountAuthentication.arguments(for: .youtube, environment: separateEnvironment) == ["--cookies-from-browser", "chrome:" + AccountAuthentication.youtubeSessionDirectory.path], "separate YouTube sessions use only the app-owned Chrome profile")
        expect(separateEnvironment["SOUNDCLOUD_COOKIE_BROWSER"] == "", "separate YouTube login does not select a SoundCloud browser")
        let restoredSeparate = try JSONDecoder().decode(AccountSettings.self, from: JSONEncoder().encode(separate))
        expect(restoredSeparate.youtube.source == .youtubeSession, "separate YouTube selection survives settings reload")
        let cookieText = "# Netscape HTTP Cookie File\n.soundcloud.com\tTRUE\t/\tTRUE\t0\toauth_token\tfixture-token\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tfixture-yt\n#HttpOnly_.google.com\tTRUE\t/\tTRUE\t0\tSID\tfixture-google\n.evil-youtube.com\tTRUE\t/\tTRUE\t0\tSID\tforeign\n"
        let sc = try AccountAuthentication.filteredCookies(Data(cookieText.utf8), service: .soundcloud)
        let yt = try AccountAuthentication.filteredCookies(Data(cookieText.utf8), service: .youtube)
        expect(!String(decoding: sc, as: UTF8.self).contains("youtube.com"), "SoundCloud import drops unrelated cookies")
        let ytText = String(decoding: yt, as: UTF8.self)
        expect(ytText.contains("#HttpOnly_.google.com") && !ytText.contains("soundcloud.com") && !ytText.contains("evil-youtube.com"), "YouTube import preserves HttpOnly rows and enforces domain boundaries")
        secrets.items["soundcloud.token"] = try AccountAuthentication.normalizedToken("Authorization: OAuth fixture-token")
        secrets.items["youtube.cookies"] = yt
        let settings = AccountSettings(soundcloud: ServiceAccount(source: .token), youtube: ServiceAccount(source: .cookies))
        let environment = try AccountAuthentication.apply(settings, secrets: secrets, directory: root, to: inherited)
        let scPath = environment["SOUNDCLOUD_COOKIE_FILE"]!
        let ytPath = environment["YOUTUBE_COOKIE_FILE"]!
        expect(scPath != ytPath && environment["YOUTUBE_MUSIC_COOKIE_FILE"] == ytPath, "services receive separate cookie jars")
        let scFile = try String(contentsOfFile: scPath, encoding: .utf8)
        expect(scFile.contains("oauth_token\tfixture-token"), "SoundCloud OAuth is supplied as its login cookie")
        expect(!environment.values.contains(where: { $0.contains("fixture-token") }), "raw credentials are excluded from process environment values")
        let directoryMode = try FileManager.default.attributesOfItem(atPath: root.path)[.posixPermissions] as? NSNumber
        let fileMode = try FileManager.default.attributesOfItem(atPath: ytPath)[.posixPermissions] as? NSNumber
        expect(directoryMode?.intValue == 0o700 && fileMode?.intValue == 0o600, "temporary cookies have private directory and file permissions")
        let savedSettings = String(decoding: try JSONEncoder().encode(settings), as: UTF8.self)
        expect(!savedSettings.contains("fixture-token") && !savedSettings.contains("fixture-yt"), "settings serialization contains no credentials")
        expectThrows("missing credentials fail instead of silently using guest access") {
            _ = try AccountAuthentication.apply(settings, secrets: FixtureSecrets(), directory: root, to: [:])
        }
        expectThrows("token input rejects cookie-line injection") { _ = try AccountAuthentication.normalizedToken("bad\ttoken") }
        expectThrows("wrong cookie-file format is rejected") { _ = try AccountAuthentication.filteredCookies(Data("{}".utf8), service: .youtube) }
        AccountAuthentication.cleanRuntime(root)
        expect(!FileManager.default.fileExists(atPath: scPath) && !FileManager.default.fileExists(atPath: ytPath), "temporary session files are removed after use")
    }
    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        guard condition() else { fputs("FAIL: \(message)\n", stderr); exit(1) }
        print("PASS: \(message)")
    }
    private static func expectThrows(_ message: String, _ action: () throws -> Void) {
        do { try action(); fputs("FAIL: \(message)\n", stderr); exit(1) }
        catch { print("PASS: \(message)") }
    }
}
