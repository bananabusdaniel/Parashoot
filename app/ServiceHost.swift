import AppKit
import Foundation

// Only run executables bundled as signed helpers. Never run a shell or use
// credentials from the clipboard. Lifecycle state is confined to the main queue.
final class ServiceHost {
    static let shared = ServiceHost()
    private var daemon: Process?
    private var launchID = UUID()
    private var boundPort = false
    private(set) var startupIssue: String?
    var ready: Bool { !stopping && boundPort && daemon?.isRunning == true }
    private var stopping = false
    private var restarts = 0
    private var tasks = [UUID: Process]()
    private var installing = false
    private let fileManager = FileManager.default
    private var dataRoot: URL {
        fileManager.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/ParaShoot")
    }
    private func helper(_ name: String) -> URL {
        Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/\(name).app/Contents/MacOS/\(name)")
    }
    func supportsModel(_ engine: String) -> Bool {
        guard ["kokoro", "qwen"].contains(engine) else { return false }
        let name = engine == "kokoro" ? "ParaShootKokoro" : "ParaShootQwen"
        return fileManager.isExecutableFile(atPath: helper(name).path)
    }

    private func process(_ arguments: [String]) -> Process {
        let p = Process()
        p.executableURL = helper("ParaShootService")
        p.arguments = arguments
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        // Do not inherit shell dependency overrides or proxy settings.
        p.environment = [
            "HOME": fileManager.homeDirectoryForCurrentUser.path,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "TMPDIR": NSTemporaryDirectory(), "LANG": "en_US.UTF-8",
            "PYTHONNOUSERSITE": "1", "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"
        ]
        return p
    }

    // A token can outlive its daemon. Wait for confirmation from our own child
    // before sending a credential or a phrase to the loopback port. Drain both
    // streams without saving or forwarding arbitrary helper output.
    private func monitorStartup(_ reader: FileHandle, launch: UUID) {
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var buffer = Data()
            while true {
                let chunk = reader.availableData
                if chunk.isEmpty { break }
                buffer.append(chunk)
                while let index = buffer.firstIndex(of: 10) {
                    let line = String(decoding: buffer[..<index], as: UTF8.self)
                    buffer.removeSubrange(...index)
                    let issue: String?
                    if line == "ParaShoot ready at http://127.0.0.1:8766 (authentication required)" {
                        issue = nil
                    } else if line.hasPrefix("Cannot bind the local speech port.") {
                        issue = "Port 8766 unavailable · Close the other listener and retry"
                    } else if line.hasPrefix("A local service is already using this data directory.") {
                        issue = "Stop the other ParaShoot service and retry"
                    } else if line.hasPrefix("Cannot initialize the private ParaShoot data directory.") ||
                                line.hasPrefix("Cannot start ParaShoot. Check settings.json") {
                        issue = "Check ParaShoot settings and folder permissions"
                    } else { continue }
                    DispatchQueue.main.async { [weak self] in
                        guard let self, self.launchID == launch, !self.stopping else { return }
                        if let issue {
                            self.startupIssue = issue
                            NSLog("ParaShoot service · %@", issue)
                        } else if self.daemon?.isRunning == true {
                            self.boundPort = true
                            self.startupIssue = nil
                        }
                    }
                }
                if buffer.count > 4096 { buffer.removeAll() }
            }
        }
    }

    func retry() {
        guard daemon == nil else { return }
        restarts = 0
        startupIssue = nil
        start()
    }

    func start() {
        guard !stopping, daemon == nil else { return }
        let p = process(["--warm"])
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        let launch = UUID()
        launchID = launch
        boundPort = false
        let started = Date()
        p.terminationHandler = { [weak self] done in
            DispatchQueue.main.async {
                guard let self = self, self.daemon === done else { return }
                if self.boundPort && Date().timeIntervalSince(started) > 30 { self.restarts = 0 }
                self.daemon = nil
                self.boundPort = false
                guard !self.stopping else { return }
                NSLog("ParaShoot service exited with status %d", done.terminationStatus)
                guard self.restarts < 3 else { return }
                self.restarts += 1
                DispatchQueue.main.asyncAfter(deadline: .now() + Double(self.restarts)) {
                    if self.launchID == launch { self.start() }
                }
            }
        }
        daemon = p
        do {
            try p.run()
            monitorStartup(pipe.fileHandleForReading, launch: launch)
            DispatchQueue.main.asyncAfter(deadline: .now() + 45) { [weak self] in
                guard let self, self.launchID == launch, !self.stopping, !self.boundPort,
                      let daemon = self.daemon, daemon.isRunning else { return }
                self.startupIssue = "Service startup timed out"
                NSLog("ParaShoot service startup timed out")
                daemon.terminate()
            }
        }
        catch {
            daemon = nil
            startupIssue = "Couldn’t launch service · Check the app installation"
            NSLog("ParaShoot could not launch the bundled service")
        }
    }

    func stop() {
        stopping = true
        for process in tasks.values where process.isRunning { process.terminate() }
        if let p = daemon, p.isRunning { p.terminate() }
    }

    private func execute(_ arguments: [String], finished: @escaping (Bool) -> Void) {
        let task = process(arguments)
        let id = UUID()
        tasks[id] = task
        task.terminationHandler = { [weak self] done in
            DispatchQueue.main.async {
                self?.tasks[id] = nil
                if self?.stopping == false { finished(done.terminationStatus == 0) }
            }
        }
        do { try task.run() }
        catch { tasks[id] = nil; finished(false) }
    }

    func installModel(_ engine: String, completion: @escaping (Bool, String) -> Void) {
        guard supportsModel(engine), !installing else {
            completion(false, "Check that this build includes the engine and no download is already running.")
            return
        }
        installing = true
        execute(["install-model", engine]) { [weak self] ok in
            self?.installing = false
            completion(ok, ok ? "Voice files installed. Choose this engine from the menu."
                              : "Could not install voice files. Check free disk space and internet access, then retry.")
        }
    }

    func exportReport(completion: @escaping (Bool, String) -> Void) {
        let directory = dataRoot.appendingPathComponent("reports")
        do {
            try fileManager.createDirectory(at: directory, withIntermediateDirectories: true,
                                            attributes: [.posixPermissions: 0o700])
        } catch { completion(false, "Could not create a local reports folder."); return }
        let url = directory.appendingPathComponent("ParaShoot-\(UUID().uuidString).json")
        execute(["diagnostics", "export", "--limit", "50", "--out", url.path]) { ok in
            if ok && FileManager.default.fileExists(atPath: url.path) {
                NSWorkspace.shared.activateFileViewerSelecting([url])
                completion(true, "Report saved locally.")
            } else { completion(false, "Send a test phrase and try exporting again.") }
        }
    }
}
