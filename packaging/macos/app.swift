// ExtendX.app: ExtendX's window as a Mac app (build-app.sh builds it).
//
// The window and the host run as children of this app, so macOS asks for Screen Recording,
// Accessibility and the sound for ExtendX itself, whatever started it. The window's page
// (host/extendx_ui.py) is shown here instead of in a browser.
import AppKit
import WebKit

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let child = Process()
    private var window: NSWindow?
    private var web: WKWebView?
    private var quitting = false

    func applicationDidFinishLaunching(_ note: Notification) {
        NSApp.mainMenu = menu()
        var env = ProcessInfo.processInfo.environment
        env["EXTENDX_APP"] = Bundle.main.bundlePath
        if let root = Bundle.main.object(forInfoDictionaryKey: "ExtendXRoot") as? String {
            // Source builds find Homebrew's Python even when launched from Finder.
            env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin")
            child.executableURL = URL(fileURLWithPath: root + "/packaging/macos/extendx")
        } else {
            let resources = Bundle.main.resourceURL!
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            child.executableURL = resources.appendingPathComponent("runtime/bin/python3")
            child.arguments = ["-EsB", resources.appendingPathComponent("host/extendx_ui.py").path]
        }
        let out = Pipe()
        child.environment = env
        child.standardOutput = out
        child.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                if self?.quitting == true { NSApp.reply(toApplicationShouldTerminate: true) } else { NSApp.terminate(nil) }
            }
        }
        do {
            try child.run()
        } catch {
            fail("ExtendX could not start. \(error.localizedDescription)")
        }
        // Setup may print first; the window's address is the line that starts with http.
        Thread.detachNewThread { [weak self] in
            var pending = ""
            let input = out.fileHandleForReading
            while case let data = input.availableData, !data.isEmpty {
                pending += String(decoding: data, as: UTF8.self)
                while let end = pending.firstIndex(of: "\n") {
                    let line = pending[..<end].trimmingCharacters(in: .whitespaces)
                    pending.removeSubrange(...end)
                    if line.hasPrefix("http://127.0.0.1:"), let url = URL(string: line) {
                        DispatchQueue.main.async { self?.show(url) }
                    }
                }
            }
        }
    }

    private func show(_ url: URL) {
        if let window, let web {
            web.load(URLRequest(url: url))
            window.makeKeyAndOrderFront(nil)
            return
        }
        let web = WKWebView(frame: NSRect(x: 0, y: 0, width: 520, height: 860))
        web.load(URLRequest(url: url))
        let window = NSWindow(contentRect: web.frame, styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.title = "ExtendX"
        window.contentView = web
        window.delegate = self
        window.setFrameAutosaveName("ExtendX")
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        (self.window, self.web) = (window, web)
    }

    // Closing the window keeps sharing on, as on GNOME and Windows; the Dock icon brings it back.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window?.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard child.isRunning else { return .terminateNow }
        quitting = true
        // The page's Quit stops sharing first, so the virtual display goes with ExtendX.
        web?.evaluateJavaScript("act('quit')")
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [child] in
            if child.isRunning { child.terminate() }
        }
        return .terminateLater
    }

    private func menu() -> NSMenu {
        let bar = NSMenu()
        let app = NSMenu()
        app.addItem(withTitle: "Hide ExtendX", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(.separator())
        app.addItem(withTitle: "Quit ExtendX", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let windows = NSMenu(title: "Window")
        windows.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windows.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        for sub in [app, windows] {
            let item = NSMenuItem()
            item.submenu = sub
            bar.addItem(item)
        }
        return bar
    }

    private func fail(_ text: String) -> Never {
        let alert = NSAlert()
        alert.messageText = "ExtendX"
        alert.informativeText = text
        alert.runModal()
        exit(1)
    }
}

let delegate = App()
NSApplication.shared.delegate = delegate
NSApplication.shared.setActivationPolicy(.regular)
NSApplication.shared.run()
