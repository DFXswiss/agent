import XCTest
@testable import MenuBar

private enum PeopleFixture {
    static let fiveHour = ["api", "GET", "/v1/me/subscriptions/usage?period=five_hour"]
    static let week = ["api", "GET", "/v1/me/subscriptions/usage?period=week"]
    static let organizations = ["org", "list"]
    static let agents = ["api", "GET", "/v1/me/agents"]

    static func id(_ number: Int) -> String { TaskFixture.taskID(number) }
    static func members(_ organization: Int) -> [String] { ["member", "list", "--org", TaskFixture.groupID(organization)] }

    static func row(_ number: Int, tokens: Int = 100, share: Double = 0.5, sessions: Int = 2) -> [String: Any] {
        ["user_id": id(number), "tokens": tokens, "token_share": share, "quota_percent": NSNull(), "sessions": sessions]
    }

    static func usage(_ rows: [Any], total: Int? = nil) -> Data {
        TaskFixture.json(["ok": true, "answer": ["period": "week", "people": rows,
                                                 "people_total": ["people": total ?? rows.count, "tokens": 1]]])
    }

    static func orgs(_ numbers: [Int]) -> Data {
        TaskFixture.json(["orgs": numbers.map { ["org_id": TaskFixture.groupID($0), "name": "Example"] }])
    }

    static func list(_ names: [Int: String], me: Int? = nil) -> Data {
        TaskFixture.json(["members": names.map { number, name in
            ["user_id": id(number), "name": name, "is_me": number == me] as [String: Any]
        }])
    }

    static func people(_ numbers: [Int], names: PeopleNames = PeopleNames(), total: Int? = nil) -> People {
        let rows = numbers.map { PeopleUsage.Person(id: id($0), tokens: 1_500_000, share: 0.625, sessions: 3) }
        return People(usage: PeopleUsage(people: rows, total: total ?? rows.count), names: names)
    }
}

private typealias Fixture = PeopleFixture

final class PeopleTests: XCTestCase {
    override func setUp() { read(as: .en) }

    // MARK: The answer

    func testSharesAndOrderAreThoseOfTheHub() throws {
        let data = Fixture.usage([Fixture.row(2, tokens: 5, share: 0.1), Fixture.row(1, tokens: 45, share: 0.9)], total: 7)
        let usage = try PeopleUsage.decode(data)
        XCTAssertEqual(usage.people, [.init(id: Fixture.id(2), tokens: 5, share: 0.1, sessions: 2),
                                      .init(id: Fixture.id(1), tokens: 45, share: 0.9, sessions: 2)])
        XCTAssertEqual(usage.total, 7)
        XCTAssertTrue(try PeopleUsage.decode(Fixture.usage([])).people.isEmpty)
    }

    func testAMalformedRowIsLeftOutAndTheOthersStay() throws {
        var short = Fixture.row(3)
        short["token_share"] = nil
        let rows: [Any] = [Fixture.row(1), short, "text", Fixture.row(4, share: 1.1), Fixture.row(5, tokens: -1),
                           Fixture.row(1, tokens: 9), Fixture.row(6)]
        let usage = try PeopleUsage.decode(Fixture.usage(rows))
        XCTAssertEqual(usage.people.map(\.id), [Fixture.id(1), Fixture.id(6)])
        XCTAssertEqual(usage.people.first?.tokens, 100)
    }

    func testAnotherAnswerIsAnError() {
        for text in ["{}", #"{"ok":true,"answer":{}}"#,
                     #"{"ok":false,"answer":{"people":[],"people_total":{"people":0}}}"#] {
            XCTAssertThrowsError(try PeopleUsage.decode(Data(text.utf8))) { XCTAssertEqual($0 as? ReadError, .badResponse) }
        }
    }

    // MARK: The names

    func testNamesAreWrittenAsTheWebClientWritesThemAndNeverTheID() {
        var names = PeopleNames(me: "me", members: ["me": "Person A", "b": "Person B"], agents: ["agent"])
        XCTAssertEqual(["me", "b", "agent", "c"].map(names.name),
                       ["you", "Person B", "Agent of Person A", "Name not known yet"])
        XCTAssertEqual(["me", "b", "agent", "c"].map(names.knows), [true, true, true, false])
        names.members["me"] = nil
        XCTAssertEqual(names.name("agent"), "Agent of a member whose name is not known yet")
        read(as: .de)
        XCTAssertEqual(["me", "c"].map(names.name), ["du", "Name noch nicht bekannt"])
    }

    private func client(_ replies: CommandScript.Replies) async -> (CommandScript, AgentClient) {
        let script = CommandScript()
        await script.set(replies)
        return (script, AgentClient(run: { try await script.run($0) }))
    }

    func testNamesComeFromTheMembersOfEveryOrganization() async throws {
        let (script, client) = await client([
            Fixture.fiveHour: .success(Fixture.usage([1, 2, 3].map { Fixture.row($0) })),
            Fixture.organizations: .success(Fixture.orgs([1, 2])),
            Fixture.members(1): .success(Fixture.list([1: "Person A", 2: "Person B"], me: 2)),
            Fixture.members(2): .success(Fixture.list([2: "Other name", 3: "Person C"]))
        ])
        let people = try await client.fetchPeople(.fiveHour, known: nil)
        XCTAssertEqual(people.usage.people.map { people.names.name($0.id) }, ["Person A", "you", "Person C"])
        XCTAssertEqual(people.names.members[Fixture.id(2)], "Person B")
        let calls = await script.calls
        XCTAssertEqual(Set(calls), [Fixture.fiveHour, Fixture.organizations, Fixture.members(1), Fixture.members(2)])
        XCTAssertEqual(calls.count, 4)
    }

    func testAMissingNameIsAskedForAmongTheOwnAgentsOnly() async throws {
        let agents = TaskFixture.json(["ok": true, "answer": ["agents": [["agent_id": Fixture.id(2)]]]])
        let replies: CommandScript.Replies = [
            Fixture.fiveHour: .success(Fixture.usage([1, 2, 3, 4].map { Fixture.row($0) })),
            Fixture.organizations: .success(Fixture.orgs([1])),
            Fixture.members(1): .success(Fixture.list([1: "Person A", 4: ""], me: 1)),
            Fixture.agents: .success(agents)
        ]
        let (_, client) = await client(replies)
        let people = try await client.fetchPeople(.fiveHour, known: nil)
        let unknown = "Name not known yet"
        XCTAssertEqual(people.usage.people.map { people.names.name($0.id) }, ["you", "Agent of Person A", unknown, unknown])

        let (_, failing) = await self.client(replies.merging([Fixture.agents: .failure(ReadError.timeout)]) { $1 })
        let rest = try await failing.fetchPeople(.fiveHour, known: nil)
        XCTAssertEqual(rest.usage.people.map { rest.names.name($0.id) }, ["you", unknown, unknown, unknown])
    }

    func testKnownNamesAreNotReadAgainUntilSomebodyIsMissing() async throws {
        let known = PeopleNames(me: Fixture.id(1), members: [Fixture.id(1): "Person A"])
        let (script, client) = await client([Fixture.week: .success(Fixture.usage([Fixture.row(1)]))])
        _ = try await client.fetchPeople(.week, known: known)
        let first = await script.calls
        XCTAssertEqual(first, [Fixture.week])
        await script.set([
            Fixture.week: .success(Fixture.usage([Fixture.row(1), Fixture.row(2)])),
            Fixture.organizations: .success(Fixture.orgs([1])),
            Fixture.members(1): .success(Fixture.list([1: "Person A", 2: "Person B"]))
        ])
        let people = try await client.fetchPeople(.week, known: known)
        XCTAssertEqual(people.names.name(Fixture.id(2)), "Person B")
    }

    func testOneOrganizationMayFailButNotEveryOne() async throws {
        let replies: CommandScript.Replies = [
            Fixture.fiveHour: .success(Fixture.usage([Fixture.row(1), Fixture.row(2)])),
            Fixture.organizations: .success(Fixture.orgs([1, 2])),
            Fixture.members(1): .failure(ReadError.timeout),
            Fixture.members(2): .success(Fixture.list([2: "Person B"]))
        ]
        let (_, client) = await client(replies)
        let people = try await client.fetchPeople(.fiveHour, known: nil)
        XCTAssertEqual(people.usage.people.map { people.names.name($0.id) }, ["Name not known yet", "Person B"])

        for replaced in [[Fixture.members(2)], [Fixture.organizations], [Fixture.fiveHour]] {
            let broken = replies.merging(replaced.map { ($0, .failure(ReadError.timeout)) }) { $1 }
            let (_, client) = await self.client(broken)
            do {
                _ = try await client.fetchPeople(.fiveHour, known: nil)
                XCTFail("Expected an error for \(replaced)")
            } catch { XCTAssertEqual(error as? ReadError, .timeout) }
        }
    }

    // MARK: The card

    func testRowsShowTokensFirstAndTheShareOfTheHub() throws {
        let names = PeopleNames(members: [Fixture.id(1): "Person A"])
        let model = PeopleModel(PeopleReading(value: Fixture.people([1], names: names)), period: .fiveHour)
        let row = try XCTUnwrap(model.rows.first)
        XCTAssertEqual([row.name, row.percent, row.tokens, row.sessions], ["Person A", "62.5%", "1.5M", "3 sessions"])
        XCTAssertEqual(row.share, 62.5)
        XCTAssertEqual(row.barLabel, "Share of Person A of all tokens")
        XCTAssertNil(model.message)
        XCTAssertNil(model.showAll)
        XCTAssertFalse(model.retry)
    }

    func testAtMostTenRowsAndTheWayToTheOthers() {
        let ten = PeopleModel(PeopleReading(value: Fixture.people(Array(1...10))), period: .week)
        XCTAssertEqual(ten.rows.count, 10)
        XCTAssertNil(ten.showAll)
        let many = PeopleModel(PeopleReading(value: Fixture.people(Array(1...37))), period: .week)
        XCTAssertEqual(many.rows.map(\.id), (1...10).map(Fixture.id))
        XCTAssertEqual(many.showAll, "Show all 37")
        XCTAssertEqual(many.url?.absoluteString, "https://agent.dfx.swiss/subscriptions/usage/people?period=week")
        XCTAssertEqual(PeopleModel(nil, period: .fiveHour).url?.absoluteString,
                       "https://agent.dfx.swiss/subscriptions/usage/people")
    }

    func testLoadingNobodyAndAFailureHaveTheirOwnWords() {
        XCTAssertEqual(PeopleModel(nil, period: .week).message, "Loading usage…")
        XCTAssertEqual(PeopleModel(PeopleReading(value: Fixture.people([])), period: .week).message,
                       "Nobody used a subscription in this period.")
        let failed = PeopleModel(PeopleReading(value: Fixture.people([1]), error: .timeout), period: .week)
        XCTAssertEqual(failed.message, "The usage could not be loaded: agent.dfx.swiss did not answer in time.")
        XCTAssertTrue(failed.retry)
        XCTAssertEqual(failed.rows.count, 1)
        XCTAssertEqual(Set([ReadError.timeout, .processFailed, .badResponse, .unpaired].map(\.reason)).count, 4)
        XCTAssertEqual(UsagePeriod.allCases.map(\.label), ["5 hours", "Week"])
        read(as: .de)
        XCTAssertEqual(UsagePeriod.allCases.map(\.label), ["5 Stunden", "Woche"])
    }
}

private actor PeopleStub: AgentReading {
    private(set) var calls: [UsagePeriod] = []
    private(set) var known: [Bool] = []
    private var error: ReadError?
    private var unpaired = false
    private var gate: Gate?

    func fail(_ error: ReadError?) { self.error = error }
    func unpair() { unpaired = true }
    func hold(_ gate: Gate) { self.gate = gate }

    func fetchPeople(_ period: UsagePeriod, known: PeopleNames?) async throws -> People {
        calls.append(period)
        self.known.append(known != nil)
        await gate?.wait()
        if let error { throw error }
        return Fixture.people([1], names: PeopleNames(members: [Fixture.id(1): "Person A"]))
    }

    func fetchSummary() throws -> Summary {
        if unpaired { throw ReadError.unpaired }
        return Summary(free: 40)
    }
    func fetchCounts() -> TaskCounts { TaskCounts(mine: ["answer": 0], all: [:]) }
    func fetchList(scope: TaskScope, situation: TaskSituation, search: String) -> TaskList { TaskList(total: 0) }
}

@MainActor
final class PeopleStoreTests: XCTestCase {
    private var date = Date(timeIntervalSince1970: 0)

    override func setUp() async throws { read(as: .en) }

    private func make(_ stub: PeopleStub, defaults: UserDefaults? = nil) -> (MenuBarStore, WindowState) {
        let store = MenuBarStore(defaults: defaults ?? isolatedDefaults(), client: stub, locate: { true },
                                 now: { [unowned self] in date })
        return (store, WindowState(store: store))
    }

    func testPeopleAreReadOnlyWhileTheirPageIsShown() async {
        let stub = PeopleStub()
        let (store, state) = make(stub)
        defer { store.stop() }
        func calls() async -> Int {
            await store.peopleJob?.value
            return await stub.calls.count
        }
        await store.refreshAll()
        var count = await calls()
        XCTAssertEqual(count, 0)
        state.navigate(.subscriptions)
        count = await calls()
        XCTAssertEqual(count, 1)
        XCTAssertEqual(store.people[.fiveHour]?.value?.usage.people.count, 1)
        await store.refreshAll()
        count = await calls()
        XCTAssertEqual(count, 2)
        state.navigate(.settings)
        await store.refreshAll()
        count = await calls()
        XCTAssertEqual(count, 2)
        let known = await stub.known
        XCTAssertEqual(known, [false, false], "a refresh reads the names again")
    }

    func testAnAnswerOfTheLastMinuteServesAndTheOtherPeriodIsReadWithTheKnownNames() async {
        let stub = PeopleStub()
        let (store, state) = make(stub)
        defer { store.stop() }
        state.load()
        await store.peopleJob?.value
        state.usagePeriod = .week
        await store.peopleJob?.value
        state.usagePeriod = .fiveHour
        await store.peopleJob?.value
        var calls = await stub.calls
        XCTAssertEqual(calls, [.fiveHour, .week])
        let known = await stub.known
        XCTAssertEqual(known, [false, true])
        date = date.addingTimeInterval(60)
        state.load()
        await store.peopleJob?.value
        state.showPeople(force: true)
        await store.peopleJob?.value
        calls = await stub.calls
        XCTAssertEqual(calls, [.fiveHour, .week, .fiveHour, .fiveHour])
    }

    func testAFailureStaysInItsCardAndKeepsTheLastAnswer() async {
        let stub = PeopleStub()
        let (store, state) = make(stub)
        defer { store.stop() }
        await store.refreshAll()
        state.load()
        await store.peopleJob?.value
        for error in [ReadError.timeout, .processFailed] {
            await stub.fail(error)
            state.showPeople(force: true)
            await store.peopleJob?.value
            XCTAssertEqual(store.people[.fiveHour]?.error, error)
            XCTAssertNotNil(store.people[.fiveHour]?.value)
            XCTAssertEqual(store.summary.value?.free, 40)
            XCTAssertFalse(store.offline)
            XCTAssertFalse(store.unpaired)
        }
        await stub.fail(nil)
        state.load()
        await store.peopleJob?.value
        XCTAssertNil(store.people[.fiveHour]?.error)
    }

    func testLeavingThePageDropsTheReadInFlight() async {
        let stub = PeopleStub()
        let gate = Gate()
        await stub.hold(gate)
        let (store, state) = make(stub)
        defer { store.stop() }
        state.load()
        let job = store.peopleJob
        XCTAssertNotNil(job)
        state.navigate(.settings)
        await gate.release()
        await job?.value
        XCTAssertNil(store.people[.fiveHour]?.value)
        state.navigate(.subscriptions)
        await store.peopleJob?.value
        XCTAssertNotNil(store.people[.fiveHour]?.value)
    }

    func testPeopleStayInMemoryAndGoWithThePairing() async {
        let stub = PeopleStub()
        let defaults = isolatedDefaults()
        let (store, state) = make(stub, defaults: defaults)
        defer { store.stop() }
        await store.refreshAll()
        state.load()
        await store.peopleJob?.value
        XCTAssertEqual(store.people.count, 1)
        let stored = String(describing: defaults.dictionaryRepresentation())
        XCTAssertFalse(stored.contains("Person A") || stored.contains(Fixture.id(1)))
        store.stop()
        XCTAssertTrue(store.people.isEmpty)
        state.load()
        await store.peopleJob?.value
        XCTAssertEqual(store.people.count, 1)
        state.navigate(.settings)
        await stub.unpair()
        await store.refreshAll()
        XCTAssertTrue(store.unpaired)
        XCTAssertTrue(store.people.isEmpty)
    }
}
