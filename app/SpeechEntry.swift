import AppKit
import Carbon.HIToolbox

// Carbon only registers the two explicit shortcuts. No global keyboard monitor,
// event tap, screen capture or Accessibility service is required.
final class VoiceShortcuts {
    var openEntry: (() -> Void)?
    var stopSpeech: (() -> Void)?
    private var handler: EventHandlerRef?
    private var keys: [EventHotKeyRef] = []

    func register() -> [String] {
        unregister()
        let callback: EventHandlerUPP = { _, event, context in
            guard let event, let context else { return OSStatus(eventNotHandledErr) }
            var key = EventHotKeyID()
            let result = GetEventParameter(event, EventParamName(kEventParamDirectObject),
                EventParamType(typeEventHotKeyID), nil, numericCast(MemoryLayout<EventHotKeyID>.size), nil, &key)
            guard result == noErr, key.signature == 0x50534854 else { return OSStatus(eventNotHandledErr) }
            let owner = Unmanaged<VoiceShortcuts>.fromOpaque(context).takeUnretainedValue()
            switch key.id {
            case 1: owner.openEntry?()
            case 2: owner.stopSpeech?()
            default: return OSStatus(eventNotHandledErr)
            }
            return noErr
        }
        let target = GetApplicationEventTarget()
        var event = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        guard InstallEventHandler(target, callback, 1, &event, Unmanaged.passUnretained(self).toOpaque(),
                                  &handler) == noErr else { return ["⌃⌥J", "⌃⌥."] }
        var failed: [String] = []
        let shortcuts: [(UInt32, UInt32, String)] = [
            (1, UInt32(kVK_ANSI_J), "⌃⌥J"),
            (2, UInt32(kVK_ANSI_Period), "⌃⌥.")
        ]
        for (number, code, label) in shortcuts {
            var ref: EventHotKeyRef?
            let id = EventHotKeyID(signature: 0x50534854, id: number)
            let result = RegisterEventHotKey(code, UInt32(controlKey | optionKey), id, target, 0, &ref)
            if result == noErr, let ref { keys.append(ref) } else { failed.append(label) }
        }
        return failed
    }

    func unregister() {
        for key in keys { UnregisterEventHotKey(key) }
        keys.removeAll()
        if let handler { RemoveEventHandler(handler) }
        handler = nil
    }
}

private final class SpeechInputPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

// Only an explicit shortcut or menu action can open this keyboard target.
// Hiding the nonactivating panel hands input back to the previous application.
// Never reactivate a different application after the user clicked away.
final class SpeechEntry: NSObject, NSWindowDelegate, NSTextFieldDelegate {
    private let panel: SpeechInputPanel
    private let field = NSTextField()
    private let message = NSTextField(labelWithString: "")
    var onSubmit: ((String, Bool) -> Void)?
    var onSession: ((VoiceSession) -> Void)?
    var onError: ((String) -> Void)?
    var isShown: Bool { panel.isVisible }
    private var dismissing = false

    override init() {
        panel = SpeechInputPanel(contentRect: NSRect(x: 0, y: 0, width: 396, height: 68),
                                 styleMask: [.borderless, .nonactivatingPanel],
                                 backing: .buffered, defer: false)
        super.init()
        panel.delegate = self
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.isReleasedWhenClosed = false
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = false
        panel.level = .popUpMenu
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle, .stationary]
        panel.appearance = NSAppearance(named: .darkAqua)
        panel.title = "ParaShoot speech input"

        let box = NSView(frame: NSRect(x: 0, y: 0, width: 396, height: 68))
        box.wantsLayer = true
        box.layer?.cornerRadius = 15
        box.layer?.backgroundColor = NSColor(white: 0.075, alpha: 1).cgColor
        box.layer?.borderColor = NSColor(white: 1, alpha: 0.16).cgColor
        box.layer?.borderWidth = 0.6
        panel.contentView = box

        let symbol = NSImageView(frame: NSRect(x: 14, y: 31, width: 20, height: 20))
        symbol.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "Speech input")
        symbol.contentTintColor = .systemMint
        box.addSubview(symbol)
        field.frame = NSRect(x: 42, y: 27, width: 337, height: 25)
        field.stringValue = ""
        field.font = .systemFont(ofSize: 15)
        field.textColor = .white
        field.alignment = .natural
        field.baseWritingDirection = .natural
        field.cell?.usesSingleLineMode = true
        field.cell?.isScrollable = true
        field.lineBreakMode = .byClipping
        field.isBezeled = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.placeholderString = "Speak with ParaShoot"
        field.isEditable = true
        field.isSelectable = true
        field.delegate = self
        field.target = self
        field.action = #selector(commit)
        field.setAccessibilityLabel("ParaShoot message")
        box.addSubview(field)

        message.frame = NSRect(x: 42, y: 9, width: 339, height: 15)
        message.font = .systemFont(ofSize: 11, weight: .medium)
        message.textColor = .secondaryLabelColor
        box.addSubview(message)
        panel.initialFirstResponder = field
    }

    func open(muted: Bool) {
        guard !isShown else {
            panel.makeKey()
            panel.makeFirstResponder(field)
            return
        }
        let screen = NSScreen.screens.first(where: { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) })
            ?? NSScreen.main ?? NSScreen.screens.first
        if let area = screen?.visibleFrame {
            panel.setFrameOrigin(NSPoint(x: area.midX - panel.frame.width / 2, y: area.maxY - 136))
        }
        field.stringValue = ""
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.2.2"
        message.stringValue = muted
            ? "ParaShoot \(version) muted  ·  /ps on to resume  ·  Esc to cancel"
            : "ParaShoot \(version)   ·   Return to speak   ·   Esc to cancel"
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(field)
        DispatchQueue.main.async { [weak self] in
            guard let self, self.isShown else { return }
            guard self.panel.isKeyWindow, self.field.currentEditor() != nil else {
                self.dismiss()
                self.onError?("Speech input could not focus")
                return
            }
            // Prevent the field editor from retaining stale messages in undo history.
            if let editor = self.field.currentEditor() as? NSTextView {
                editor.allowsUndo = false
                editor.isAutomaticSpellingCorrectionEnabled = false
                editor.isAutomaticTextReplacementEnabled = false
                editor.isAutomaticQuoteSubstitutionEnabled = false
            }
        }
    }

    func dismiss() {
        guard !dismissing else { return }
        dismissing = true
        field.currentEditor()?.string = ""
        field.stringValue = ""
        panel.orderOut(nil)
        dismissing = false
    }

    func windowDidResignKey(_ notification: Notification) {
        if isShown && !dismissing { dismiss() }
    }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
        guard !textView.hasMarkedText() else { return false }
        switch selector {
        case #selector(NSResponder.cancelOperation(_:)):
            dismiss()
            return true
        case #selector(NSResponder.insertNewline(_:)):
            commit()
            return true
        default: return false
        }
    }

    @objc private func commit() {
        guard isShown, panel.isKeyWindow else { return }
        let content = (field.currentEditor()?.string ?? field.stringValue)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty else { dismiss(); return }
        // Only the explicit input panel accepts control lines. Never interpret
        // a quoted command in speech, a test sentence, or an API utterance.
        let command = content.lowercased()
        if command.hasPrefix("/ps") {
            dismiss()
            switch command {
            case "/ps on", "/ps native": onSession?(.native)
            case "/ps kokoro": onSession?(.kokoro)
            case "/ps qwen": onSession?(.qwen)
            case "/ps off": onSession?(.off)
            default: onError?("Unknown /ps command")
            }
            return
        }
        guard content.unicodeScalars.count <= 2000 else {
            message.stringValue = "Shorten this message to 2,000 characters."
            return
        }
        let replacing = NSApp.currentEvent?.modifierFlags.contains(.command) == true
        dismiss()
        onSubmit?(content, replacing)
    }
}
