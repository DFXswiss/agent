import Foundation

/// Three commands at a time.
actor CommandSlots {
    private var free = 3
    private var queue: [(id: UUID, turn: CheckedContinuation<Void, Error>)] = []

    /// Takes a slot, or waits for one. A cancelled task ends its wait at once and takes none.
    func enter() async throws {
        try Task.checkCancellation()
        guard free == 0 else {
            free -= 1
            return
        }
        let id = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (turn: CheckedContinuation<Void, Error>) in
                // Cancelled before it queued: the handler below may have looked for it already.
                if Task.isCancelled { turn.resume(throwing: CancellationError()) } else { queue.append((id, turn)) }
            }
        } onCancel: {
            Task { await self.give(up: id) }
        }
    }

    func leave() {
        if queue.isEmpty { free += 1 } else { queue.removeFirst().turn.resume() }
    }

    private func give(up id: UUID) {
        guard let place = queue.firstIndex(where: { $0.id == id }) else { return }
        queue.remove(at: place).turn.resume(throwing: CancellationError())
    }
}

/// One run of `agent-platform`. A timeout or a cancelled task ends the process.
final class AgentCommand: @unchecked Sendable {
    private let process = Process()
    private let lock = NSLock()
    private var stopped = false
    private let executable: URL?
    private let limit: TimeInterval?

    init(executable: URL? = AgentClient.locate(), limit: TimeInterval? = nil) {
        self.executable = executable
        self.limit = limit
    }

    static func timeout(for arguments: [String]) -> TimeInterval {
        arguments.starts(with: ["task", "overview"]) ? 90 : 45
    }

    func run(_ arguments: [String]) async throws -> Data {
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                DispatchQueue.global(qos: .utility).async { [self] in
                    do { continuation.resume(returning: try execute(arguments)) }
                    catch { continuation.resume(throwing: error) }
                }
            }
        } onCancel: { self.stop() }
    }

    private func stop() {
        lock.lock()
        defer { lock.unlock() }
        stopped = true
        if process.isRunning { kill(process.processIdentifier, SIGKILL) }
    }

    private func execute(_ arguments: [String]) throws -> Data {
        let pipe = Pipe()
        guard let executable else { throw ReadError.unpaired }
        process.executableURL = executable
        process.arguments = arguments
        process.environment = ["HOME": FileManager.default.homeDirectoryForCurrentUser.path,
                               "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"]
        process.standardInput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.standardOutput = pipe
        try lock.withLock {
            guard !stopped else { throw CancellationError() }
            try process.run()
        }
        let timeout = DispatchWorkItem { [weak self] in self?.stop() }
        DispatchQueue.global(qos: .utility)
            .asyncAfter(deadline: .now() + (limit ?? Self.timeout(for: arguments)), execute: timeout)
        defer { timeout.cancel() }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard !lock.withLock({ stopped }), process.terminationReason == .exit
        else { throw ReadError.processFailed }
        if process.terminationStatus != 0 {
            throw AgentClient.pairingError(data) ? ReadError.unpaired : ReadError.processFailed
        }
        return data
    }
}
