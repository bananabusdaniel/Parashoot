import AppKit
import Combine
import Foundation

struct VoiceAvailability: Decodable {
    let available: Bool
    let warm: Bool?
    let worker_pid: Int?
    let unloading: Bool?
    let hebrew: Bool?
    let reason: String?
}

struct SpeechJob: Decodable {
    let id: String
    let state: String
    let error_code: String?
    let first_play_ms: Double?
    let kind: String?
}

struct VoiceStatus: Decodable {
    let ok: Bool
    let service: String
    let enabled: Bool
    let default_backend: String
    let language: String
    let rate: Double
    let backends: [String: VoiceAvailability]
    let active: SpeechJob?
    let queued: [SpeechJob]
    let recent: [SpeechJob]
}

enum VoiceSession: String {
    case native, kokoro, qwen, off

    var name: String {
        switch self {
        case .native: return "Mac"
        case .kokoro: return "Kokoro"
        case .qwen: return "Qwen"
        case .off: return "Off"
        }
    }

    var body: [String: Any] {
        if self == .off { return ["enabled": false] }
        return ["enabled": true, "backend": rawValue]
    }
}

private struct SessionReply: Decodable {
    let ok: Bool
    let enabled: Bool
    let default_backend: String
    let language: String
    let rate: Double

    func confirms(_ command: VoiceSession) -> Bool {
        guard ok, enabled == (command != .off) else { return false }
        return !enabled || (default_backend == command.rawValue && language == "auto" && rate == 1.0)
    }
}

private struct ServiceProblem: Decodable {
    let error: String
}

enum VoiceAPIError: Error {
    case offline, malformed, denied, muted, unavailable, queueFull, tooLong
    var title: String {
        switch self {
        case .offline: return "Voice service offline"
        case .malformed: return "Unexpected service response"
        case .denied: return "Reconnect the voice service"
        case .muted: return "Muted · Use /ps on to resume"
        case .unavailable: return "Voice unavailable"
        case .queueFull: return "Speech queue full"
        case .tooLong: return "Shorten the message"
        }
    }
}

private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

// Keep the API bearer token and all utterances inside the local user session.
// No browser, query strings, shared cache, cookies, redirects or body logging.
private final class LocalSpeechAPI {
    private let session: URLSession
    private let tokenURL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/ParaShoot/service-token")

    init() {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.connectionProxyDictionary = [:]
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 3
        config.timeoutIntervalForResource = 5
        session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
    }

    deinit { session.invalidateAndCancel() }

    private func token() -> String? {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: tokenURL.path),
              attrs[.type] as? FileAttributeType == .typeRegular,
              let owner = attrs[.ownerAccountID] as? NSNumber, owner.uint32Value == getuid(),
              let mode = attrs[.posixPermissions] as? NSNumber, mode.intValue & 0o077 == 0,
              let size = attrs[.size] as? NSNumber, (32...256).contains(size.intValue),
              let value = try? String(contentsOf: tokenURL, encoding: .ascii) else { return nil }
        let key = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard key.count == 64, key.allSatisfy({ $0.isHexDigit }) else { return nil }
        return key
    }

    func request(_ path: String, body: [String: Any]? = nil,
                 completion: @escaping (Result<Data, VoiceAPIError>) -> Void) {
        guard ServiceHost.shared.ready,
              ["/status", "/speak", "/settings", "/cancel", "/warm", "/session"].contains(path),
              let url = URL(string: "http://127.0.0.1:8766" + path),
              let token = token() else { completion(.failure(.offline)); return }

        var request = URLRequest(url: url)
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            guard let bytes = try? JSONSerialization.data(withJSONObject: body) else {
                completion(.failure(.malformed))
                return
            }
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = bytes
        }
        session.dataTask(with: request) { data, response, _ in
            let result: Result<Data, VoiceAPIError>
            switch (response as? HTTPURLResponse)?.statusCode ?? 0 {
            case 200..<300:
                if let data, data.count <= 1_048_576 { result = .success(data) }
                else { result = .failure(.malformed) }
            case 401, 403: result = .failure(.denied)
            case 409: result = .failure(.muted)
            case 413: result = .failure(.tooLong)
            case 429: result = .failure(.queueFull)
            case 503:
                if let data, data.count <= 4096,
                   let issue = try? JSONDecoder().decode(ServiceProblem.self, from: data),
                   issue.error == "backend_unavailable" {
                    result = .failure(.unavailable)
                } else { result = .failure(.offline) }
            case 0: result = .failure(.offline)
            default: result = .failure(.malformed)
            }
            DispatchQueue.main.async { completion(result) }
        }.resume()
    }
}

let voiceNames = [("native", "Mac"), ("kokoro", "Kokoro"), ("qwen", "Qwen")]
let languageNames = [("auto", "Auto"), ("en", "English"), ("he", "עברית")]

final class VoiceModel: ObservableObject {
    @Published private(set) var status: VoiceStatus?
    @Published private(set) var enabled = false
    @Published private(set) var changingSession: VoiceSession?
    @Published private(set) var notice: String?
    @Published private(set) var connecting = true
    @Published var installing: String?
    @Published var setup = false
    @Published var expanded = false
    @Published var shortcutWarning: String?
    @Published var quietDisplay = UserDefaults.standard.bool(forKey: "HideActivity")
    var redraw: (() -> Void)?
    var onInstall: ((String) -> Void)?
    var onCopy: (() -> Void)?

    private let api = LocalSpeechAPI()
    private var lastNotice = 0
    private var poll: Timer?
    private var polling = false
    private var needsRefresh = false
    private var lastJob: String?
    private var firstStatusSeen = false
    private var pending: [(String, [String: Any])] = []
    private var posting = false
    private var sessionVersion = 0
    private let launched = Date()

    var hasJobs: Bool { status?.active != nil || !(status?.queued.isEmpty ?? true) }

    var label: String {
        if changingSession != nil { return "Updating voice…" }
        if let notice { return notice }
        if installing != nil { return "Downloading" }
        guard let status else {
            return ServiceHost.shared.startupIssue ?? (connecting ? "Starting…" : "Voice service offline")
        }
        if !enabled { return "Muted" }
        if status.active?.kind == "warm" { return "Warming up" }
        if status.active?.state == "cancelling" { return "Stopping" }
        if status.active?.first_play_ms != nil { return "Speaking" }
        if status.active != nil { return "Preparing" }
        if !status.queued.isEmpty { return "Queued" }
        return "Ready"
    }

    func start() {
        refresh()
        let timer = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in
            self?.refresh(force: false)
        }
        timer.tolerance = 0.15
        poll = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    func shutdown() { poll?.invalidate() }

    func refresh(force: Bool = true) {
        guard changingSession == nil else { return }
        if polling {
            if force { needsRefresh = true }
            return
        }
        polling = true
        let version = sessionVersion
        api.request("/status") { [weak self] result in
            guard let self else { return }
            self.polling = false
            // A poll started before a session switch cannot reopen a muted queue.
            guard version == self.sessionVersion else {
                self.needsRefresh = false
                self.refresh()
                return
            }
            if case let .success(data) = result,
               let s = try? JSONDecoder().decode(VoiceStatus.self, from: data), s.ok,
               s.service == "parashoot", ServiceHost.shared.ready {
                self.connecting = false
                self.status = s
                self.enabled = s.enabled
                if self.firstStatusSeen && s.enabled {
                    let newJobs = s.recent.reversed().prefix { $0.id != self.lastJob }
                    if newJobs.contains(where: { $0.error_code == "hebrew_voice_missing" }) {
                        self.show("Add a Hebrew system voice")
                    } else if newJobs.contains(where: { $0.state == "failed" || $0.state == "timed_out" }) {
                        self.show("Speech failed · See diagnostics")
                    }
                }
                self.firstStatusSeen = true
                self.lastJob = s.recent.last?.id
            } else {
                self.status = nil
                self.enabled = false
                if ServiceHost.shared.startupIssue != nil || Date().timeIntervalSince(self.launched) >= 8 {
                    self.connecting = false
                }
            }
            self.redraw?()
            if self.needsRefresh {
                self.needsRefresh = false
                self.refresh()
            }
        }
    }

    func show(_ text: String, seconds: Double = 4) {
        lastNotice += 1
        let revision = lastNotice
        notice = text
        redraw?()
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [weak self] in
            guard let self, revision == self.lastNotice else { return }
            self.notice = nil
            self.redraw?()
        }
    }

    func changeSession(_ command: VoiceSession) {
        // The newest session replaces unsent work. Never convert a missing
        // model into an install request, a fallback voice or a spoken line.
        sessionVersion += 1
        pending.removeAll()
        enabled = false
        changingSession = command
        pending.append(("/session", command.body))
        postNext()
    }

    private func finishSession(_ command: VoiceSession, result: Result<Data, VoiceAPIError>) {
        changingSession = nil
        enabled = false
        let message: String
        switch result {
        case .success(let data):
            if ServiceHost.shared.ready,
               let reply = try? JSONDecoder().decode(SessionReply.self, from: data),
               reply.confirms(command) {
                enabled = reply.enabled
                message = enabled ? "On · \(command.name)" : "Off · Queue cleared"
                // A previous poll can still show the PID from before a rapid
                // switch. The service checks live state and reuses a warm model.
                if enabled && command != .native && pending.isEmpty {
                    pending.append(("/warm", ["backend": command.rawValue]))
                }
            } else {
                message = "Voice change not confirmed"
            }
        case .failure(.unavailable) where command != .off:
            message = "Off · Set up \(command.name) in menu"
        case .failure(let error):
            message = error.title
        }
        if !enabled { pending.removeAll { $0.0 == "/speak" || $0.0 == "/warm" } }
        show(message, seconds: 6)
    }

    private func send(_ path: String, _ body: [String: Any]) {
        if path == "/speak" || path == "/warm" {
            if changingSession == .off || (changingSession == nil && !enabled) {
                show(status == nil ? VoiceAPIError.offline.title : VoiceAPIError.muted.title)
                return
            }
        }
        // Preserve the user's order through HTTP acceptance, never waiting
        // for audio. Cancel drops unsubmitted speech before clearing the server.
        let priority = path == "/cancel" || body["interrupt"] as? Bool == true
        if priority {
            pending.removeAll { $0.0 == "/speak" || $0.0 == "/warm" || $0.0 == "/cancel" }
            // Even an interrupt cannot pass a pending session switch.
            pending.insert((path, body), at: pending.first?.0 == "/session" ? 1 : 0)
        } else {
            guard pending.count < 12 else { show("Speech queue full"); return }
            pending.append((path, body))
        }
        postNext()
    }

    private func postNext() {
        guard !posting, !pending.isEmpty else { return }
        if !enabled && changingSession == nil {
            pending.removeAll { $0.0 == "/speak" || $0.0 == "/warm" }
            guard !pending.isEmpty else { return }
        }
        posting = true
        let version = sessionVersion
        let (path, body) = pending.removeFirst()
        api.request(path, body: body) { [weak self] result in
            guard let self else { return }
            self.posting = false
            guard self.sessionVersion == version else { self.postNext(); return }
            if path == "/session", let command = self.changingSession {
                self.finishSession(command, result: result)
            } else if case let .failure(error) = result {
                if case .muted = error { self.enabled = false }
                self.show(error.title)
            } else if let selected = body["default_backend"] as? String, selected != "native",
                      self.enabled, self.pending.isEmpty {
                self.pending.append(("/warm", ["backend": selected]))
            }
            self.postNext()
            self.refresh()
        }
    }

    func setEngine(_ engine: String) {
        guard let backend = status?.backends[engine], backend.available else {
            if engine != "native" { onInstall?(engine) }
            else { show("Mac voice unavailable") }
            return
        }
        send("/settings", ["default_backend": engine])
    }

    func setLanguage(_ code: String) { send("/settings", ["language": code]) }
    func setRate(_ rate: Double) { send("/settings", ["rate": rate]) }
    func prepare() {
        if let selected = status?.default_backend { send("/warm", ["backend": selected]) }
    }
    func speak(_ text: String, replacing: Bool = false) {
        send("/speak", ["text": text, "interrupt": replacing])
    }
    func cancel() { send("/cancel", ["all": true]) }
    func test(hebrew: Bool) {
        if hebrew && status?.backends["native"]?.hebrew == false {
            show("Add a Hebrew system voice")
            return
        }
        let sample = hebrew ? "בדיקת קול. אפשר להמשיך לעבוד." : "The voice check is complete. You can keep working."
        send("/speak", ["text": sample, "language": hebrew ? "he" : "en"])
    }
}
