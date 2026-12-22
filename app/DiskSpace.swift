// Disk Space: menu bar app. Shows free space in the menu bar; the popover is a web page
// (web/index.html) rendered in a WKWebView. Scans and cleanups run backend.py on the
// Python that ships with macOS, as child processes, so macOS attributes file access to
// this app and remembers its privacy permissions.
//
// Build: install.sh (swiftc, no Xcode project needed).
import AppKit
import WebKit

let repo: String = Bundle.main.object(forInfoDictionaryKey: "DSRepoPath") as? String
    ?? FileManager.default.currentDirectoryPath
let home = FileManager.default.homeDirectoryForCurrentUser.path
let scanInterval: TimeInterval = 15 * 60
let updateInterval: TimeInterval = 6 * 3600
let badgeBytes: Int64 = 5_000_000_000

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, NSPopoverDelegate {
    var statusItem: NSStatusItem!
    let popover = NSPopover()
    var web: WKWebView!
    var report: [String: Any]?
    var reportJSON = "null"
    var scanning = false
    var updateAvailable = false
    var permTimer: Timer?
    var fdaWatch: Timer?
    let defaults = UserDefaults.standard

    // MARK: lifecycle

    func applicationDidFinishLaunching(_ note: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.target = self
        statusItem.button?.action = #selector(statusClicked)
        statusItem.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        statusItem.button?.imagePosition = .imageLeading

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "ds")
        web = WKWebView(frame: NSRect(x: 0, y: 0, width: 400, height: 720), configuration: config)
        web.setValue(false, forKey: "drawsBackground")
        let webDir = URL(fileURLWithPath: repo + "/web")
        web.loadFileURL(webDir.appendingPathComponent("index.html"), allowingReadAccessTo: webDir)
        let vc = NSViewController()
        vc.view = web
        popover.contentViewController = vc
        popover.contentSize = NSSize(width: 400, height: 720)
        popover.behavior = .transient
        popover.delegate = self

        refreshTitle()
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.refreshTitle() }
        Timer.scheduledTimer(withTimeInterval: scanInterval, repeats: true) { [weak self] _ in self?.scan() }
        Timer.scheduledTimer(withTimeInterval: updateInterval, repeats: true) { [weak self] _ in self?.checkUpdate() }
        if onboarded { scan() } else { DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.showPopover() } }
        checkUpdate()
    }

    var onboarded: Bool { defaults.bool(forKey: "onboarded") }
    var excluded: [String] { defaults.stringArray(forKey: "excluded") ?? [] }

    /// Opening the app again (Finder, Spotlight, `open`) shows the popover
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        showPopover()
        return false
    }

    let isPreview = Bundle.main.bundlePath.contains("/build/preview/")

    @objc func statusClicked() {
        // Right-click (or Control-click) shows a small menu with Quit
        if let e = NSApp.currentEvent, e.type == .rightMouseUp || e.modifierFlags.contains(.control) {
            let menu = NSMenu()
            menu.addItem(withTitle: "Rescan", action: #selector(rescanFromMenu), keyEquivalent: "").target = self
            menu.addItem(.separator())
            menu.addItem(withTitle: "Quit Disk Space", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
            statusItem.menu = menu
            statusItem.button?.performClick(nil)
            statusItem.menu = nil
            return
        }
        togglePopover()
    }

    @objc func rescanFromMenu() { scan() }

    @objc func togglePopover() {
        popover.isShown ? popover.performClose(nil) : showPopover()
    }

    func showPopover() {
        guard let button = statusItem.button else { return }
        NSApp.activate(ignoringOtherApps: true)
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        push()
        refreshTrash()
        // Access was just granted: the last scan left out Downloads and the Trash
        if hasFullDiskAccess, let r = report, r["trash"] is NSNull { scan() }
        // While setup is open, notice when Full Disk Access gets switched on in System Settings
        permTimer?.invalidate()
        if !onboarded {
            permTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.push() }
        }
    }

    func popoverDidClose(_ note: Notification) { permTimer?.invalidate() }

    // MARK: menu bar title

    func freeBytes() -> (free: Int64, total: Int64)? {
        let url = URL(fileURLWithPath: "/")
        guard let v = try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeTotalCapacityKey]),
              let free = v.volumeAvailableCapacityForImportantUsage, let total = v.volumeTotalCapacity else { return nil }
        return (free, Int64(total))
    }

    func refreshTitle() {
        guard let button = statusItem.button else { return }
        guard let (free, _) = freeBytes() else { button.title = " ??GB"; return }
        let gb = Double(free) / 1e9
        let (symbol, color): (String, NSColor) =
            gb > 30 ? ("internaldrive.fill", .systemGreen) :
            gb > 20 ? ("internaldrive.fill", .systemYellow) :
            gb > 10 ? ("exclamationmark.triangle.fill", .systemOrange) : ("xmark.circle.fill", .systemRed)
        if let img = NSImage(systemSymbolName: symbol, accessibilityDescription: "Disk space")?
            .withSymbolConfiguration(.init(paletteColors: [color])) {
            button.image = img
        }
        var badge = ""
        if let r = report {
            if ((r["cleanable"] as? NSNumber)?.int64Value ?? 0) >= badgeBytes { badge += " •" }
            if r["reboot_due"] as? Bool == true { badge += " ↻" }
        }
        button.title = String(format: " %.0fGB", gb) + badge
    }

    // MARK: permissions

    /// Full Disk Access can't be queried directly. Listing ~/.Trash works only with it, never
    /// shows a prompt, and is exactly what the Trash features need. (The usual TCC.db probe
    /// fails on macOS 27 even with access.)
    var hasFullDiskAccess: Bool {
        (try? FileManager.default.contentsOfDirectory(atPath: home + "/.Trash")) != nil
    }

    /// Scan roots that live on another volume (e.g. ~/dev on an external drive) trigger the
    /// "removable volume" prompt.
    var externalRoots: [String] {
        let dev = (home + "/dev" as NSString).resolvingSymlinksInPath
        return dev.hasPrefix("/Volumes/") ? [dev] : []
    }

    var loginItemInstalled: Bool {
        FileManager.default.fileExists(atPath: home + "/Library/LaunchAgents/com.diskspace.menubar.plist")
    }

    /// Size of ~/.Trash, or nil when macOS won't let us look (no Full Disk Access)
    func trashBytes() -> Int64? {
        let url = URL(fileURLWithPath: home + "/.Trash")
        guard (try? FileManager.default.contentsOfDirectory(atPath: url.path)) != nil else { return nil }
        var total: Int64 = 0
        let keys: [URLResourceKey] = [.totalFileAllocatedSizeKey, .isRegularFileKey]
        if let e = FileManager.default.enumerator(at: url, includingPropertiesForKeys: keys) {
            for case let f as URL in e {
                if let v = try? f.resourceValues(forKeys: Set(keys)), v.isRegularFile == true {
                    total += Int64(v.totalFileAllocatedSize ?? 0)
                }
            }
        }
        return total
    }

    /// Measure the Trash in the background and send it to the page
    /// Whether macOS already lets this app talk to Finder. Never shows a prompt.
    var canAskFinder: Bool {
        let target = NSAppleEventDescriptor(bundleIdentifier: "com.apple.finder")
        return AEDeterminePermissionToAutomateTarget(target.aeDesc, typeWildCard, typeWildCard, false) == noErr
    }

    /// How many items Finder sees in the Trash (nil if Finder can't be asked). Works without Full Disk Access.
    func finderTrashCount() -> Int? {
        guard canAskFinder else { return nil }
        var err: NSDictionary?
        let r = NSAppleScript(source: "tell application \"Finder\" to count items of trash")?.executeAndReturnError(&err)
        return err == nil ? r.map { Int($0.int32Value) } : nil
    }

    func refreshTrash(extra: [String: Any] = [:]) {
        DispatchQueue.global(qos: .userInitiated).async {
            let size = self.trashBytes()
            // Can't look inside the Trash, but a cleanup reminder is showing: ask Finder whether it's been emptied since
            let gone = size == nil && self.defaults.object(forKey: "lastCleanup") != nil && self.finderTrashCount() == 0
            DispatchQueue.main.async {
                var msg = extra
                if gone { self.defaults.removeObject(forKey: "lastCleanup"); msg["trashGone"] = true }
                msg["trashBytes"] = size.map { NSNumber(value: $0) } ?? NSNull()
                self.push(extra: msg)
            }
        }
    }

    // MARK: state to the page

    func push(extra: [String: Any] = [:]) {
        var state: [String: Any] = [
            "onboarded": onboarded,
            "perms": ["fda": hasFullDiskAccess, "downloads": hasFullDiskAccess || defaults.bool(forKey: "downloadsAllowed")],
            "externalRoots": !externalRoots.isEmpty,
            "loginItem": loginItemInstalled,
            "scanning": scanning,
            "update": updateAvailable,
            "excluded": excluded,
        ]
        // What the last cleanup(s) put in the Trash; kept until it's emptied, so the
        // reminder survives restarts
        if let c = defaults.dictionary(forKey: "lastCleanup") { state["lastCleanup"] = c }
        if let (free, total) = freeBytes() { state["free"] = free; state["total"] = total }
        for (k, v) in extra { state[k] = v }
        guard let data = try? JSONSerialization.data(withJSONObject: state),
              var json = String(data: data, encoding: .utf8) else { return }
        // The report is already JSON; splice it in rather than re-encoding
        if extra["withReport"] as? Bool == true || report != nil {
            json.removeLast()
            json += ",\"report\":\(reportJSON)}"
        }
        web.evaluateJavaScript("window.ds && window.ds.receive(\(json))")
    }

    // MARK: backend

    func runBackend(_ args: [String], input: Data? = nil, done: @escaping (Data) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            p.arguments = [repo + "/backend.py"] + args
            p.currentDirectoryURL = URL(fileURLWithPath: repo)
            let out = Pipe(), inp = Pipe()
            p.standardOutput = out
            p.standardInput = inp
            p.standardError = FileHandle.standardError
            do { try p.run() } catch {
                NSLog("Disk Space: backend failed to start: \(error)")
                DispatchQueue.main.async { done(Data()) }
                return
            }
            if let input = input { inp.fileHandleForWriting.write(input) }
            try? inp.fileHandleForWriting.close()
            let data = out.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            DispatchQueue.main.async { done(data) }
        }
    }

    func scan() {
        guard !scanning else { return }
        scanning = true
        push()
        var args = ["scan"]
        // Never trigger a privacy prompt from a background scan: skip what isn't allowed yet
        let fda = hasFullDiskAccess
        if !fda && !defaults.bool(forKey: "downloadsAllowed") { args.append("--skip-downloads") }
        if !fda { args.append("--skip-trash") }
        let started = Date()
        runBackend(args) { [weak self] data in
            guard let self = self else { return }
            self.scanning = false
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let json = String(data: data, encoding: .utf8) {
                self.report = obj
                self.reportJSON = json
                print("\(Date()) scan took \(Int(Date().timeIntervalSince(started)))s", to: &stdout)
            }
            self.refreshTitle()
            self.push(extra: ["withReport": true])
        }
    }

    func checkUpdate() {
        runBackend(["update-check"]) { [weak self] data in
            guard let self = self,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
            self.updateAvailable = obj["available"] as? Bool == true
            self.push()
        }
    }

    // MARK: messages from the page

    func userContentController(_ uc: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "ready":
            push(extra: ["withReport": report != nil])
        case "scan":
            scan()
        case "act":
            guard let items = body["items"],
                  let input = try? JSONSerialization.data(withJSONObject: items) else { return }
            runBackend(["act"], input: input) { [weak self] data in
                let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                self?.refreshTrash(extra: ["results": obj["results"] ?? [["label": "Cleanup", "ok": false, "error": "No response"]]])
                self?.scan()
            }
        case "reveal":
            if let path = body["path"] as? String {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            }
        case "open":
            if let s = body["url"] as? String, let url = URL(string: s) { NSWorkspace.shared.open(url) }
        case "openApp":
            if let name = body["name"] as? String,
               let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: name == "Xcode" ? "com.apple.dt.Xcode" : name) {
                NSWorkspace.shared.openApplication(at: url, configuration: .init())
            }
        case "openTrash":
            NSWorkspace.shared.open(URL(fileURLWithPath: home + "/.Trash"))
        case "openFDA":
            // A grant left over from an older build shows as on but no longer works. Clear it,
            // so the list has no dead entry and adding the app is the only step.
            if !hasFullDiskAccess, let id = Bundle.main.bundleIdentifier {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: "/usr/bin/tccutil")
                p.arguments = ["reset", "SystemPolicyAllFiles", id]
                p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
                try? p.run(); p.waitUntilExit()
            }
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!)
            // macOS has no prompt for this. Show the app in Finder so it can be dragged into the list,
            // then watch for the switch and rescan the moment access works.
            NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])
            fdaWatch?.invalidate()
            var tries = 0
            fdaWatch = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] t in
                guard let self = self else { t.invalidate(); return }
                tries += 1
                if self.hasFullDiskAccess {
                    t.invalidate(); self.push(); self.refreshTrash(); self.scan()
                } else if tries > 300 { t.invalidate() }
            }
        case "askFolders":
            // Reading each folder makes macOS show its prompt now, one after another
            DispatchQueue.global().async {
                let ok = (try? FileManager.default.contentsOfDirectory(atPath: home + "/Downloads")) != nil
                for root in self.externalRoots { _ = try? FileManager.default.contentsOfDirectory(atPath: root) }
                DispatchQueue.main.async {
                    self.defaults.set(ok, forKey: "downloadsAllowed")
                    self.push()
                }
            }
        case "exclude", "include":
            // Items you excluded are never picked by Clean recommended
            guard let id = body["id"] as? String else { return }
            var list = excluded.filter { $0 != id }
            if cmd == "exclude" { list.append(id) }
            defaults.set(list, forKey: "excluded")
        case "cleaned":
            if let c = body["cleanup"] as? [String: Any] { defaults.set(c, forKey: "lastCleanup") }
        case "clearCleanup":
            defaults.removeObject(forKey: "lastCleanup")
        case "emptyTrash":
            emptyTrash()
        case "enableLogin":
            enableLoginItem()
            push()
        case "skip":
            break
        case "finishOnboarding":
            defaults.set(true, forKey: "onboarded")
            permTimer?.invalidate()
            scan()
        case "installUpdate":
            runBackend(["update-apply"]) { [weak self] data in
                let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                let ok = obj["ok"] as? Bool == true
                self?.push(extra: ["results": [["label": "Update", "ok": ok, "error": obj["message"] ?? "failed"]]])
            }
        case "quit":
            NSApp.terminate(nil)
        default:
            break
        }
    }

    /// Deletes everything in the Trash for good (the page confirms first). With Full Disk
    /// Access the files are removed directly; without it, Finder is asked to empty the Trash,
    /// which macOS asks permission for once.
    func emptyTrash() {
        let before = freeBytes()?.free ?? 0
        // Show the space coming back while Finder works
        let progress = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            self.push(extra: ["emptyFreed": max(0, (self.freeBytes()?.free ?? before) - before)])
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let fm = FileManager.default
            let trash = home + "/.Trash"
            var error = ""
            var alreadyEmpty = false
            if let names = try? fm.contentsOfDirectory(atPath: trash) {
                var failed: [String] = []
                for name in names where name != ".DS_Store" {
                    do { try fm.removeItem(atPath: trash + "/" + name) } catch { failed.append(name) }
                }
                if !failed.isEmpty {
                    error = "\(failed.count) item(s) couldn't be deleted (locked or in use): " + failed.prefix(3).joined(separator: ", ")
                }
            } else {
                if self.finderTrashCount() == 0 {
                    alreadyEmpty = true
                } else {
                    // Emptying tens of GB can outlast the default 2-minute wait for Finder's answer
                    var err: NSDictionary?
                    NSAppleScript(source: "with timeout of 900 seconds\ntell application \"Finder\" to empty trash\nend timeout")?.executeAndReturnError(&err)
                    if let err = err {
                        let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                        let left = self.finderTrashCount()
                        if left == 0 {
                            // Finder reported a problem but the Trash is empty: it worked
                        } else if code == -1743 {
                            error = "macOS hasn't allowed Disk Space to control Finder. Turn it on in System Settings › Privacy & Security › Automation, or empty the Trash from the Dock."
                        } else if let left = left {
                            error = "Finder couldn't delete \(left) item\(left == 1 ? "" : "s"), probably locked or in use. Open the Trash to see what's left."
                        } else {
                            error = err[NSAppleScript.errorMessage] as? String ?? "Finder refused"
                        }
                    }
                }
            }
            // APFS frees space a moment after the delete
            Thread.sleep(forTimeInterval: 1.5)
            DispatchQueue.main.async {
                progress.invalidate()
                let freed = max(0, (self.freeBytes()?.free ?? before) - before)
                if error.isEmpty { self.defaults.removeObject(forKey: "lastCleanup") }
                self.refreshTitle()
                self.refreshTrash(extra: ["emptied": ["ok": error.isEmpty, "error": error, "freed": freed, "alreadyEmpty": alreadyEmpty]])
            }
        }
    }

    /// Writes the LaunchAgent install.sh normally installs; it takes effect at next login.
    func enableLoginItem() {
        let template = repo + "/com.diskspace.menubar.plist"
        guard var text = try? String(contentsOfFile: template, encoding: .utf8) else { return }
        text = text.replacingOccurrences(of: "__APP__", with: Bundle.main.executablePath ?? "")
            .replacingOccurrences(of: "__REPO__", with: repo)
            .replacingOccurrences(of: "__HOME__", with: home)
        try? text.write(toFile: home + "/Library/LaunchAgents/com.diskspace.menubar.plist", atomically: true, encoding: .utf8)
    }
}

var stdout = FileHandle.standardOutput
extension FileHandle: @retroactive TextOutputStream {
    public func write(_ string: String) { write(string.data(using: .utf8)!) }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
