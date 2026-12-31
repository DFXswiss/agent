import XCTest
@testable import MenuBar

private typealias Fixture = TaskFixture

final class AgentClientTests: XCTestCase {
    private func client(_ replies: CommandScript.Replies) async -> (CommandScript, AgentClient) {
        let script = CommandScript()
        await script.set(replies)
        return (script, AgentClient(run: { try await script.run($0) }))
    }

    private let overview = ["task", "overview", "--org", Fixture.groupID(1), "--overview", "person", "--limit", "200"]
    private let everybody = TaskQuery(scope: .all, situation: .person)

    func testExecutableOrderAndAbsence() {
        let home = URL(fileURLWithPath: "/sample")
        let local = "/sample/.local/bin/agent-platform"
        let venv = "/sample/.agent-platform-venv/bin/agent-platform"
        XCTAssertEqual(AgentClient.locate(home: home, executable: { _ in true })?.path, local)
        XCTAssertEqual(AgentClient.locate(home: home, executable: { $0 == venv })?.path, venv)
        XCTAssertNil(AgentClient.locate(home: home, executable: { _ in false }))
    }

    func testThreeCommandsRunAtATimeBesideTheCheckOfThePairing() async throws {
        let gate = Gate()
        let started = expectation(description: "Three commands started")
        started.expectedFulfillmentCount = 3
        started.assertForOverFulfill = true
        let running = Counter()
        let client = AgentClient(run: { arguments in
            if arguments.last == "/v1/agent/me" { return Fixture.json(["ok": true, "answer": ["agent_id": "agent"]]) }
            if await running.enter() { started.fulfill() }
            await gate.wait()
            await running.leave()
            return TaskFixture.json(["title": "Title"])
        })
        let job = Task { try await client.fetchTasks(TaskQuery(), limit: 20) }
        job.cancel()
        let more = (0..<8).map { _ in Task { try? await client.fetchSummary() } }
        await fulfillment(of: [started], timeout: 5)
        let checked = expectation(description: "The pairing was checked while every slot was taken")
        Task { if try await client.fetchPairing() == "agent" { checked.fulfill() } }
        await fulfillment(of: [checked], timeout: 5)
        await gate.release()
        for task in more { _ = await task.value }
        let most = await running.most
        XCTAssertEqual(most, 3)
    }

    // MARK: The lists of the organizations

    /// Two organizations stay two lists. The order, the total and the next page are those of the hub, whatever the rows
    /// say; the app merges, sorts and counts nothing.
    func testEveryOrganizationHasItsListAsTheHubFilteredOrderedAndCountedIt() async throws {
        let filter = "situation=stuck&mine=1&urgency=high&limit=20"
        let (script, client) = await client([
            Fixture.organizations: .success(Fixture.orgs([2, 1])),
            Fixture.pageCommand(1, filter): .success(Fixture.page([3, 1, 2], total: 77, next: "a-b")),
            Fixture.pageCommand(2, filter): .success(Fixture.page([4], total: 1001))
        ].merging(Fixture.shown([1, 2, 3, 4])) { $1 })
        let query = TaskQuery(scope: .mine, situation: .stuck, urgency: "high")
        let sections = try await client.fetchTasks(query, limit: 20)
        XCTAssertEqual(sections.map(\.organization), [Fixture.groupID(2), Fixture.groupID(1)])
        XCTAssertEqual(sections.map(\.name), ["Example 2", "Example 1"])
        XCTAssertEqual(sections.map(\.total), [1001, 77])
        XCTAssertEqual(sections.map(\.next), [nil, "a-b"])
        XCTAssertEqual(sections[1].rows.compactMap(\.taskId), [3, 1, 2].map(Fixture.taskID))
        XCTAssertEqual(sections[1].rows.map(\.title), ["Title 3", "Title 1", "Title 2"])

        let next = "situation=stuck&mine=1&urgency=high&limit=20&before=a%2Db"
        await script.set([Fixture.pageCommand(1, next): .success(Fixture.page([9], total: 78))]
            .merging(Fixture.shown([9])) { $1 })
        let longer = try await client.fetchMore(query, of: sections[1])
        XCTAssertEqual(longer.rows.map(\.title), ["Title 3", "Title 1", "Title 2", "Title 9"])
        XCTAssertEqual(longer.total, 78)
        XCTAssertNil(longer.next)
    }

    func testOneOrganizationThatCannotBeReadFailsTheList() async throws {
        let filter = "situation=person&limit=20"
        let (_, client) = await client([
            Fixture.organizations: .success(Fixture.orgs([1, 2])),
            Fixture.pageCommand(1, filter): .success(Fixture.page([], total: 0)),
            Fixture.pageCommand(2, filter): .failure(ReadError.timeout)
        ])
        do {
            _ = try await client.fetchTasks(everybody, limit: 20)
            XCTFail("Expected the error of the second list")
        } catch { XCTAssertEqual(error as? ReadError, .timeout) }
    }

    /// The rows are the hub's; the tool's list only lends its titles, whatever else it holds.
    func testForMoreThanNineRowsOneCommandOpensTheTitles() async throws {
        let filter = "situation=person&limit=20"
        let page = Fixture.pageCommand(1, filter)
        for count in [9, 10] {
            let numbers = Array(1...count)
            let titles: [Int: String?] = [1: "One", 2: nil, 99: "Of another task"]
            let (script, client) = await client([
                Fixture.organizations: .success(Fixture.orgs([1])), page: .success(Fixture.page(numbers, total: 50)),
                overview: .success(Fixture.titles(titles))
            ].merging(Fixture.shown(Array(3...count))) { $1 }.merging(count == 9 ? Fixture.shown([1, 2]) : [:]) { $1 })
            let list = try await client.fetchTasks(everybody, limit: 20)
            XCTAssertEqual(list[0].rows.compactMap(\.taskId), numbers.map(Fixture.taskID))
            XCTAssertEqual(list[0].total, 50)
            XCTAssertEqual(list[0].rows[0].title, count == 9 ? "Title 1" : "One")
            XCTAssertEqual(list[0].rows[1].title, count == 9 ? "Title 2" : nil, "a title nobody can open is asked for once")
            XCTAssertEqual(list[0].rows[2].title, "Title 3")
            let calls = await script.calls
            XCTAssertEqual(calls.contains(overview), count == 10)
            XCTAssertEqual(calls.count, 11)
        }
    }

    func testATitleThatCannotBeOpenedLeavesItsRowAndNothingIsKeptForTheNextRead() async throws {
        let filter = "situation=person&limit=20"
        let page = Fixture.pageCommand(1, filter)
        let replies: CommandScript.Replies = [Fixture.organizations: .success(Fixture.orgs([1])),
                                              page: .success(Fixture.page([1, 2], total: 2))]
        let (script, client) = await client(replies.merging(Fixture.shown([1, 2])) { $1 })
        let first = try await client.fetchTasks(everybody, limit: 20)
        XCTAssertEqual(first[0].rows.map(\.title), ["Title 1", "Title 2"])
        await script.set(replies.merging([Fixture.showCommand(1): .success(Fixture.title("Renamed")),
                                          Fixture.showCommand(2): .failure(ReadError.processFailed)]) { $1 })
        let second = try await client.fetchTasks(everybody, limit: 20)
        XCTAssertEqual(second[0].rows.map(\.title), ["Renamed", nil], "no title of the read before")
        let calls = await script.calls
        XCTAssertEqual(calls.count, 4)
    }

    /// The tool searches, as only it opens a title. Its rows stay in its order and carry no total.
    func testATitleIsSearchedByTheToolInEveryOrganization() async throws {
        func command(_ organization: Int, _ text: [String]) -> [String] {
            ["task", "overview", "--org", Fixture.groupID(organization), "--mine", "--overview", "working", "--urgency", "low",
             "--limit", "200"] + text
        }
        for (search, arguments) in [("two words", ["--search", "two words"]), ("-dash", ["--search=-dash"])] {
            let (script, client) = await client([
                Fixture.organizations: .success(Fixture.orgs([1, 2])),
                command(1, arguments): .success(Fixture.titles([1: "Found", 2: "Found too"])),
                command(2, arguments): .success(Fixture.titles([:]))
            ])
            let query = TaskQuery(scope: .mine, situation: .working, urgency: "low", search: search)
            let sections = try await client.fetchTasks(query, limit: 20)
            XCTAssertEqual(sections.map { $0.rows.map(\.title) }, [["Found", "Found too"], []])
            XCTAssertEqual(sections.map(\.total), [nil, nil])
            XCTAssertEqual(sections.map(\.next), [nil, nil])
            let calls = await script.calls
            XCTAssertEqual(calls.count, 3)
        }
    }

    func testEveryQuestionIsListedAndOnlyTheFirstThreeGetATitle() async throws {
        let filter = "situation=answer&mine=1&limit=200"
        let (script, client) = await client([
            Fixture.organizations: .success(Fixture.orgs([1, 2])),
            Fixture.pageCommand(1, filter): .success(Fixture.page([5, 4], total: 2)),
            Fixture.pageCommand(2, filter): .success(Fixture.page([9, 8, 7], total: 3))
        ].merging(Fixture.shown([5, 4, 9])) { $1 })
        let questions = try await client.fetchQuestions()
        XCTAssertEqual(questions.rows.compactMap(\.taskId), [5, 4, 9, 8, 7].map(Fixture.taskID))
        XCTAssertEqual(questions.first.map(\.title), ["Title 5", "Title 4", "Title 9"])
        let calls = await script.calls
        XCTAssertEqual(calls.count, 6)
    }

    func testInvalidIDsNeverBecomeCommandArguments() async throws {
        let task: [String: Any] = ["task_id": "--unsafe", "org_id": Fixture.groupID(1)]
        let page = Fixture.json(["ok": true, "answer": ["tasks": [task], "next_before": NSNull(), "total": 1]])
        let (script, client) = await client([
            Fixture.organizations: .success(Fixture.json(["orgs": [["org_id": "../other"], ["org_id": Fixture.groupID(1)]]])),
            Fixture.pageCommand(1, "situation=person&limit=20"): .success(page)
        ])
        let sections = try await client.fetchTasks(everybody, limit: 20)
        XCTAssertEqual(sections.count, 1)
        XCTAssertNil(sections[0].name)
        XCTAssertEqual(sections[0].rows.map(\.displayTitle.isEmpty), [false])
        let calls = await script.calls
        XCTAssertEqual(calls.count, 2)
    }

    func testTheEndOfThePairingIsNoticedInAnyAnswer() async throws {
        let filter = "situation=person&limit=20"
        let ended = Fixture.json(["error": "agent_revoked"])
        for command in [Fixture.organizations, Fixture.pageCommand(1, filter), Fixture.showCommand(1)] {
            var replies: CommandScript.Replies = [Fixture.organizations: .success(Fixture.orgs([1])),
                                                  Fixture.pageCommand(1, filter): .success(Fixture.page([1], total: 1))]
            replies[command] = command == Fixture.showCommand(1) ? .failure(ReadError.unpaired) : .success(ended)
            let (_, client) = await client(replies)
            do {
                _ = try await client.fetchTasks(everybody, limit: 20)
                XCTFail("Expected the end of the pairing for \(command)")
            } catch { XCTAssertEqual(error as? ReadError, .unpaired) }
        }
    }

    func testOverviewHasLongerTimeoutThanOtherCommands() {
        XCTAssertEqual(AgentCommand.timeout(for: overview), 90)
        XCTAssertEqual(AgentCommand.timeout(for: Fixture.showCommand(1)), 45)
        XCTAssertEqual(AgentCommand.timeout(for: []), 45)
    }
}

private actor Counter {
    private var now = 0
    private var all = 0
    private(set) var most = 0
    /// Whether this is one of the first three commands.
    func enter() -> Bool {
        now += 1
        all += 1
        most = max(most, now)
        return all <= 3
    }
    func leave() { now -= 1 }
}
