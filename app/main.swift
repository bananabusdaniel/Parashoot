import AppKit
import ServiceManagement

private final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let model = VoiceModel()
    private let shortcuts = VoiceShortcuts()
    private let entry = SpeechEntry()
    private lazy var notch = Notch(model: model)
    private var item: NSStatusItem?
    private var observer: NSObjectProtocol?
    private var exporting = false
    private var shortcutsInUse: [String] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "ParaShoot")
        statusItem.button?.toolTip = "ParaShoot"
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        menuNeedsUpdate(menu)
        statusItem.menu = menu
        item = statusItem

        model.redraw = { [weak self] in self?.notch.update() }
        model.onInstall = { [weak self] engine in self?.offerInstall(engine) }
        model.onCopy = { [weak self] in self?.copyInstructions() }
        entry.onSubmit = { [weak self] text, replacing in self?.model.speak(text, replacing: replacing) }
        entry.onSession = { [weak self] command in self?.model.changeSession(command) }
        entry.onError = { [weak self] error in self?.model.show(error) }
        shortcuts.openEntry = { [weak self] in self?.openEntry() }
        shortcuts.stopSpeech = { [weak self] in self?.stopSpeech() }
        registerShortcuts()
        observer = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.notch.update() }
        ServiceHost.shared.start()
        model.start()
        if !UserDefaults.standard.bool(forKey: "OnboardingShown") {
            showSetup()
            UserDefaults.standard.set(true, forKey: "OnboardingShown")
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showControls()
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let observer { NotificationCenter.default.removeObserver(observer) }
        shortcuts.unregister()
        entry.dismiss()
        model.shutdown()
        ServiceHost.shared.stop()
    }

    @discardableResult
    private func add(_ menu: NSMenu, _ title: String, _ action: Selector? = nil,
                     value: Any? = nil, checked: Bool = false, enabled: Bool = true) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        item.representedObject = value
        item.state = checked ? .on : .off
        item.isEnabled = enabled
        menu.addItem(item)
        return item
    }

    private func submenu(_ parent: NSMenu, _ name: String) -> NSMenu {
        let child = NSMenu(title: name)
        child.autoenablesItems = false
        add(parent, name).submenu = child
        return child
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let online = model.status != nil
        let muted = online && !model.enabled && model.changingSession == nil
        add(menu, "ParaShoot  ·  " + (muted ? "Muted" : model.label), enabled: false)
        if model.status == nil {
            add(menu, "Retry voice service", #selector(retryService))
        } else if model.changingSession == nil {
            if muted { add(menu, "Turn on ParaShoot", #selector(turnOn)) }
            else { add(menu, "Turn off ParaShoot", #selector(turnOff)) }
        }
        if let warning = model.shortcutWarning {
            add(menu, warning, enabled: false)
            add(menu, "Retry shortcuts", #selector(registerShortcuts))
        }
        menu.addItem(.separator())
        add(menu, muted ? "Speak text… (commands only)     ⌃⌥J" : "Speak text…     ⌃⌥J", #selector(openEntry))
        add(menu, "Stop and clear queue     ⌃⌥.", #selector(stopSpeech), enabled: online)
        add(menu, "Voice controls", #selector(showControls))
        let voices = submenu(menu, "Voice engine")
        for (key, title) in voiceNames {
            let available = model.status?.backends[key]?.available == true
            let warm = model.status?.backends[key]?.warm == true
            let action: String
            if let pid = model.status?.backends[key]?.worker_pid {
                let state = model.status?.backends[key]?.unloading == true ? "Unloading" : (warm ? "Loaded" : "Loading")
                action = "  ·  \(state)  ·  PID \(pid)"
            } else if available || key == "native" {
                action = ""
            } else {
                action = ServiceHost.shared.supportsModel(key) ? "  ·  Download…" : "  ·  Full build…"
            }
            add(voices, title + action, #selector(selectEngine(_:)), value: key,
                checked: model.status?.default_backend == key, enabled: online && model.installing == nil)
        }
        voices.addItem(.separator())
        add(voices, "Warm selected engine", #selector(warm), enabled: model.enabled && !model.hasJobs)
        let language = submenu(menu, "Language")
        for (key, title) in languageNames {
            add(language, title, #selector(selectLanguage(_:)), value: key,
                checked: model.status?.language == key, enabled: online)
        }
        language.addItem(.separator())
        add(language, "Test English", #selector(testEnglish), enabled: model.enabled)
        add(language, "בדיקת קול בעברית", #selector(testHebrew), enabled: model.enabled)
        add(language, "Set up a Hebrew voice…", #selector(hebrewHelp))
        let rates = submenu(menu, "Speech speed")
        for rate in [0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.5] {
            add(rates, String(format: "%.1f×", rate), #selector(selectRate(_:)), value: NSNumber(value: rate),
                checked: abs((model.status?.rate ?? 1.0) - rate) < 0.001, enabled: online)
        }
        menu.addItem(.separator())
        add(menu, "Set up Skydive…", #selector(showSetup))
        add(menu, "Copy Skydive instructions", #selector(copyInstructions))
        add(menu, "Show optional skill in Finder", #selector(showSkill))
        add(menu, "Show activity near the notch", #selector(toggleActivity), checked: !model.quietDisplay)
        add(menu, "Open at login", #selector(toggleLogin), checked: SMAppService.mainApp.status == .enabled)
        add(menu, exporting ? "Exporting diagnostics…" : "Export diagnostics…", #selector(exportDiagnostics),
            enabled: !exporting)
        menu.addItem(.separator())
        add(menu, "Quit ParaShoot", #selector(quit)).keyEquivalent = "q"
    }

    @objc private func registerShortcuts() {
        shortcutsInUse = shortcuts.register()
        model.shortcutWarning = shortcutsInUse.isEmpty ? nil :
            "Shortcut unavailable  " + shortcutsInUse.joined(separator: ", ")
        if let warning = model.shortcutWarning { model.show(warning) }
    }

    @objc private func showSetup() {
        model.setup = true
        model.expanded = false
        notch.update()
    }

    @objc private func showControls() {
        model.expanded = true
        model.setup = false
        notch.update()
    }

    @objc private func toggleActivity() {
        model.quietDisplay.toggle()
        UserDefaults.standard.set(model.quietDisplay, forKey: "HideActivity")
        notch.update()
    }

    @objc private func openEntry() {
        model.expanded = false
        model.setup = false
        notch.update()
        entry.open(muted: model.status != nil && !model.enabled)
    }

    @objc private func turnOn() { model.changeSession(.native) }
    @objc private func turnOff() { model.changeSession(.off) }

    @objc private func stopSpeech() {
        if entry.isShown { entry.dismiss() }
        model.cancel()
    }

    @objc private func selectEngine(_ sender: NSMenuItem) {
        if let key = sender.representedObject as? String { model.setEngine(key) }
    }

    @objc private func selectLanguage(_ sender: NSMenuItem) {
        if let key = sender.representedObject as? String { model.setLanguage(key) }
    }

    @objc private func selectRate(_ sender: NSMenuItem) {
        if let rate = sender.representedObject as? NSNumber { model.setRate(rate.doubleValue) }
    }

    @objc private func retryService() {
        ServiceHost.shared.retry()
        model.refresh()
    }

    @objc private func warm() { model.prepare() }
    @objc private func testEnglish() { model.test(hebrew: false) }
    @objc private func testHebrew() {
        if model.status?.backends["native"]?.hebrew == false { hebrewHelp() }
        else { model.test(hebrew: true) }
    }

    @objc private func hebrewHelp() {
        explain("Hebrew speech on this Mac",
                "In System Settings, open Accessibility → Read & Speak and manage system voices. Add a Hebrew voice, let it finish downloading, then reopen ParaShoot and test Hebrew from the Language menu. Hebrew passages use a Mac voice with every engine.")
    }

    @objc private func toggleLogin() {
        do {
            let startup = SMAppService.mainApp
            switch startup.status {
            case .enabled: try startup.unregister()
            case .requiresApproval: SMAppService.openSystemSettingsLoginItems()
            default:
                try startup.register()
                if startup.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
            }
        } catch {
            explain("Login item unavailable",
                    "Put ParaShoot in Applications, then check Login Items in System Settings.")
        }
    }

    @objc private func copyInstructions() {
        guard let file = Bundle.main.url(forResource: "Skydive", withExtension: "md"),
              let text = try? String(contentsOf: file, encoding: .utf8), !text.isEmpty else {
            model.show("Instructions missing from app")
            return
        }
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        model.show(pasteboard.setString(text, forType: .string) ? "Instructions copied" : "Copy failed")
    }

    @objc private func showSkill() {
        guard let file = Bundle.main.url(forResource: "SKILL", withExtension: "md") else {
            model.show("Skill missing from app")
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([file])
    }

    @objc private func exportDiagnostics() {
        guard !exporting else { return }
        exporting = true
        ServiceHost.shared.exportReport { [weak self] success, message in
            self?.exporting = false
            if success { self?.model.show(message) }
            else { self?.explain("Couldn’t export diagnostics", message) }
        }
    }

    @objc private func quit() { NSApp.terminate(nil) }

    private func explain(_ title: String, _ message: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.runModal()
    }

    private func offerInstall(_ engine: String) {
        guard model.installing == nil, ["kokoro", "qwen"].contains(engine) else { return }
        let name = engine == "kokoro" ? "Kokoro" : "Qwen"
        guard ServiceHost.shared.supportsModel(engine) else {
            explain("Get \(name) in the full build",
                    "This edition includes Mac speech. Install the full ParaShoot app to use downloadable neural voices.")
            return
        }
        let headroom = engine == "kokoro" ? "2 GB" : "6 GB"
        let alert = NSAlert()
        alert.messageText = "Download \(name) to this Mac?"
        alert.informativeText = "Allow \(headroom) of free space for the download and setup. Installation can take several minutes. Your current voice stays selected until you choose another."
        alert.addButton(withTitle: "Download")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        model.installing = engine
        notch.update()
        ServiceHost.shared.installModel(engine) { [weak self] ok, message in
            self?.model.installing = nil
            self?.model.refresh()
            if ok { self?.model.show("\(name) installed · Select in menu") }
            else { self?.explain("Couldn’t install \(name)", message) }
            self?.notch.update()
        }
    }
}

let application = NSApplication.shared
private let delegate = AppDelegate()
application.delegate = delegate
application.run()
