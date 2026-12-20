import AppKit
import SwiftUI

private final class StatusPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

private struct NotchView: View {
    @ObservedObject var model: VoiceModel
    private let mint = Color(red: 0.52, green: 0.91, blue: 0.78)

    var body: some View {
        VStack(spacing: 0) {
            header
            if model.setup { setup }
            else if model.expanded { controls }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Color(white: 0.055))
        .clipShape(RoundedRectangle(cornerRadius: 15, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .strokeBorder(.white.opacity(0.11), lineWidth: 0.6)
        }
        .buttonStyle(.plain)
        .preferredColorScheme(.dark)
    }

    private var header: some View {
        HStack(spacing: 6) {
            Image(systemName: !model.enabled && !model.connecting ? "waveform.slash" : "waveform")
                .foregroundStyle(model.hasJobs || model.setup ? mint : Color.secondary)
                .font(.system(size: 12, weight: .semibold))
            if model.expanded || model.setup || model.notice != nil || model.installing != nil {
                Text(model.setup ? "ParaShoot" : model.label)
                    .font(.system(size: 12, weight: .medium))
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
                    .layoutPriority(1)
            }
            if model.expanded || model.setup { Spacer(minLength: 2) }
            if let waiting = model.status?.queued.count, waiting > 0, !model.setup {
                Text(String(waiting)).font(.system(size: 11, design: .rounded)).foregroundStyle(.secondary)
            }
            if model.hasJobs {
                Button(action: model.cancel) {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 9)).frame(width: 20, height: 22).contentShape(Rectangle())
                }.help("Stop speech and clear queue (⌃⌥.)").accessibilityLabel("Stop speech")
            }
            if model.setup || model.expanded {
                Button {
                    model.setup = false
                    model.expanded = false
                    model.redraw?()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .medium)).frame(width: 20, height: 22)
                        .foregroundStyle(.secondary).contentShape(Rectangle())
                }.help("Close").accessibilityLabel("Close panel")
            } else if model.installing == nil && model.notice == nil {
                Button {
                    model.expanded = true
                    model.redraw?()
                } label: {
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8, weight: .semibold)).frame(width: 17, height: 22)
                        .foregroundStyle(.secondary).contentShape(Rectangle())
                }.help("Expand controls").accessibilityLabel("Expand voice controls")
            }
        }
        .padding(.horizontal, 11)
        .frame(height: model.expanded || model.setup ? 34 : 30)
    }

    private var setup: some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            Text("Open the speech bar with ⌃⌥J. Type a message and press Return. Stop with ⌃⌥.")
                .fixedSize(horizontal: false, vertical: true)
            Text("In ChatGPT, open Skydive settings. Edit Custom instructions and paste the copied text.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button { model.onCopy?() } label: {
                    Label("Copy instructions", systemImage: "doc.on.doc")
                        .foregroundStyle(mint)
                        .padding(.horizontal, 9).padding(.vertical, 6)
                        .background(mint.opacity(0.12), in: RoundedRectangle(cornerRadius: 7))
                }
                if model.status != nil && !model.enabled {
                    Button("Turn on") { model.changeSession(.native) }.disabled(model.changingSession != nil)
                } else {
                    Button("Test voice") { model.test(hebrew: false) }.disabled(!model.enabled)
                }
            }
            Text(model.notice ?? model.shortcutWarning ?? model.label)
                .foregroundStyle(.secondary).font(.system(size: 11)).lineLimit(2)
            if model.status?.backends["native"]?.hebrew == false {
                Text("Hebrew voice missing · Open Language → Set up a Hebrew voice in the ParaShoot menu.")
                    .foregroundStyle(.secondary).font(.system(size: 11)).fixedSize(horizontal: false, vertical: true)
            }
        }
        .font(.system(size: 12))
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 14)
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 8) {
            Divider()
            if let status = model.status {
                HStack(spacing: 5) {
                    ForEach(voiceNames.indices, id: \.self) { index in
                        let engine = voiceNames[index]
                        let available = status.backends[engine.0]?.available == true
                        let download = !available && ServiceHost.shared.supportsModel(engine.0)
                        segment(engine.1, chosen: status.default_backend == engine.0, download: download) {
                            model.setEngine(engine.0)
                        }
                        .disabled(model.installing != nil)
                    }
                }
                HStack(spacing: 5) {
                    ForEach(languageNames.indices, id: \.self) { index in
                        let language = languageNames[index]
                        segment(language.1, chosen: status.language == language.0) {
                            model.setLanguage(language.0)
                        }
                    }
                }
                HStack {
                    Button {
                        if model.enabled { model.test(hebrew: status.language == "he") }
                        else { model.changeSession(.native) }
                    } label: {
                        Label(model.enabled ? "Test voice" : "Turn on", systemImage: model.enabled ? "play.fill" : "power")
                            .font(.system(size: 11, weight: .medium)).foregroundStyle(mint)
                    }
                    .disabled(model.changingSession != nil)
                    Spacer()
                    if status.language == "he" && status.backends["native"]?.hebrew == false {
                        Text("Add Hebrew in Settings")
                            .font(.system(size: 10)).foregroundStyle(.secondary)
                    } else if let delay = status.recent.last(where: { $0.first_play_ms != nil })?.first_play_ms {
                        Text(String(format: "Player start %.0f ms", delay))
                            .font(.system(size: 10)).monospacedDigit().foregroundStyle(.secondary)
                    }
                }.frame(height: 19)
            } else {
                Text(ServiceHost.shared.startupIssue ?? (model.connecting ? "Connecting to the local voice service…" : "Use Retry voice service in the ParaShoot menu."))
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 13)
    }

    private func segment(_ text: String, chosen: Bool, download: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Text(text).font(.system(size: 11, weight: .medium))
                if download { Image(systemName: "arrow.down.circle").font(.system(size: 10)) }
            }
            .frame(maxWidth: .infinity).frame(height: 24)
            .foregroundStyle(chosen ? mint : Color(white: 0.76))
            .background(chosen ? mint.opacity(0.12) : Color(white: 0.115), in: RoundedRectangle(cornerRadius: 7))
            .contentShape(Rectangle())
        }
        .accessibilityLabel(download ? "Get \(text)" : text)
    }
}

private final class ClickHost: NSHostingView<NotchView> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

// Keep the automatic state compact. The keyboard input is a different panel.
final class Notch {
    private let panel = StatusPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                                    backing: .buffered, defer: false)
    private let model: VoiceModel

    init(model: VoiceModel) {
        self.model = model
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let host = ClickHost(rootView: NotchView(model: model))
        host.sizingOptions = []
        panel.contentView = host
    }

    func update() {
        let show = model.setup || model.expanded || model.notice != nil ||
            (!model.quietDisplay && (model.hasJobs || model.installing != nil))
        guard show else {
            if panel.isVisible { panel.orderOut(nil) }
            return
        }
        guard let screen = NSScreen.screens.first(where: { $0.auxiliaryTopRightArea != nil })
                ?? NSScreen.main ?? NSScreen.screens.first else { return }
        let size: NSSize
        if model.setup { size = NSSize(width: 324, height: 225) }
        else if model.expanded { size = NSSize(width: 264, height: 139) }
        else if model.notice != nil { size = NSSize(width: 248, height: 30) }
        else if model.installing != nil { size = NSSize(width: 164, height: 30) }
        else { size = NSSize(width: model.status?.queued.isEmpty == false ? 100 : 85, height: 30) }
        let visible = screen.visibleFrame
        let proposedX = screen.auxiliaryTopRightArea.map { $0.minX + 6 } ?? (visible.maxX - size.width - 12)
        let x = min(max(visible.minX + 8, proposedX), visible.maxX - size.width - 8)
        let frame = NSRect(x: x, y: visible.maxY - size.height - 3, width: size.width, height: size.height)
        if frame != panel.frame { panel.setFrame(frame, display: true) }
        if !panel.isVisible { panel.orderFrontRegardless() }
    }
}
