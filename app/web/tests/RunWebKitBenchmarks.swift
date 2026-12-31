import AppKit
import WebKit

// Run from the repository root. Optional app.js path permits a same-host A/B
// comparison without replacing the working source. All inputs are synthetic.
@main
private final class WebKitBenchmarks: NSObject, WKNavigationDelegate {
    private var webView: WKWebView!
    private var window: NSWindow!
    private var benchmark = ""
    private var fixtureDirectory: URL!

    static func main() {
        let harness = WebKitBenchmarks()
        do { try harness.start() }
        catch { fputs("\(error)\n", stderr); exit(1) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 120) {
            fputs("WebKit benchmark timed out\n", stderr); exit(1)
        }
        withExtendedLifetime(harness) { NSApplication.shared.run() }
    }

    private func start() throws {
        let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
        let sourceURL = CommandLine.arguments.count > 1
            ? URL(fileURLWithPath: CommandLine.arguments[1])
            : root.appendingPathComponent("app/web/app.js")
        // Keep WebKit's page and runtime isolated from the user's library and
        // load the candidate once, just as the desktop app does.
        fixtureDirectory = FileManager.default.temporaryDirectory.appendingPathComponent("playlist-sync-webkit-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: fixtureDirectory, withIntermediateDirectories: true)
        for name in ["index.html", "styles.css"] {
            try FileManager.default.copyItem(at: root.appendingPathComponent("app/web/\(name)"), to: fixtureDirectory.appendingPathComponent(name))
        }
        try FileManager.default.copyItem(at: sourceURL, to: fixtureDirectory.appendingPathComponent("app.js"))
        let suite = CommandLine.arguments.count > 2 ? CommandLine.arguments[2] : "app/web/tests/RenderBenchmarks.js"
        benchmark = try String(contentsOf: root.appendingPathComponent(suite), encoding: .utf8)
        _ = NSApplication.shared
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        let width = min(1920, max(320, Int(ProcessInfo.processInfo.environment["WEBKIT_VIEWPORT_WIDTH"] ?? "1200") ?? 1200))
        let height = min(1400, max(480, Int(ProcessInfo.processInfo.environment["WEBKIT_VIEWPORT_HEIGHT"] ?? "900") ?? 900))
        webView = WKWebView(frame: NSRect(x: 0, y: 0, width: width, height: height), configuration: configuration)
        webView.navigationDelegate = self
        window = NSWindow(contentRect: webView.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = webView
        webView.loadFileURL(fixtureDirectory.appendingPathComponent("index.html"), allowingReadAccessTo: fixtureDirectory)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let script = benchmark + "\nreturn JSON.stringify(await (typeof runRenderTests === 'function' ? runRenderTests() : runRenderBenchmarks()));"
        webView.callAsyncJavaScript(script, arguments: [:], in: nil, in: .page) { outcome in
            let result: Any
            do { result = try outcome.get() }
            catch { fputs("\(error)\n", stderr); exit(1) }
            print(result as? String ?? "null")
            if CommandLine.arguments.count > 3 {
                webView.takeSnapshot(with: nil) { snapshot, error in
                    do {
                        guard let tiff = snapshot?.tiffRepresentation,
                              let bitmap = NSBitmapImageRep(data: tiff),
                              let png = bitmap.representation(using: .png, properties: [:]) else {
                            throw error ?? NSError(domain: "WebKitSnapshot", code: 1)
                        }
                        try png.write(to: URL(fileURLWithPath: CommandLine.arguments[3]))
                        try? FileManager.default.removeItem(at: self.fixtureDirectory)
                        exit(0)
                    } catch { fputs("\(error)\n", stderr); exit(1) }
                }
            } else {
                try? FileManager.default.removeItem(at: self.fixtureDirectory)
                exit(0)
            }
        }
    }
}
