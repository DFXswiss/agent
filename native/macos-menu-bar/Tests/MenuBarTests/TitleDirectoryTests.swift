import XCTest
@testable import MenuBar

final class TitleDirectoryTests: XCTestCase {

    func testAnotherAgentStartsWithoutTheWorkgroupsAndTitlesOfTheOneBefore() async throws {
        let row = TaskFixture.Row(1, "Known")
        let (script, client) = try await warmTitleDirectory(rows: [row])
        let command = ["api", "GET", "/v1/agent/me"]
        func pair(_ agent: String) async throws -> String {
            await script.set([command: .success(TaskFixture.json(["ok": true, "answer": ["agent_id": agent]]))])
            return try await client.fetchPairing()
        }
        for _ in 0..<2 {
            let agent = try await pair("first")
            XCTAssertEqual(agent, "first")
            let fast = TaskFixture.fast([row])
            await script.set(fast)
            _ = try await client.fetchList(scope: .all, situation: .person)
            let calls = await script.calls
            XCTAssertEqual(Set(calls), Set(fast.keys), "the same agent keeps them")
        }
        _ = try await pair("second")
        let overview = TaskFixture.overviewCommand(.all, .person)
        await script.set([overview: .success(TaskFixture.overview([row]))])
        _ = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(calls, [overview])
    }

    func testUnpairedFastReadClearsTheTitlesWithoutFallback() async throws {
        let old = TaskFixture.Row(1, "Previous account")
        let (script, client) = try await warmTitleDirectory(rows: [old])

        let overview = TaskFixture.overviewCommand(.all, .person)
        let page = TaskFixture.pageCommand(1, .all, .person)
        await script.set([
            overview: .success(TaskFixture.overview([old])),
            page: .failure(ReadError.unpaired),
            TaskFixture.countCommand(.all, .person): .success(TaskFixture.count(1))
        ])
        do {
            _ = try await client.fetchList(scope: .all, situation: .person)
            XCTFail("Expected the pairing error")
        } catch ReadError.unpaired {
            let calls = await script.calls
            XCTAssertTrue(calls.contains(page))
            XCTAssertFalse(calls.contains(overview))
        }

        let current = TaskFixture.Row(1, "Current account")
        await script.set([overview: .success(TaskFixture.overview([current]))])
        let cold = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(calls, [overview])
        XCTAssertEqual(cold.rows.map(\.title), ["Current account"])
    }

    func testDirectoryRetainsAtMostThreeThousandMostRecentlySeenTitles() async throws {
        let directory = TitleDirectory()
        let recent = storedRow(3001)
        let first = await directory.beginRead()
        try await directory.record(first, overview: storedOverview([recent]))
        let second = await directory.beginRead()
        try await directory.record(second, overview: storedOverview((1...2999).map(storedRow)))
        let touch = await directory.beginRead()
        try await directory.record(touch, rows: [recent])
        let last = await directory.beginRead()
        try await directory.record(last, overview: storedOverview([storedRow(3000)]))

        let read = await directory.beginRead()
        let titles = try await directory.titles(for: (1...3001).map(TaskFixture.taskID), read: read)
        XCTAssertEqual(titles.count, 3000)
        XCTAssertNil(titles[TaskFixture.taskID(1)])
        XCTAssertEqual(titles[TaskFixture.taskID(3001)]?.title.value, "Title 3001")
        XCTAssertEqual(titles[TaskFixture.taskID(3000)]?.title.value, "Title 3000")
    }

    func testReadStartedBeforeClearCannotRestoreOldAccountTitles() async throws {
        let directory = TitleDirectory()
        let row = storedRow(1)
        let first = await directory.beginRead()
        try await directory.record(first, overview: storedOverview([row]))
        let inFlight = await directory.beginRead()

        await directory.clear()
        do {
            try await directory.record(inFlight, overview: storedOverview([row]))
            XCTFail("Expected the old read to be rejected")
        } catch ReadError.unpaired {
            let next = await directory.beginRead()
            let titles = try await directory.titles(for: [TaskFixture.taskID(1)], read: next)
            XCTAssertTrue(titles.isEmpty)
        }
    }

    func testConcurrentOverviewCandidateDoesNotDisplaceEventBearingTitle() async throws {
        let directory = TitleDirectory()
        let row = storedRow(1)
        let id = try XCTUnwrap(row.taskId)
        let fast = await directory.beginRead()
        let search = await directory.beginRead()
        try await directory.record(search, overview: storedOverview([row]))
        try await directory.record(fast, rows: [row], resolved: [id: .init(value: "Verified title")])

        let later = await directory.beginRead()
        try await directory.record(later, rows: [row], resolved: [id: .init(value: row.title)])
        let entries = try await directory.titles(for: [id], read: later)
        XCTAssertEqual(entries[id]?.title.value, "Verified title")
        XCTAssertEqual(entries[id]?.events, TitleDirectory.Events(row))
    }

    func testConcurrentListsBothKeepTheTitlesTheyLearned() async throws {
        let script = CommandScript()
        let gate = Gate()
        let entered = expectation(description: "Both lists request a previously unknown title")
        entered.expectedFulfillmentCount = 2
        let client = AgentClient(run: { arguments in
            if arguments.starts(with: ["task", "show"]) {
                entered.fulfill()
                await gate.wait()
            }
            return try await script.run(arguments)
        })
        let seed = TaskFixture.Row(1, "Seed")
        let startingOverview = TaskFixture.overviewCommand(.all, .person)
        await script.set([startingOverview: .success(TaskFixture.overview([seed]))])
        _ = try await client.fetchList(scope: .all, situation: .person)

        let person = TaskFixture.Row(2, "Person")
        let answer = TaskFixture.Row(3, "Answer")
        await script.set([
            TaskFixture.pageCommand(1, .all, .person): .success(TaskFixture.page([person])),
            TaskFixture.countCommand(.all, .person): .success(TaskFixture.count(1)),
            TaskFixture.pageCommand(1, .mine, .answer): .success(TaskFixture.page([answer])),
            TaskFixture.countCommand(.mine, .answer): .success(TaskFixture.count(1)),
            TaskFixture.showCommand(person.id): .success(TaskFixture.title(person.title)),
            TaskFixture.showCommand(answer.id): .success(TaskFixture.title(answer.title))
        ])
        async let people = client.fetchList(scope: .all, situation: .person)
        async let answers = client.fetchList(scope: .mine, situation: .answer)
        await fulfillment(of: [entered], timeout: 2)
        await gate.release()
        let (peopleList, answerList) = try await (people, answers)
        XCTAssertEqual(peopleList.rows.map(\.title), ["Person"])
        XCTAssertEqual(answerList.rows.map(\.title), ["Answer"])

        let fast = TaskFixture.fast([person, answer])
        await script.set(fast)
        let combined = try await client.fetchList(scope: .all, situation: .person)
        let calls = await script.calls
        XCTAssertEqual(combined.rows.map(\.title), ["Answer", "Person"])
        XCTAssertEqual(calls.count, 2)
        XCTAssertEqual(Set(calls), Set(fast.keys))
    }

    private func storedRow(_ number: Int) -> TaskRow {
        TaskRow(taskId: TaskFixture.taskID(number), orgId: nil, title: "Title \(number)")
    }

    private func storedOverview(_ rows: [TaskRow]) -> TaskOverview {
        TaskOverview(list: TaskList(rows: rows, total: rows.count), workgroups: [], complete: true)
    }
}
