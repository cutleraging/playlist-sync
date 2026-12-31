import AppKit

final class AccountSettingsEditor: NSObject, NSTextFieldDelegate {
    typealias ConnectionTester = (AccountService, ServiceAccount, [String: Data], @escaping (AccountConnectionResult) -> Void) -> Void
    private let secrets: AccountSecretStore
    private let initial: AccountSettings
    private let tester: ConnectionTester?
    private var imported: [AccountService: Data] = [:]
    private var checks: [AccountService: AccountConnectionResult] = [:]
    private let soundcloud = NSPopUpButton()
    private let youtube = NSPopUpButton()
    private let token = NSSecureTextField()
    private let errorLabel = NSTextField(wrappingLabelWithString: "")
    private let scStatus = NSTextField(wrappingLabelWithString: "")
    private let ytStatus = NSTextField(wrappingLabelWithString: "")
    private var controls: [NSControl] = []
    private var alert: NSAlert?
    private let sources = ["Public access", "Chrome session", "Firefox session", "Safari session", "Edge session", "Brave session", "Saved session / imported cookies"]

    init(settings: AccountSettings, secrets: AccountSecretStore, tester: ConnectionTester? = nil) {
        initial = settings; self.secrets = secrets; self.tester = tester
        checks[.soundcloud] = settings.soundcloud.verification
        checks[.youtube] = settings.youtube.verification
    }
    private func configure(_ popup: NSPopUpButton, account: ServiceAccount, soundcloud: Bool) {
        popup.addItems(withTitles: sources + (soundcloud ? ["OAuth token"] : ["Separate YouTube session"]))
        switch account.source {
        case .publicAccess: popup.selectItem(at: 0)
        case .browser: popup.selectItem(at: (AccountAuthentication.browsers.firstIndex(of: account.browser) ?? 0) + 1)
        case .cookies: popup.selectItem(at: 6)
        case .token: popup.selectItem(at: soundcloud ? 7 : 0)
        case .youtubeSession: popup.selectItem(at: soundcloud ? 0 : 7)
        }
        popup.target = self; popup.action = #selector(sourceChanged(_:))
    }
    private func account(_ popup: NSPopUpButton) -> ServiceAccount {
        let index = popup.indexOfSelectedItem
        let verification = checks[popup === soundcloud ? .soundcloud : .youtube]
        if index == 0 { return ServiceAccount(verification: verification) }
        if index == 6 { return ServiceAccount(source: .cookies, verification: verification) }
        if index == 7 { return ServiceAccount(source: popup === youtube ? .youtubeSession : .token, verification: verification) }
        return ServiceAccount(source: .browser, browser: AccountAuthentication.browsers[index - 1], verification: verification)
    }
    private func updateStatus(_ service: AccountService) {
        let field = service == .soundcloud ? scStatus : ytStatus
        let check = checks[service]
        field.stringValue = check?.displayText ?? "Not tested. Click Test connection to verify this session."
        field.textColor = check?.status == "signedIn" ? .systemGreen : check?.status == "signedOut" ? .systemRed : .secondaryLabelColor
    }
    @objc private func sourceChanged(_ sender: NSPopUpButton) {
        let service: AccountService = sender === soundcloud ? .soundcloud : .youtube
        checks[service] = nil; updateStatus(service)
    }
    private func changes(service: AccountService, account: ServiceAccount) throws -> [String: Data] {
        var changes: [String: Data] = [:]
        if account.source == .token && service == .soundcloud {
            if !token.stringValue.isEmpty { changes["soundcloud.token"] = try AccountAuthentication.normalizedToken(token.stringValue) }
            if changes["soundcloud.token"] == nil, try secrets.read("soundcloud.token") == nil {
                throw AccountAuthentication.error("Paste your SoundCloud OAuth token, or choose a signed-in browser.")
            }
        }
        if account.source == .cookies {
            let name = AccountAuthentication.cookieName(service)
            if let data = imported[service] { changes[name] = data }
            if changes[name] == nil, try secrets.read(name) == nil {
                throw AccountAuthentication.error("Import cookies for \(service.rawValue), or choose a signed-in browser.")
            }
        }
        return changes
    }
    func show() -> AccountSettings? {
        configure(soundcloud, account: initial.soundcloud, soundcloud: true)
        configure(youtube, account: initial.youtube, soundcloud: false)
        let alert = NSAlert()
        self.alert = alert
        alert.messageText = "Accounts"
        alert.informativeText = "SoundCloud can use a saved Keychain session. For YouTube, use Sign in separately: regular browser copies can be invalidated by everyday YouTube browsing. Sign in to the same account in the separate Chrome window, then close it and test."
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: "Disconnect both accounts")
        let view = NSView(frame: NSRect(x: 0, y: 0, width: 500, height: 510))
        func label(_ text: String, _ y: CGFloat, _ height: CGFloat = 32) {
            let field = NSTextField(wrappingLabelWithString: text)
            field.frame = NSRect(x: 0, y: y, width: 500, height: height)
            view.addSubview(field)
        }
        func row(_ popup: NSPopUpButton, _ y: CGFloat, importAction: Selector, testAction: Selector) {
            popup.frame = NSRect(x: 0, y: y, width: 220, height: 28); view.addSubview(popup)
            let importer = NSButton(title: "Import cookies…", target: self, action: importAction)
            importer.frame = NSRect(x: 224, y: y, width: 134, height: 28); view.addSubview(importer)
            let test = NSButton(title: "Test connection", target: self, action: testAction)
            test.frame = NSRect(x: 362, y: y, width: 138, height: 28); view.addSubview(test)
            controls += [popup, importer, test]
        }
        label("SoundCloud", 478)
        row(soundcloud, 446, importAction: #selector(importSoundCloud), testAction: #selector(testSoundCloud))
        scStatus.frame = NSRect(x: 0, y: 375, width: 500, height: 65); view.addSubview(scStatus)
        token.frame = NSRect(x: 0, y: 341, width: 500, height: 25)
        token.placeholderString = "OAuth token — leave blank to keep the saved token"
        token.delegate = self
        token.setAccessibilityLabel("SoundCloud OAuth token"); view.addSubview(token); controls.append(token)
        label("Go+ can expose higher-quality audio where available. Existing downloads are kept; account access applies to new downloads.", 292, 43)
        label("YouTube / YouTube Music", 247)
        row(youtube, 213, importAction: #selector(importYouTube), testAction: #selector(testYouTube))
        ytStatus.frame = NSRect(x: 0, y: 139, width: 500, height: 68); view.addSubview(ytStatus)
        let signIn = NSButton(title: "Sign in separately to YouTube…", target: self, action: #selector(signInYouTube))
        signIn.frame = NSRect(x: 0, y: 104, width: 270, height: 28); view.addSubview(signIn); controls.append(signIn)
        label("Use the separate window only to sign in for this app; close it afterward. Sessions can still expire or be revoked.", 58, 40)
        errorLabel.textColor = .systemRed
        errorLabel.frame = NSRect(x: 0, y: 0, width: 500, height: 54); view.addSubview(errorLabel)
        updateStatus(.soundcloud); updateStatus(.youtube)
        alert.accessoryView = view
        while true {
            let result = alert.runModal()
            if result == .alertSecondButtonReturn { return nil }
            do {
                if result == .alertThirdButtonReturn {
                    for name in ["soundcloud.token", "soundcloud.cookies", "youtube.cookies"] { try secrets.remove(name) }
                    return AccountSettings()
                }
                let settings = AccountSettings(soundcloud: account(soundcloud), youtube: account(youtube))
                var changes = try changes(service: .soundcloud, account: settings.soundcloud)
                changes.merge(try self.changes(service: .youtube, account: settings.youtube)) { _, new in new }
                for (name, data) in changes { try secrets.write(data, name: name) }
                token.stringValue = ""
                return settings
            } catch { errorLabel.stringValue = error.localizedDescription }
        }
    }
    private func test(_ service: AccountService) {
        let field = service == .soundcloud ? scStatus : ytStatus
        do {
            let selected = account(service == .soundcloud ? soundcloud : youtube)
            let overrides = try changes(service: service, account: selected)
            guard let tester else { throw AccountAuthentication.error("The connection tester is unavailable in this build.") }
            checks[service] = nil
            field.stringValue = "Testing connection… This can take up to one minute."
            field.textColor = .secondaryLabelColor
            errorLabel.stringValue = ""
            (controls + (alert?.buttons ?? [])).forEach { $0.isEnabled = false }
            tester(service, selected, overrides) { [weak self] result in
                guard let self else { return }
                if service == .soundcloud, selected.source == .browser, result.status == "signedIn", let cookies = result.sessionCookies {
                    self.imported[service] = cookies
                    (service == .soundcloud ? self.soundcloud : self.youtube).selectItem(at: 6)
                    self.errorLabel.stringValue = "Verified session ready. Save stores only this service's cookies in Keychain; future syncs use that saved session."
                }
                self.checks[service] = result
                self.updateStatus(service)
                (self.controls + (self.alert?.buttons ?? [])).forEach { $0.isEnabled = true }
            }
        } catch { errorLabel.stringValue = error.localizedDescription }
    }
    @objc private func testSoundCloud() { test(.soundcloud) }
    @objc private func testYouTube() { test(.youtube) }
    @objc private func signInYouTube() {
        do {
            guard let chrome = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.google.Chrome") else {
                throw AccountAuthentication.error("Install Google Chrome to create a separate YouTube session.")
            }
            let directory = AccountAuthentication.youtubeSessionDirectory
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.createsNewApplicationInstance = true
            configuration.activates = true
            configuration.hides = false
            configuration.arguments = ["--user-data-dir=" + directory.path, "--new-window", "--no-first-run", "--no-default-browser-check", "--disable-background-mode", "https://www.youtube.com/"]
            youtube.selectItem(at: 7); checks[.youtube] = nil; updateStatus(.youtube)
            errorLabel.textColor = .secondaryLabelColor
            errorLabel.stringValue = "Sign in in the separate Chrome window, close that window, then click YouTube Test connection and Save."
            NSWorkspace.shared.openApplication(at: chrome, configuration: configuration) { application, error in
                // The account editor runs a modal loop; main-queue callbacks can
                // wait until it closes. Activate the exact separate instance in
                // the modal run-loop mode rather than the regular Chrome app.
                RunLoop.main.perform(inModes: [.common, RunLoop.Mode(rawValue: "NSModalPanelRunLoopMode")]) {
                    if error != nil {
                        self.errorLabel.stringValue = "Chrome could not open the separate session. Try again."
                    } else {
                        application?.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
                    }
                }
            }
        } catch { errorLabel.stringValue = error.localizedDescription }
    }
    private func importCookies(_ service: AccountService) {
        let panel = NSOpenPanel()
        panel.title = "Import \(service.rawValue) cookies.txt"
        panel.message = "Choose a Netscape-format cookie export. Only cookies for this service are kept."
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let file = panel.url else { return }
        do {
            imported[service] = try AccountAuthentication.filteredCookies(Data(contentsOf: file), service: service)
            let popup = service == .soundcloud ? soundcloud : youtube
            popup.selectItem(at: 6)
            checks[service] = nil; updateStatus(service)
            errorLabel.stringValue = "Cookies ready to save. Click Test connection to check this import."
        } catch { errorLabel.stringValue = error.localizedDescription }
    }
    @objc private func importSoundCloud() { importCookies(.soundcloud) }
    @objc private func importYouTube() { importCookies(.youtube) }
    func controlTextDidChange(_ notification: Notification) {
        if (notification.object as? NSSecureTextField) === token {
            if !token.stringValue.isEmpty { soundcloud.selectItem(at: 7) }
            checks[.soundcloud] = nil; updateStatus(.soundcloud)
        }
    }
}
