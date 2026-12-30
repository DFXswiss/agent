import XCTest
@testable import MenuBar

private actor RunnerProbe {
    var started: [[String]] = []
    private var pending: [CheckedContinuation<Void, Never>] = []
    private var open = false

    func run(_ arguments: [String]) async -> Data {
        started.append(arguments)
        if !open {
            await withCheckedContinuation { pending.append($0) }
        }
        return Data(#"{"counts":{"total":0},"tasks":[]}"#.utf8)
    }

    func sample() -> Int {
        return pending.count
    }

    func release() {
        open = true
        pending.forEach { $0.resume() }
        pending.removeAll()
    }
}

final class AgentClientTests: XCTestCase {
    func testExecutableOrderAndAbsence() {
        let home = URL(fileURLWithPath: "/sample")
        let local = "/sample/.local/bin/agent-platform"
        let venv = "/sample/.agent-platform-venv/bin/agent-platform"
        XCTAssertEqual(AgentClient.locate(home: home, executable: { _ in true })?.path, local)
        XCTAssertEqual(AgentClient.locate(home: home, executable: { $0 == venv })?.path, venv)
        XCTAssertNil(AgentClient.locate(home: home, executable: { _ in false }))
    }

    func testSearchArgumentsAndLimitAcrossAllEightLists() async throws {
        let runner = RunnerProbe()
        let client = AgentClient(run: { await runner.run($0) })
        let work = TaskListKey.all.map { key in
            Task { try await client.fetchList(scope: key.scope, situation: key.situation, search: "-title with spaces") }
        }
        for _ in 0..<100 {
            if await runner.sample() >= 3 { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        try await Task.sleep(for: .milliseconds(50))
        let blocked = await runner.sample()
        await runner.release()
        for job in work { _ = try await job.value }
        XCTAssertEqual(blocked, 3)
        let calls = await runner.started
        XCTAssertEqual(calls.count, 8)
        for key in TaskListKey.all {
            let prefix = ["task", "overview"] + (key.scope == .mine ? ["--mine"] : [])
            XCTAssertTrue(calls.contains(prefix + ["--overview", key.situation.rawValue, "--limit", "200", "--search=-title with spaces"]))
        }
    }

    func testSecondReadUsesBothWorkgroupsAndScopedCounterWithKnownTitlesInActivityOrder() async throws {
        let first = TaskFixture.Row(1, "First")
        let second = TaskFixture.Row(2, "Second")
        let overview = TaskFixture.overviewCommand(.mine, .person)
        let script = CommandScript()
        let gate = Gate()
        let started = expectation(description: "Both workgroup requests and the counter start before any response")
        started.expectedFulfillmentCount = 3
        let client = AgentClient(run: { arguments in
            if arguments.first == "api" {
                started.fulfill()
                await gate.wait()
            }
            return try await script.run(arguments)
        })
        await script.set([overview: .success(TaskFixture.overview([first, second], workgroups: [1, 2]))])
        _ = try await client.fetchList(scope: .mine, situation: .person)
        let initialCalls = await script.calls
        XCTAssertEqual(initialCalls, [overview])

        let groupOne = TaskFixture.pageCommand(1, .mine, .person)
        let groupTwo = TaskFixture.pageCommand(2, .mine, .person)
        let counter = TaskFixture.countCommand(.mine, .person)
        await script.set([
            groupOne: .success(TaskFixture.page([first])),
            groupTwo: .success(TaskFixture.page([second])),
            counter: .success(TaskFixture.count(2))
        ])
        let job = Task { try await client.fetchList(scope: .mine, situation: .person) }
        await fulfillment(of: [started], timeout: 2)
        await gate.release()
        let list = try await job.value
        XCTAssertEqual(list.rows.compactMap(\.taskId), [second.id, first.id])
        XCTAssertEqual(list.rows.map(\.title), ["Second", "First"])
        XCTAssertEqual(list.total, 2)
        let calls = await script.calls
        XCTAssertEqual(calls.count, 3)
        XCTAssertEqual(Set(calls), Set([groupOne, groupTwo, counter]))
    }

    func testOneNewTaskUsesOneShowAndCachesVerifiedNull() async throws {
        let known = TaskFixture.Row(1, "Known")
        let new = TaskFixture.Row(2, nil, titleEvent: nil)
        let (script, client) = try await warmTitleDirectory(rows: [known])
        let fast = TaskFixture.fast([known, new])
        let show = TaskFixture.showCommand(new.id)
        await script.set(fast.merging([show: .success(TaskFixture.title(nil))]) { _, new in new })

        let first = try await client.fetchList(scope: .all, situation: .person)
        let initialCalls = await script.calls
        XCTAssertEqual(first.rows.map(\.title), [nil, "Known"])
        XCTAssertEqual(initialCalls.filter { $0.first == "task" }, [show])

        await script.set(fast)
        let second = try await client.fetchList(scope: .all, situation: .person)
        let secondCalls = await script.calls
        XCTAssertEqual(second.rows.map(\.title), [nil, "Known"])
        XCTAssertEqual(secondCalls.count, 2)
        XCTAssertEqual(Set(secondCalls), Set(fast.keys))
    }

    func testTenNewTasksUseOneOverviewAndJoinTitlesWithoutReplacingFastRows() async throws {
        let known = TaskFixture.Row(1, "Known")
        let new = (2...11).map { TaskFixture.Row($0, "New \($0)") }
        let (script, client) = try await warmTitleDirectory(rows: [known])
        let fast = TaskFixture.fast([known] + new)
        let overview = TaskFixture.overviewCommand(.all, .person)

        await script.set(fast.merging([overview: .failure(ReadError.timeout)]) { _, new in new })
        do {
            _ = try await client.fetchList(scope: .all, situation: .person)
            XCTFail("Expected the overview error")
        } catch ReadError.timeout {
            let calls = await script.calls
            XCTAssertEqual(calls.filter { $0.first == "task" }, [overview])
        }

        await script.set(fast.merging([overview: .success(TaskFixture.overview(new))]) { _, new in new })

        let first = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(calls.filter { $0.first == "task" }, [overview])
        XCTAssertEqual(first.total, 11)
        XCTAssertEqual(first.rows.map(\.title), (new.reversed().map(\.title) + [known.title]))

        await script.set(fast)
        let second = try await client.fetchList(scope: .all, situation: .person)
        let secondCalls = await script.calls
        XCTAssertEqual(second.rows.map(\.title), first.rows.map(\.title))
        XCTAssertEqual(secondCalls.count, 2)
        XCTAssertEqual(Set(secondCalls), Set(fast.keys))
    }

    func testNineNewTitlesStillUseIndividualShowCommands() async throws {
        let known = TaskFixture.Row(1, "Known")
        let new = (2...10).map { TaskFixture.Row($0, "New \($0)") }
        let (script, client) = try await warmTitleDirectory(rows: [known])
        var replies = TaskFixture.fast([known] + new)
        for row in new { replies[TaskFixture.showCommand(row.id)] = .success(TaskFixture.title(row.title)) }
        await script.set(replies)

        let list = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(calls.count, 11)
        XCTAssertEqual(Set(calls), Set(replies.keys))
        XCTAssertEqual(list.rows.map(\.title), new.reversed().map(\.title) + [known.title])
    }

    func testSearchTeachesWorkgroupsAndCandidateTitlesToTheFirstPlainList() async throws {
        let row = TaskFixture.Row(1, "Search result")
        let script = CommandScript()
        let client = AgentClient(run: { try await script.run($0) })
        let search = TaskFixture.overviewCommand(.all, .person) + ["--search", "Search term"]
        await script.set([search: .success(TaskFixture.overview([row]))])
        let result = try await client.fetchList(scope: .all, situation: .person, search: "Search term")
        let searchCalls = await script.calls
        XCTAssertEqual(searchCalls, [search])
        XCTAssertEqual(result.rows.map(\.title), ["Search result"])

        let fast = TaskFixture.fast([row])
        await script.set(fast)
        let plain = try await client.fetchList(scope: .all, situation: .person)
        let plainCalls = await script.calls
        XCTAssertEqual(plain.rows.map(\.title), ["Search result"])
        XCTAssertEqual(plainCalls.count, 2)
        XCTAssertEqual(Set(plainCalls), Set(fast.keys))
    }

    func testChangedTitleOrNameEventReadsAndReplacesVerifiedTitle() async throws {
        let old = TaskFixture.Row(1, "Original")
        let renamed = TaskFixture.Row(1, "Renamed", titleEvent: "title-2")
        let named = TaskFixture.Row(1, "New name", titleEvent: "title-2", nameEvent: "name-2")
        let (script, client) = try await warmTitleDirectory(rows: [old])
        await script.set(TaskFixture.fast([old]))
        _ = try await client.fetchList(scope: .all, situation: .person)

        let search = TaskFixture.overviewCommand(.all, .person) + ["--search", "Original"]
        let searchRow = TaskFixture.Row(1, "Unversioned search result")
        await script.set([search: .success(TaskFixture.overview([searchRow]))])
        _ = try await client.fetchList(scope: .all, situation: .person, search: "Original")
        await script.set(TaskFixture.fast([old]))
        let verified = try await client.fetchList(scope: .all, situation: .person)
        XCTAssertEqual(verified.rows.first?.title, old.title)

        let show = TaskFixture.showCommand(old.id)
        for row in [renamed, named] {
            let fast = TaskFixture.fast([row])
            await script.set(fast.merging([show: .success(TaskFixture.title(row.title))]) { _, new in new })
            let updated = try await client.fetchList(scope: .all, situation: .person)
            let calls = await script.calls
            XCTAssertEqual(updated.rows.first?.title, row.title)
            XCTAssertEqual(calls.filter { $0.first == "task" }, [show])

            await script.set(fast)
            let cached = try await client.fetchList(scope: .all, situation: .person)
            let cachedCalls = await script.calls
            XCTAssertEqual(cached.rows.first?.title, row.title)
            XCTAssertEqual(Set(cachedCalls), Set(fast.keys))
        }
    }

    func testCounterMismatchFallsBackOnceAndLearnsReplacementWorkgroup() async throws {
        let known = TaskFixture.Row(1, "Known")
        let moved = TaskFixture.Row(2, "Moved")
        let (script, client) = try await warmTitleDirectory(rows: [known])
        let overview = TaskFixture.overviewCommand(.all, .person)
        await script.set(TaskFixture.fast([known], total: 2).merging([
            overview: .success(TaskFixture.overview([moved], workgroups: [2]))
        ]) { _, new in new })
        let list = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(list.rows.map(\.title), ["Moved"])
        XCTAssertEqual(calls.count, 3)
        XCTAssertEqual(calls.filter { $0.first == "task" }, [overview])

        let newPage = TaskFixture.pageCommand(2, .all, .person)
        let counter = TaskFixture.countCommand(.all, .person)
        await script.set([newPage: .success(TaskFixture.page([moved])), counter: .success(TaskFixture.count(1))])
        let next = try await client.fetchList(scope: .all, situation: .person)
        let nextCalls = await script.calls
        XCTAssertEqual(next.rows.map(\.title), ["Moved"])
        XCTAssertEqual(Set(nextCalls), Set([newPage, counter]))
    }

    func testPaginatedPagesUseCounterAndReturnNewestTwoHundredMergedRowsWithoutOverview() async throws {
        let rows = (1...201).map { TaskFixture.Row($0, "Title \($0)") }
        let (script, client) = try await warmTitleDirectory(rows: Array(rows.dropFirst()), workgroups: [1, 2])
        let groupOne = TaskFixture.pageCommand(1, .all, .person)
        let groupTwo = TaskFixture.pageCommand(2, .all, .person)
        let counter = TaskFixture.countCommand(.all, .person)
        await script.set([
            groupOne: .success(TaskFixture.page(Array(rows.dropLast()), next: "next")),
            groupTwo: .success(TaskFixture.page(Array(rows.suffix(1)))),
            counter: .success(TaskFixture.count(225))
        ])
        let result = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(result.total, 225)
        XCTAssertEqual(result.rows.count, 200)
        XCTAssertEqual(result.rows.compactMap(\.taskId), rows.dropFirst().reversed().map(\.id))
        XCTAssertEqual(result.rows.map(\.title), rows.dropFirst().reversed().map(\.title))
        XCTAssertEqual(calls.count, 3)
        XCTAssertEqual(Set(calls), Set([groupOne, groupTwo, counter]))
    }

    func testFailedFastRequestFallsBackAndPropagatesFailureOfThatOverview() async throws {
        let old = TaskFixture.Row(1, "Old")
        let fallback = TaskFixture.Row(2, "Fallback")
        let (script, client) = try await warmTitleDirectory(rows: [old])
        let counter = TaskFixture.countCommand(.all, .person)
        let page = TaskFixture.pageCommand(1, .all, .person)
        let overview = TaskFixture.overviewCommand(.all, .person)
        let failedFast: CommandScript.Replies = [counter: .success(TaskFixture.count(1)), page: .failure(ReadError.processFailed)]
        await script.set(failedFast.merging([overview: .success(TaskFixture.overview([fallback]))]) { _, new in new })
        let result = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(result.rows.map(\.title), ["Fallback"])
        XCTAssertEqual(calls.filter { $0.first == "task" }, [overview])

        await script.set(failedFast.merging([overview: .failure(ReadError.timeout)]) { _, new in new })
        do {
            _ = try await client.fetchList(scope: .all, situation: .person)
            XCTFail("Expected the overview error")
        } catch ReadError.timeout {
            let failedCalls = await script.calls
            XCTAssertEqual(failedCalls.filter { $0.first == "task" }, [overview])
        }
    }

    func testCancelledFastReadDoesNotStartOverview() async throws {
        let row = TaskFixture.Row(1, "Known")
        let script = CommandScript()
        let gate = Gate()
        let overview = TaskFixture.overviewCommand(.all, .person)
        let page = TaskFixture.pageCommand(1, .all, .person)
        let entered = expectation(description: "Fast page started")
        let client = AgentClient(run: { arguments in
            if arguments == page {
                entered.fulfill()
                await gate.wait()
            }
            return try await script.run(arguments)
        })
        await script.set([overview: .success(TaskFixture.overview([row]))])
        _ = try await client.fetchList(scope: .all, situation: .person)
        await script.set([
            overview: .success(TaskFixture.overview([row])),
            page: .failure(ReadError.processFailed),
            TaskFixture.countCommand(.all, .person): .success(TaskFixture.count(1))
        ])
        let job = Task { try await client.fetchList(scope: .all, situation: .person) }
        await fulfillment(of: [entered], timeout: 2)
        job.cancel()
        await gate.release()
        do {
            _ = try await job.value
            XCTFail("Expected cancellation")
        } catch is CancellationError {
            let calls = await script.calls
            XCTAssertTrue(calls.contains(page))
            XCTAssertFalse(calls.contains(overview))
        }
    }

    func testFailedShowKeepsOldTitleAndRetriesWithoutDiscardingOtherRows() async throws {
        let old = TaskFixture.Row(1, "Old")
        let other = TaskFixture.Row(2, "Other")
        let renamed = TaskFixture.Row(1, "Renamed", titleEvent: "title-2")
        let (script, client) = try await warmTitleDirectory(rows: [old, other])
        await script.set(TaskFixture.fast([old, other]))
        _ = try await client.fetchList(scope: .all, situation: .person)

        let fast = TaskFixture.fast([renamed, other])
        let show = TaskFixture.showCommand(old.id)
        await script.set(fast.merging([show: .failure(ReadError.processFailed)]) { _, new in new })
        let first = try await client.fetchList(scope: .all, situation: .person)
        let firstCalls = await script.calls
        XCTAssertEqual(first.rows.map(\.title), ["Other", "Old"])
        XCTAssertEqual(firstCalls.filter { $0.first == "task" }, [show])

        await script.set(fast.merging([show: .success(TaskFixture.title(renamed.title))]) { _, new in new })
        let second = try await client.fetchList(scope: .all, situation: .person)
        let secondCalls = await script.calls
        XCTAssertEqual(second.rows.map(\.title), ["Other", "Renamed"])
        XCTAssertEqual(secondCalls.filter { $0.first == "task" }, [show])
    }

    func testInvalidWorkgroupAndTaskIDsNeverBecomeCommandArguments() async throws {
        let known = TaskFixture.Row(1, "Known")
        let overview = TaskFixture.overviewCommand(.all, .person)
        let script = CommandScript()
        let client = AgentClient(run: { try await script.run($0) })
        await script.set([overview: .success(TaskFixture.json([
            "counts": ["total": 1], "tasks": [known.wire(overview: true)],
            "workgroups": [TaskFixture.groupID(1), "../other"], "complete": true
        ]))])
        _ = try await client.fetchList(scope: .all, situation: .person)
        await script.set([overview: .success(TaskFixture.overview([known]))])
        _ = try await client.fetchList(scope: .all, situation: .person)
        let invalidGroupCalls = await script.calls
        XCTAssertEqual(invalidGroupCalls, [overview])

        let invalid = TaskFixture.Row(2, nil, id: "--unsafe")
        await script.set(TaskFixture.fast([known, invalid], total: 1))
        let result = try await client.fetchList(scope: .all, situation: .person)
        let invalidTaskCalls = await script.calls
        XCTAssertEqual(result.rows.compactMap(\.taskId), [known.id])
        XCTAssertEqual(invalidTaskCalls.count, 2)
        XCTAssertTrue(invalidTaskCalls.allSatisfy { $0.first == "api" })
    }

    func testOverviewHasLongerTimeoutThanOtherCommands() {
        XCTAssertEqual(AgentCommand.timeout(for: TaskFixture.overviewCommand(.all, .person)), 90)
        XCTAssertEqual(AgentCommand.timeout(for: TaskFixture.showCommand(TaskFixture.taskID(1))), 45)
        XCTAssertEqual(AgentCommand.timeout(for: TaskFixture.pageCommand(1, .all, .person)), 45)
        XCTAssertEqual(AgentCommand.timeout(for: []), 45)
    }

}
