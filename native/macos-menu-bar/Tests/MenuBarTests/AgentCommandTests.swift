import Foundation
import XCTest
@testable import MenuBar

/// Runs small shell scripts in the place of `agent-platform`.
final class AgentCommandTests: XCTestCase {
    private let shell = URL(fileURLWithPath: "/bin/sh")

    private func run(_ script: String, limit: TimeInterval? = nil) async throws -> String {
        let data = try await AgentCommand(executable: shell, limit: limit).run(["-c", script])
        return String(decoding: data, as: UTF8.self)
    }

    private func failure(_ work: () async throws -> Void) async -> ReadError? {
        do { try await work() } catch { return error as? ReadError }
        return nil
    }

    func testAnswerIsTheOutputAlone() async throws {
        let answer = try await run("echo answer; echo secret >&2")
        XCTAssertEqual(answer, "answer\n")
    }

    func testOnlyHomeAndPathReachTheCommand() async throws {
        let names = try await run("env").split(separator: "\n").compactMap { $0.split(separator: "=").first }
        XCTAssertTrue(Set(names).isSubset(of: ["HOME", "PATH", "PWD", "SHLVL", "_"]), "\(names)")
    }

    func testAFailedCommandAndAMissingPairingDiffer() async {
        let failed = await failure { _ = try await self.run("exit 3") }
        XCTAssertEqual(failed, .processFailed)
        let codes: [(String, ReadError)] = [("not_paired", .unpaired), ("agent_revoked", .unpaired),
                                            ("credentials_blocked", .processFailed), ("unpaired_device", .processFailed)]
        for (code, expected) in codes {
            let error = await failure { _ = try await self.run("echo '{\"ok\":false,\"error\":\"\(code)\"}'; exit 1") }
            XCTAssertEqual(error, expected, code)
        }
        let missing = await failure { _ = try await AgentCommand(executable: nil).run([]) }
        XCTAssertEqual(missing, .unpaired)
    }

    func testATimeoutEndsTheProcess() async {
        let start = Date()
        let failed = await failure { _ = try await self.run("exec sleep 30", limit: 0.2) }
        XCTAssertEqual(failed, .processFailed)
        XCTAssertLessThan(Date().timeIntervalSince(start), 10)
        XCTAssertEqual(AgentCommand.timeout(for: ["task", "overview", "--mine"]), 90)
        XCTAssertEqual(AgentCommand.timeout(for: ["task", "list"]), 45)
    }

    func testACancelledTaskEndsTheProcess() async {
        let start = Date()
        let task = Task { try await self.run("exec sleep 30") }
        try? await Task.sleep(nanoseconds: 200_000_000)
        task.cancel()
        let result = await task.result
        XCTAssertThrowsError(try result.get())
        XCTAssertLessThan(Date().timeIntervalSince(start), 10)
    }

    func testAFourthCommandWaitsForAFreeSlot() async {
        let slots = CommandSlots()
        for _ in 0..<3 { await slots.enter() }
        let entered = expectation(description: "the fourth command")
        let waiting = Task {
            await slots.enter()
            entered.fulfill()
        }
        await slots.leave()
        await fulfillment(of: [entered], timeout: 5)
        await waiting.value
    }
}
