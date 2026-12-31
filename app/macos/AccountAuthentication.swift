import Foundation
import Security
import Darwin

enum AccountService: String, CaseIterable {
    case soundcloud, youtube
}

enum AccountSource: String, Codable {
    case publicAccess, browser, cookies, token, youtubeSession
}

struct ServiceAccount: Codable {
    var source: AccountSource = .publicAccess
    var browser = "chrome"
    var verification: AccountConnectionResult? = nil
}

struct AccountConnectionResult: Codable {
    var status: String
    var message: String
    var checkedAt: String
    var accountName: String? = nil
    var plan: String? = nil
    var planVerified: Bool? = nil
    var creatorPlan: String? = nil
    // Native-only handoff. Cookie contents must never enter JSON or the web view.
    var sessionCookies: Data? = nil
    private enum CodingKeys: String, CodingKey {
        case status, message, checkedAt, accountName, plan, planVerified, creatorPlan
    }

    static func unavailable(_ message: String) -> Self {
        Self(status: "unverified", message: message, checkedAt: ISO8601DateFormatter().string(from: Date()))
    }
    var displayText: String {
        let identity = status == "signedIn" && accountName?.isEmpty == false ? "Signed in as \(accountName!). " : ""
        let creator = creatorPlan?.isEmpty == false && creatorPlan != "Free" ? " Creator plan: \(creatorPlan!)." : ""
        return identity + message + creator + "\nLast checked: " + checkedAt.replacingOccurrences(of: "T", with: " ").replacingOccurrences(of: "+00:00", with: " UTC")
    }
}

private struct TestAccountSecrets: AccountSecretStore {
    let saved: AccountSecretStore
    let overrides: [String: Data]
    func read(_ name: String) throws -> Data? { if let value = overrides[name] { return value }; return try saved.read(name) }
    func write(_ data: Data, name: String) throws { throw AccountAuthentication.error("Test credentials are read-only.") }
    func remove(_ name: String) throws { throw AccountAuthentication.error("Test credentials are read-only.") }
}

enum AccountConnectionRunner {
    static func test(service: AccountService, account: ServiceAccount, overrides: [String: Data], secrets: AccountSecretStore,
                     python: String, script: String, environment: [String: String], root: URL,
                     timeout: Double = 50, completion: @escaping (AccountConnectionResult) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let directory = root.appendingPathComponent(UUID().uuidString, isDirectory: true)
            defer { try? FileManager.default.removeItem(at: directory) }
            let response: AccountConnectionResult
            do {
                var settings = AccountSettings()
                if service == .soundcloud { settings.soundcloud = account } else { settings.youtube = account }
                let scoped = TestAccountSecrets(saved: secrets, overrides: overrides)
                var authenticated = try AccountAuthentication.apply(settings, secrets: scoped, directory: directory, to: environment)
                try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
                let sessionFile = directory.appendingPathComponent("verified-session.txt")
                if account.source == .browser { authenticated["ACCOUNT_SESSION_EXPORT"] = sessionFile.path }
                else { authenticated.removeValue(forKey: "ACCOUNT_SESSION_EXPORT") }
                let process = Process()
                process.executableURL = URL(fileURLWithPath: python)
                process.arguments = ["-B", script, service.rawValue]
                process.environment = authenticated
                let pipe = Pipe()
                process.standardOutput = pipe
                // Only the helper's allowlisted JSON crosses into the UI.
                process.standardError = FileHandle.nullDevice
                try process.run()
                let timer = DispatchSource.makeTimerSource(queue: .global())
                timer.schedule(deadline: .now() + timeout)
                timer.setEventHandler {
                    if process.isRunning {
                        process.terminate()
                        DispatchQueue.global().asyncAfter(deadline: .now() + 2) {
                            if process.isRunning { kill(process.processIdentifier, SIGKILL) }
                        }
                    }
                }
                timer.resume()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                timer.cancel()
                if process.terminationStatus == 0, data.count < 32_768,
                   var decoded = try? JSONDecoder().decode(AccountConnectionResult.self, from: data),
                   ["signedIn", "signedOut", "unverified"].contains(decoded.status) {
                    if account.source == .browser, decoded.status == "signedIn", FileManager.default.fileExists(atPath: sessionFile.path) {
                        decoded.sessionCookies = try AccountAuthentication.filteredCookies(Data(contentsOf: sessionFile), service: service)
                    }
                    response = decoded
                } else { response = .unavailable("The account test timed out or could not finish. Try again.") }
            } catch {
                response = .unavailable("Could not load this account for testing. Check the selected browser, cookies, or token.")
            }
            // NSAlert runs a modal loop. DispatchQueue.main callbacks can wait
            // until that loop closes, so deliver in its run-loop mode as well.
            RunLoop.main.perform(inModes: [.common, RunLoop.Mode(rawValue: "NSModalPanelRunLoopMode")]) { completion(response) }
        }
    }
}

struct AccountSettings: Codable {
    var soundcloud = ServiceAccount()
    var youtube = ServiceAccount()

    var statusPayload: [String: Any] {
        func summary(_ account: ServiceAccount) -> [String: Any] {
            var value: [String: Any] = ["source": account.source.rawValue]
            if let check = account.verification {
                value["verification"] = ["status": check.status, "message": check.message,
                    "accountName": check.accountName ?? "", "plan": check.plan ?? "",
                    "planVerified": check.planVerified == true, "checkedAt": check.checkedAt]
            }
            return value
        }
        // Only display information crosses the web bridge. Credentials stay native.
        return ["soundcloud": summary(soundcloud), "youtube": summary(youtube)]
    }
}

protocol AccountSecretStore {
    func read(_ name: String) throws -> Data?
    func write(_ data: Data, name: String) throws
    func remove(_ name: String) throws
}

struct KeychainAccountSecrets: AccountSecretStore {
    private let service = "org.local.playlistsync.accounts"
    private func query(_ name: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: name]
    }
    private func check(_ status: OSStatus) throws {
        guard status == errSecSuccess else {
            throw NSError(domain: "PlaylistSync.Keychain", code: Int(status), userInfo: [NSLocalizedDescriptionKey:
                (SecCopyErrorMessageString(status, nil) as String?) ?? "Could not access the account credentials in Keychain."])
        }
    }
    func read(_ name: String) throws -> Data? {
        var request = query(name)
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        try check(status)
        return result as? Data
    }
    func write(_ data: Data, name: String) throws {
        let status = SecItemUpdate(query(name) as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecItemNotFound {
            var item = query(name)
            item[kSecValueData as String] = data
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            try check(SecItemAdd(item as CFDictionary, nil))
        } else { try check(status) }
    }
    func remove(_ name: String) throws {
        let status = SecItemDelete(query(name) as CFDictionary)
        if status != errSecItemNotFound { try check(status) }
    }
}

enum AccountAuthentication {
    static var youtubeSessionDirectory: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Playlist Sync/YouTube Session", isDirectory: true)
    }
    static let browsers = ["chrome", "firefox", "safari", "edge", "brave"]
    static func error(_ message: String) -> NSError {
        NSError(domain: "PlaylistSync.Accounts", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }
    static func normalizedToken(_ text: String) throws -> Data {
        var token = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if token.lowercased().hasPrefix("authorization:") { token = String(token.dropFirst(14)).trimmingCharacters(in: .whitespaces) }
        if token.lowercased().hasPrefix("oauth ") { token = String(token.dropFirst(6)) }
        guard !token.isEmpty, token.utf8.count <= 8192, !token.contains(where: { $0.isWhitespace || $0 == "\0" }) else {
            throw error("Paste a SoundCloud OAuth token without line breaks or spaces.")
        }
        return Data(token.utf8)
    }
    static func filteredCookies(_ data: Data, service: AccountService) throws -> Data {
        guard data.count <= 8 * 1024 * 1024, let text = String(data: data, encoding: .utf8),
              text.hasPrefix("# Netscape HTTP Cookie File") || text.hasPrefix("# HTTP Cookie File") else {
            throw error("Choose a Netscape-format cookies.txt export for \(service.rawValue).")
        }
        let allowed = service == .soundcloud ? ["soundcloud.com"] : ["youtube.com", "google.com", "youtu.be"]
        var rows = ["# Netscape HTTP Cookie File"]
        for line in text.components(separatedBy: .newlines) {
            if line.isEmpty || (line.hasPrefix("#") && !line.hasPrefix("#HttpOnly_")) { continue }
            let fields = line.components(separatedBy: "\t")
            guard fields.count == 7, Int64(fields[4]) != nil else { continue }
            let domain = fields[0].replacingOccurrences(of: "#HttpOnly_", with: "").lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
            if allowed.contains(where: { domain == $0 || domain.hasSuffix("." + $0) }) { rows.append(line) }
        }
        guard rows.count > 1 else { throw error("This file has no cookies for \(service.rawValue). Export cookies while signed in to that service.") }
        return Data((rows.joined(separator: "\n") + "\n").utf8)
    }
    static func cookieName(_ service: AccountService) -> String { "\(service.rawValue).cookies" }
    static func cleanRuntime(_ directory: URL) {
        for service in AccountService.allCases { try? FileManager.default.removeItem(at: directory.appendingPathComponent("\(service.rawValue).txt")) }
    }
    static func apply(_ settings: AccountSettings, secrets: AccountSecretStore, directory: URL, to original: [String: String]) throws -> [String: String] {
        var environment = original
        // Public mode is explicit. Do not inherit a different account from a shell.
        environment["SOUNDCLOUD_AUTHORIZATION"] = ""
        environment["SOUNDCLOUD_COOKIE_FILE"] = ""
        environment["SOUNDCLOUD_COOKIE_BROWSER"] = ""
        environment["YOUTUBE_COOKIE_FILE"] = directory.appendingPathComponent("disabled.txt").path
        environment["YOUTUBE_MUSIC_COOKIE_FILE"] = directory.appendingPathComponent("disabled.txt").path
        environment["YOUTUBE_COOKIE_BROWSER"] = ""
        environment["YOUTUBE_FRESH_COOKIE_RETRIES"] = "0"
        for (service, account) in [(AccountService.soundcloud, settings.soundcloud), (.youtube, settings.youtube)] {
            let prefix = service == .soundcloud ? "SOUNDCLOUD" : "YOUTUBE"
            if account.source == .publicAccess { continue }
            if account.source == .youtubeSession {
                guard service == .youtube else { throw error("Separate YouTube sessions cannot be used for SoundCloud.") }
                environment["YOUTUBE_COOKIE_BROWSER"] = "chrome:" + youtubeSessionDirectory.path
                continue
            }
            if account.source == .browser {
                guard browsers.contains(account.browser) else { throw error("Choose a supported browser for \(service.rawValue).") }
                environment["\(prefix)_COOKIE_BROWSER"] = account.browser
                continue
            }
            let data: Data
            if account.source == .token, service == .soundcloud {
                guard let saved = try secrets.read("soundcloud.token"), let token = String(data: saved, encoding: .utf8) else {
                    throw error("Add your SoundCloud OAuth token in Accounts first.")
                }
                let normalized = try normalizedToken(token)
                data = Data(("# Netscape HTTP Cookie File\n.soundcloud.com\tTRUE\t/\tTRUE\t0\toauth_token\t" + String(decoding: normalized, as: UTF8.self) + "\n").utf8)
            } else if account.source == .cookies {
                guard let saved = try secrets.read(cookieName(service)) else { throw error("Import cookies for \(service.rawValue) in Accounts first.") }
                data = try filteredCookies(saved, service: service)
            } else { throw error("Choose browser cookies for YouTube. OAuth tokens are supported only for SoundCloud.") }
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
            let file = directory.appendingPathComponent("\(service.rawValue).txt")
            try data.write(to: file, options: [.atomic])
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
            environment["\(prefix)_COOKIE_FILE"] = file.path
            if service == .youtube { environment["YOUTUBE_MUSIC_COOKIE_FILE"] = file.path }
        }
        return environment
    }
    static func arguments(for service: AccountService, environment: [String: String]) -> [String] {
        let prefix = service == .soundcloud ? "SOUNDCLOUD" : "YOUTUBE"
        if let file = environment["\(prefix)_COOKIE_FILE"], FileManager.default.fileExists(atPath: file) { return ["--cookies", file] }
        if let browser = environment["\(prefix)_COOKIE_BROWSER"], !browser.isEmpty { return ["--cookies-from-browser", browser] }
        return []
    }
}
