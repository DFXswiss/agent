import XCTest
@testable import MenuBar

private actor Stub: AgentReading {
    private(set) var tokenCalls = 0
    private(set) var summaries = 0
    private(set) var counters = 0
    private var empty = false
    private var failSummary = false
    private var failCounts = false
    private var failQuestions = false
    private var blocked = false
    private var gate: CheckedContinuation<Void, Never>?
    private var entered: CheckedContinuation<Void, Never>?

    func clearQuestions() { empty = true }
    func fail(questions: Bool) { failQuestions = questions }
    func fail(summary: Bool, counts: Bool) {
        failSummary = summary
        failCounts = counts
    }

    func block() { blocked = true }
    func waitUntilBlocked() async {
        if gate == nil { await withCheckedContinuation { entered = $0 } }
    }
    func release() {
        blocked = false
        gate?.resume()
        gate = nil
    }

    func fetchTokenUse(_ days: Overview.Tokens) async throws -> TokenUse {
        tokenCalls += 1
        guard tokenCalls == 1 else { throw ReadError.timeout }
        return TokenUse(hours: [Date(timeIntervalSince1970: 0)], tokens: ["one": [34]])
    }

    func fetchSummary() async throws -> Summary {
        summaries += 1
        if blocked && summaries == 1 {
            await withCheckedContinuation {
                gate = $0
                entered?.resume()
                entered = nil
            }
        }
        if failSummary { throw ReadError.timeout }
        return Summary(free: Double(summaries), overview: .sample())
    }

    func fetchCounts() async throws -> TaskCounts {
        counters += 1
        if failCounts { throw ReadError.badResponse }
        return TaskCounts(mine: ["answer": empty ? 0 : counters, "working": 2], all: ["working": 4])
    }

    func fetchQuestions() async throws -> Questions {
        if failQuestions { throw ReadError.timeout }
        let rows = empty ? [] : [TaskRow(taskId: "a", orgId: nil, title: "Old")]
        return Questions(rows: rows, first: rows)
    }
}

private struct Unpaired: AgentReading {
    func fetchSummary() throws -> Summary { throw ReadError.unpaired }
    func fetchCounts() throws -> TaskCounts { throw ReadError.unpaired }
}

/// A pairing that one of the reads finds ended. From then on every read fails, except a counter that was asked before.
private actor Pairing: AgentReading {
    enum Read: CaseIterable { case pairing, summary, counts, questions, tasks, tokens, people }
    private var ended: Read?
    private var over = false
    private var agent = "first"
    private var unreachable = false
    private var gate: Gate?
    private var answer: Gate?
    private var held: Gate?
    /// The read that finds the end is on its way.
    private(set) var asked = false

    func end(_ read: Read, holdingCounts gate: Gate? = nil, answering answer: Gate? = nil) {
        ended = read
        self.gate = gate
        self.answer = answer
    }

    /// A read of the former pairing that is still on its way finds it ended, the new one has not ended.
    func pairAnew() {
        agent = "second"
        ended = nil
    }
    func fail(_ failing: Bool) { unreachable = failing }
    func hold(_ pairing: Gate) { held = pairing }

    func fetchPairing() async throws -> String {
        await held?.wait()
        try await check(.pairing)
        if unreachable { throw ReadError.timeout }
        return agent
    }

    /// A read that is held answers late, whatever became of its task.
    private func check(_ read: Read) async throws {
        let asker = agent
        if ended == read, let answer {
            asked = true
            await answer.wait()
        }
        if asker != agent { throw ReadError.unpaired }
        if ended == read { over = gate == nil }
        if ended == read || over { throw ReadError.unpaired }
    }

    func fetchSummary() async throws -> Summary {
        try await check(.summary)
        return Summary(free: 40, overview: .sample())
    }
    func fetchCounts() async throws -> TaskCounts {
        await gate?.wait()
        try await check(.counts)
        return TaskCounts(mine: ["answer": 900], all: ["person": 900])
    }
    func fetchQuestions() async throws -> Questions {
        try await check(.questions)
        let rows = [TaskRow(taskId: agent, orgId: nil, title: "Title")]
        return Questions(rows: rows, first: rows)
    }
    func fetchTasks(_ query: TaskQuery, limit: Int) async throws -> [TaskSection] {
        try await check(.tasks)
        return [TaskSection(organization: "a", rows: [TaskRow(taskId: agent, orgId: nil)], total: 900, next: "more")]
    }
    func fetchMore(_ query: TaskQuery, of section: TaskSection) async throws -> TaskSection {
        try await check(.tasks)
        var section = section
        section.rows.append(TaskRow(taskId: agent, orgId: nil))
        return section
    }
    func fetchTokenUse(_ days: Overview.Tokens) async throws -> TokenUse {
        try await check(.tokens)
        return TokenUse(hours: [Date(timeIntervalSince1970: 0)], tokens: ["one": [34]])
    }
    func fetchPeople(_ period: UsagePeriod) async throws -> People {
        try await check(.people)
        return People(usage: PeopleUsage(people: [], total: 0), names: PeopleNames(members: ["a": agent]))
    }
}

/// The commands of the tool for one client. The lists of the tasks stay on their way and hold all three slots.
private actor Tool {
    private(set) var checks = 0
    private(set) var lists = 0
    let list = Gate()
    private var check: Gate?
    private var organizations: [Int] = []

    func have(_ organizations: [Int]) { self.organizations = organizations }
    /// Until the next call the check fails, once it may answer.
    func fail(answering check: Gate?) { self.check = check }

    func run(_ arguments: [String]) async throws -> Data {
        if arguments == TaskFixture.organizations { return TaskFixture.orgs(organizations) }
        switch arguments[2] {
        case "/v1/agent/me":
            checks += 1
            if let check {
                await check.wait()
                throw ReadError.timeout
            }
            return TaskFixture.json(["ok": true, "answer": ["agent_id": "agent"]])
        case "/v1/me/subscriptions/summary": return summaryAnswer
        case "/v1/me/tasks/counts", "/v1/me/tasks/counts?mine=1":
            return TaskFixture.json(["ok": true, "answer": ["by_situation": ["answer": 0, "working": 2]]])
        default:
            lists += 1
            await list.wait()
            return TaskFixture.page([], total: 0)
        }
    }
}

/// Numbers its answers, so a test sees which of them is shown, and answers the check of the pairing when it may.
private actor Numbered: AgentReading {
    private(set) var checks = 0
    private(set) var summaries = 0
    private(set) var counters = 0
    private(set) var pages = 0
    private(set) var charts = 0
    /// The reads that ended with their task.
    private(set) var cancelled = 0
    enum Read: CaseIterable { case summary, counts }
    /// One read that waits for its gate and may then fail.
    struct Turn {
        var read = Read.summary
        var number = 2
        var gate: Gate?
        var error: ReadError?
        /// It ends with its task, as a command of the tool does, and never without a gate. Otherwise it answers late.
        var heeds = false
    }
    private var agent: String?
    private var check: Gate?
    private var turns: [Turn] = []
    private var failure = ReadError.timeout

    init(agent: String? = "first", check: Gate? = nil) {
        self.agent = agent
        self.check = check
    }

    /// Without an agent the check fails.
    func pair(_ agent: String?, answering check: Gate, failing failure: ReadError = .timeout, turns: [Turn] = []) {
        self.agent = agent
        self.check = check
        self.failure = failure
        self.turns = turns
    }

    private func take(_ read: Read, _ number: Int) async throws {
        guard let turn = turns.first(where: { $0.read == read && $0.number == number }) else { return }
        if turn.heeds {
            do {
                while await turn.gate?.released != true { try await Task.sleep(for: .milliseconds(5)) }
                try Task.checkCancellation()
            } catch {
                cancelled += 1
                throw error
            }
        } else {
            await turn.gate?.wait()
        }
        if let error = turn.error { throw error }
    }

    func fetchPairing() async throws -> String {
        checks += 1
        await check?.wait()
        guard let agent else { throw failure }
        return agent
    }
    func fetchSummary() async throws -> Summary {
        summaries += 1
        let number = summaries
        try await take(.summary, number)
        return Summary(free: Double(number), overview: .sample())
    }
    func fetchTokenUse(_ days: Overview.Tokens) -> TokenUse {
        charts += 1
        return TokenUse(hours: [Date(timeIntervalSince1970: 0)], tokens: ["one": [34]])
    }
    func fetchCounts() async throws -> TaskCounts {
        counters += 1
        let number = counters
        try await take(.counts, number)
        return TaskCounts(mine: ["answer": number], all: [:])
    }
    func fetchQuestions() -> Questions { Questions(rows: [TaskRow(taskId: agent, orgId: nil)]) }
    func fetchPeople(_ period: UsagePeriod) -> People {
        pages += 1
        return People(usage: PeopleUsage(people: [], total: 0), names: PeopleNames(members: [:]))
    }
    func fetchTasks(_ query: TaskQuery, limit: Int) -> [TaskSection] {
        pages += 1
        return []
    }

    /// Waits until so many reads of each kind began, and gives their answers the time to arrive.
    func began(_ reads: Int) async throws {
        for _ in 0..<400 where summaries < reads || counters < reads { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual([summaries, counters], [reads, reads])
        try await Task.sleep(for: .milliseconds(50))
    }
}

@MainActor
final class MenuBarStoreTests: XCTestCase {
    override func setUp() async throws { read(as: .en) }

    private func store(_ client: any AgentReading, now: @escaping () -> Date = Date.init) -> MenuBarStore {
        MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true }, now: now)
    }

    func testTheReadsStartBesideTheCheckOfThePairingAndShowNothingBeforeItsAnswer() async throws {
        let client = Numbered()
        let store = store(client)
        defer { store.stop() }
        await store.refreshAll()
        let check = Gate()
        await client.pair("first", answering: check)
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        XCTAssertEqual(store.summary.value?.free, 1)
        XCTAssertEqual(store.counts.value?.questions, 1)
        await check.release()
        await refresh.value
        XCTAssertEqual(store.summary.value?.free, 2)
        XCTAssertEqual(store.counts.value?.questions, 2)
        try await client.began(2)
    }

    func testAnswersFromBeforeAnotherPairingAreDroppedAndReadAgain() async throws {
        let client = Numbered()
        let store = store(client)
        defer { store.stop() }
        await store.refreshAll()
        let check = Gate(), third = Gate()
        await client.pair("second", answering: check, turns: [.init(number: 3, gate: third)])
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        await check.release()
        try await client.began(3)
        XCTAssertNil(store.summary.value, "neither the figures of the former pairing nor what was read beside the check")
        XCTAssertEqual(store.counts.value?.questions, 3)
        await third.release()
        await refresh.value
        XCTAssertEqual(store.summary.value?.free, 3)
        XCTAssertEqual(store.questions.value?.rows.first?.taskId, "second")
    }

    /// How the check of the pairing and the refresh around it end.
    private enum Ending: CaseIterable {
        case same, another, failed
        /// Stopped while the check runs, which then fails or names an agent all the same.
        case stopped, stoppedBeforeSame, stoppedBeforeAnother
        case stoppedAfterSame, stoppedReadingAgain

        var beforeTheCheck: Bool { self == .stopped || self == .stoppedBeforeSame || self == .stoppedBeforeAnother }
        var afterTheCheck: Bool { self == .stoppedAfterSame || self == .stoppedReadingAgain }
    }

    /// What a refresh leaves behind: the value of the read a cell is about and of the other one, by their numbers.
    private struct Left: Equatable {
        var value: Int?
        var failed = false
        var other: Int?
        var questions = true
        var unpaired = false
        var page = true
        var remembered = true
        var startedAfterTheStop = 0
        var pageReadAfterAFailedCheck = false
    }

    /// The table of ADR-4509: every end of an early read against every end of the check, for both reads, and with the
    /// answer of the read before and after that of the check. The first read of each kind is the one before.
    /// A cell that hangs, also in its first refresh, fails by its name after ten seconds, and the whole table ends after
    /// two minutes.
    func testEveryEndOfAnEarlyReadAgainstEveryEndOfTheCheck() async throws {
        let limit = Date(timeIntervalSinceNow: 120)
        var cells = 0
        for read in Numbered.Read.allCases {
            for ending in Ending.allCases {
                for error in [nil, ReadError.unpaired, .timeout] {
                    for late in ending.afterTheCheck ? [true] : [false, true] {
                        let expected = expected(ending, error)
                        let answer = error.map { "\($0)" } ?? "values"
                        let cell = "cell \(read), \(ending), \(answer), \(late ? "late" : "early")"
                        let left = try await within(min(10, limit.timeIntervalSinceNow)) {
                            try await self.left(read, ending, error, late: late, expected)
                        }
                        guard let left else { return XCTFail("no end in time: \(cell)") }
                        XCTAssertEqual(left, expected, cell)
                        cells += 1
                    }
                }
            }
        }
        XCTAssertEqual(cells, 84)
    }

    private final class Box<Value> { var result: Result<Value, Error>? }

    /// What `work` returns, or nothing when it did not end within so many seconds.
    private func within<Value>(_ seconds: TimeInterval,
                               _ work: @escaping @MainActor () async throws -> Value) async throws -> Value? {
        let end = Date(timeIntervalSinceNow: seconds)
        let box = Box<Value>()
        let job = Task {
            do { box.result = .success(try await work()) } catch { box.result = .failure(error) }
        }
        while box.result == nil, Date() < end { try await Task.sleep(for: .milliseconds(5)) }
        job.cancel()
        return try box.result?.get()
    }

    func testWorkThatHangsEndsInItsTime() async throws {
        let gate = Gate(), began = Date()
        let hung = try await within(0.05) { await gate.wait() }
        XCTAssertNil(hung)
        XCTAssertLessThan(Date().timeIntervalSince(began), 5)
        await gate.release()
        let done = try await within(5) { 1 }
        XCTAssertEqual(done, 1)
    }

    private func expected(_ ending: Ending, _ error: ReadError?) -> Left {
        let another = ending == .another || ending == .stoppedBeforeAnother
        if error == .unpaired, !another {
            return Left(value: nil, other: nil, questions: false, unpaired: true, page: false, remembered: false)
        }
        switch ending {
        case .same: return Left(value: error == nil ? 2 : 1, failed: error != nil, other: 2)
        case .another: return Left(value: 3, other: 3)
        case .failed: return Left(value: 1, failed: true, other: 1)
        case .stopped, .stoppedBeforeSame: return Left(value: 1, other: 1, page: false)
        case .stoppedBeforeAnother: return Left(value: nil, other: nil, questions: false, page: false, remembered: false)
        case .stoppedAfterSame: return Left(value: 1, other: 2, page: false)
        case .stoppedReadingAgain: return Left(value: nil, other: 3, page: false, remembered: false)
        }
    }

    private func left(_ read: Numbered.Read, _ ending: Ending, _ error: ReadError?, late: Bool,
                      _ expected: Left) async throws -> Left {
        let client = Numbered()
        let defaults = isolatedDefaults()
        let store = MenuBarStore(defaults: defaults, client: client, locate: { true }, center: CenterSpy())
        defer { store.stop() }
        func number(_ kind: Numbered.Read) -> Int? {
            kind == .summary ? store.summary.value?.free.map { Int($0) } : store.counts.value?.questions
        }
        let other: Numbered.Read = read == .summary ? .counts : .summary
        func until(_ ready: () async -> Bool) async throws {
            for _ in 0..<200 {
                if await ready() { return }
                try await Task.sleep(for: .milliseconds(5))
            }
        }
        func started() async -> Int { await client.summaries + client.counters + client.pages }

        await store.refreshAll()
        store.showPeople(.week)
        try await until { store.people.value != nil }
        let check = Gate(), gate = Gate()
        let agent: String? = switch ending {
        case .same, .stoppedBeforeSame, .stoppedAfterSame: "first"
        case .another, .stoppedBeforeAnother, .stoppedReadingAgain: "second"
        case .failed, .stopped: nil
        }
        let again = ending == .stoppedReadingAgain
        await client.pair(agent, answering: check,
                          turns: [.init(read: read, number: again ? 3 : 2, gate: late ? gate : nil, error: error)])
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)

        var before: Int?
        if ending.beforeTheCheck {
            before = await started()
            store.stop()
        }
        await check.release()
        if ending.afterTheCheck {
            let shown = ending == .stoppedAfterSame ? 2 : 3
            try await until {
                let pages = await client.pages, reads = await client.summaries + client.counters
                return pages == 2 && (!again || reads == 6) && number(other) == shown
                    && (other == .summary || store.questions.value != nil)
            }
            before = await started()
            store.stop()
        }
        try await Task.sleep(for: .milliseconds(20))
        await gate.release()
        await refresh.value
        try await Task.sleep(for: .milliseconds(20))

        func now() async -> Left {
            let after = await started(), pages = await client.pages
            let unpaired = store.unpaired
            // Which of the two reads marks an ended pairing last is chance, and nothing is shown of it.
            let failed = !unpaired && (read == .summary ? store.summary.failed : store.counts.failed)
            // The questions follow the counts, so they are missing exactly where those were not read again.
            let missing = read == .counts && !unpaired && again
            let questions = (store.questions.value != nil) != missing
            return Left(value: number(read), failed: failed, other: number(other), questions: questions,
                        unpaired: unpaired, page: store.people.value != nil,
                        remembered: defaults.data(forKey: Notifier.stateKey) != nil,
                        startedAfterTheStop: before.map { after - $0 } ?? 0,
                        pageReadAfterAFailedCheck: ending == .failed && pages > 1)
        }
        try await until { await now() == expected }
        return await now()
    }

    /// One read finds that the new pairing ended while the other one is still read again.
    func testNothingIsShownOfANewPairingThatEnded() async throws {
        for read in Numbered.Read.allCases {
            let client = Numbered()
            let store = store(client)
            defer { store.stop() }
            await store.refreshAll()
            let check = Gate(), second = Gate()
            let other: Numbered.Read = read == .summary ? .counts : .summary
            await client.pair("second", answering: check, turns: [.init(read: other, number: 3, gate: second),
                                                                  .init(read: read, number: 3, error: .unpaired)])
            let refresh = Task { await store.refreshAll() }
            try await client.began(2)
            await check.release()
            for _ in 0..<400 where !store.unpaired { try await Task.sleep(for: .milliseconds(5)) }
            await second.release()
            await refresh.value
            XCTAssertTrue(store.unpaired, "\(read)")
            XCTAssertNil(store.summary.value, "\(read)")
            XCTAssertNil(store.counts.value, "\(read)")
            try await client.began(3)
        }
    }

    /// The early reads never answer by themselves: they are ended, and nothing waits for them.
    func testAnotherPairingEndsBothEarlyReadsAndStartsBothAgainAtOnce() async throws {
        let client = Numbered()
        let store = store(client)
        defer { store.stop() }
        await store.refreshAll()
        let check = Gate()
        await client.pair("second", answering: check,
                          turns: [.init(read: .summary, heeds: true), .init(read: .counts, heeds: true)])
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        await check.release()
        try await client.began(3)
        let ended: Void? = try await within(5) { await refresh.value }
        XCTAssertNotNil(ended)
        let cancelled = await client.cancelled
        XCTAssertEqual(cancelled, 2)
        XCTAssertEqual(store.summary.value?.free, 3)
        XCTAssertEqual(store.counts.value?.questions, 3)
    }

    /// The stop reaches the early reads at once, not only when the check answers.
    func testAStopEndsTheEarlyReads() async throws {
        let client = Numbered()
        let store = store(client)
        await store.refreshAll()
        let check = Gate()
        await client.pair("first", answering: check,
                          turns: [.init(read: .summary, heeds: true), .init(read: .counts, heeds: true)])
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        store.stop()
        for _ in 0..<400 where await client.cancelled < 2 { try await Task.sleep(for: .milliseconds(5)) }
        let cancelled = await client.cancelled
        XCTAssertEqual(cancelled, 2)
        await check.release()
        await refresh.value
    }

    /// Both orders put the stop on the main actor before the reads: before the check and the refresh began, and after
    /// the check but before the two reads beside it.
    func testAStopBeforeTheReadsBeganStartsNone() async throws {
        for later in [false, true] {
            let client = Numbered()
            let store = store(client)
            await store.refreshAll()
            let refresh = Task { await store.refreshAll() }
            Task { if later { Task { store.stop() } } else { store.stop() } }
            await refresh.value
            try await Task.sleep(for: .milliseconds(50))
            let started = await [client.checks, client.summaries, client.counters]
            XCTAssertEqual(started, [later ? 2 : 1, 1, 1], "\(later)")
            XCTAssertEqual(store.summary.value?.free, 1, "\(later)")
        }
    }

    /// The early reads never answer by themselves: a failed check ends them, so "Try again" starts anew at once.
    func testAFailedCheckEndsTheEarlyReadsAndTheNextRefreshStartsAtOnce() async throws {
        let client = Numbered()
        let store = store(client)
        defer { store.stop() }
        await store.refreshAll()
        let check = Gate()
        await client.pair(nil, answering: check,
                          turns: [.init(read: .summary, heeds: true), .init(read: .counts, heeds: true)])
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        await check.release()
        let ended: Void? = try await within(5) { await refresh.value }
        XCTAssertNotNil(ended)
        let cancelled = await client.cancelled
        XCTAssertEqual(cancelled, 2)
        XCTAssertTrue(store.offline)
        XCTAssertEqual(store.summary.value?.free, 1)
        await client.pair("first", answering: check)
        store.opened()
        try await client.began(3)
        for _ in 0..<400 where store.offline { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(store.summary.value?.free, 3)
        XCTAssertEqual(store.counts.value?.questions, 3)
    }

    /// The early reads of a refresh that failed or was stopped are still on their way. An opening begins the next refresh,
    /// which asks once they ended, and only once however often something opens; the page waits for its check.
    func testAnOpeningWhileARefreshStillEndsStartsANewCheck() async throws {
        enum Moment: CaseIterable { case failed, stopped, stoppedDuringTheCheck }
        for moment in Moment.allCases {
            let client = Numbered()
            let store = store(client)
            defer { store.stop() }
            await store.refreshAll()
            let check = Gate(), reads = Gate(), again = Gate()
            await client.pair(moment == .stopped ? "first" : nil, answering: check,
                              turns: [.init(read: .summary, gate: reads), .init(read: .counts, gate: reads)])
            let refresh = Task { await store.refreshAll() }
            try await client.began(2)
            if moment != .failed { store.stop() }
            if moment != .stoppedDuringTheCheck { await check.release() }
            for _ in 0..<400 where moment == .failed && !store.offline { try await Task.sleep(for: .milliseconds(5)) }
            try await Task.sleep(for: .milliseconds(50))
            if moment != .failed { store.start() }
            store.opened()
            if moment == .stoppedDuringTheCheck { await check.release() }
            try await Task.sleep(for: .milliseconds(50))
            await client.pair("first", answering: again)
            store.showTasks(TaskQuery())
            store.opened()
            try await Task.sleep(for: .milliseconds(50))
            var started = await [client.checks, client.pages]
            XCTAssertEqual(started, [2, 0], "\(moment)")
            try await client.began(2)

            await reads.release()
            for _ in 0..<400 where await client.checks < 3 { try await Task.sleep(for: .milliseconds(5)) }
            store.opened()
            try await Task.sleep(for: .milliseconds(50))
            started = await [client.checks, client.pages]
            XCTAssertEqual(started, [3, 0], "\(moment)")
            XCTAssertEqual(store.summary.value?.free, 1, "\(moment)")

            await again.release()
            for _ in 0..<400 where store.tasks.value == nil || store.summary.value?.free != 3 {
                try await Task.sleep(for: .milliseconds(5))
            }
            await refresh.value
            try await Task.sleep(for: .milliseconds(50))
            started = await [client.checks, client.pages]
            XCTAssertEqual(started, [3, 1], "\(moment)")
            XCTAssertEqual(store.summary.value?.free, 3, "\(moment)")
            XCTAssertEqual(store.counts.value?.questions, 3, "\(moment)")
            XCTAssertFalse(store.offline, "\(moment)")
        }
    }

    /// A store whose second refresh failed, while its early reads are on their way until `reads` opens.
    private func failing(_ client: Numbered, reads: Gate, error: ReadError? = nil) async throws -> MenuBarStore {
        let store = store(client)
        store.start()
        for _ in 0..<400 where store.questions.value == nil { try await Task.sleep(for: .milliseconds(5)) }
        try await Task.sleep(for: .milliseconds(50))
        let check = Gate()
        await client.pair(nil, answering: check, turns: [.init(read: .summary, gate: reads, error: error),
                                                         .init(read: .counts, gate: reads)])
        store.opened()
        try await client.began(2)
        await check.release()
        for _ in 0..<400 where !store.offline { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertTrue(store.offline)
        return store
    }

    /// The next refresh began before the former one ended, and both fail.
    func testEveryFailedRefreshCountsAlsoWhenTheNextOneBegan() async throws {
        let client = Numbered()
        let reads = Gate(), again = Gate()
        let store = try await failing(client, reads: reads)
        defer { store.stop() }
        XCTAssertEqual(store.failures, 0)
        await client.pair(nil, answering: again)
        store.opened()
        await reads.release()
        for _ in 0..<400 where await client.checks < 3 { try await Task.sleep(for: .milliseconds(5)) }
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(store.failures, 1)
        await again.release()
        for _ in 0..<400 where store.failures != 2 { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(store.failures, 2)
        await client.pair("first", answering: again)
        store.opened()
        for _ in 0..<400 where store.failures != 0 { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertEqual(store.failures, 0)
        XCTAssertFalse(store.offline)
    }

    /// An early read of the former refresh says it while the next one waits. That one asks anew and is not ended by it.
    func testALateEndOfThePairingDoesNotEndTheNextRefresh() async throws {
        let client = Numbered()
        let reads = Gate(), again = Gate()
        let store = try await failing(client, reads: reads, error: .unpaired)
        defer { store.stop() }
        await client.pair("first", answering: again)
        store.opened()
        await reads.release()
        for _ in 0..<400 where await client.checks < 3 { try await Task.sleep(for: .milliseconds(5)) }
        try await client.began(2)
        XCTAssertTrue(store.unpaired)
        XCTAssertNil(store.summary.value)
        await again.release()
        for _ in 0..<400 where store.unpaired { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertFalse(store.unpaired)
        XCTAssertEqual(store.summary.value?.free, 3)
        XCTAssertEqual(store.counts.value?.questions, 3)
    }

    func testAStopWhileTheNextRefreshWaitsStartsNothing() async throws {
        let client = Numbered()
        let reads = Gate(), again = Gate()
        let store = try await failing(client, reads: reads)
        await again.release()
        await client.pair("first", answering: again)
        store.opened()
        store.stop()
        await reads.release()
        try await Task.sleep(for: .milliseconds(50))
        let started = await [client.checks, client.summaries, client.counters]
        XCTAssertEqual(started, [2, 2, 2])
        XCTAssertEqual(store.summary.value?.free, 1)
    }

    /// The lists of an open page hold all three slots, so the early reads still wait for one when the check fails.
    func testAFailedCheckDoesNotWaitForAnEarlyReadWithoutASlot() async throws {
        let tool = Tool()
        let store = store(AgentClient(run: { try await tool.run($0) }))
        defer { store.stop() }
        await store.refreshAll()
        XCTAssertFalse(store.offline)
        await tool.have([1, 2, 3])
        store.showTasks(TaskQuery())
        for _ in 0..<400 where await tool.lists < 3 { try await Task.sleep(for: .milliseconds(5)) }
        let check = Gate()
        await tool.fail(answering: check)
        let refresh = Task { await store.refreshAll() }
        try await Task.sleep(for: .milliseconds(50))
        await check.release()
        let ended: Void? = try await within(5) { await refresh.value }
        XCTAssertNotNil(ended)
        XCTAssertTrue(store.offline)
        await tool.fail(answering: nil)
        store.opened()
        for _ in 0..<400 where await tool.checks < 3 { try await Task.sleep(for: .milliseconds(5)) }
        let started = await [tool.checks, tool.lists]
        XCTAssertEqual(started, [3, 3])
        await tool.list.release()
        for _ in 0..<400 where store.offline { try await Task.sleep(for: .milliseconds(5)) }
        XCTAssertFalse(store.offline, "the reads that gave up left the slots as they were")
    }

    func testAStopRightAfterWakingStartsNoRead() async throws {
        var date = Date(timeIntervalSince1970: 0)
        let client = Numbered()
        let store = store(client, now: { date })
        store.start()
        for _ in 0..<400 where store.questions.value == nil { try await Task.sleep(for: .milliseconds(5)) }
        // The first refresh ends after its last answer; while it runs, waking starts nothing anyway.
        try await Task.sleep(for: .milliseconds(50))
        date = date.addingTimeInterval(601)
        store.woke()
        store.stop()
        try await Task.sleep(for: .milliseconds(50))
        let started = await [client.checks, client.summaries, client.counters]
        XCTAssertEqual(started, [1, 1, 1])
        XCTAssertEqual(store.summary.value?.free, 1)
    }

    /// The questions and every page: the answer comes after the stop and says that the pairing ended.
    func testAStoppedReadStillSaysThatThePairingEnded() async throws {
        for read in [Pairing.Read.questions, .tasks, .tokens, .people] {
            let client = Pairing()
            let defaults = isolatedDefaults()
            let store = MenuBarStore(defaults: defaults, client: client, locate: { true }, center: CenterSpy())
            await store.refreshAll()
            XCTAssertNotNil(store.summary.value)
            XCTAssertNotNil(defaults.data(forKey: Notifier.stateKey))
            let answer = Gate()
            await client.end(read, answering: answer)
            switch read {
            case .tasks: store.showTasks(TaskQuery())
            case .tokens: store.requestTokenUse()
            case .people: store.showPeople(.week)
            default: store.opened()
            }
            for _ in 0..<400 where await !client.asked { try await Task.sleep(for: .milliseconds(5)) }
            store.stop()
            await answer.release()
            for _ in 0..<400 where !store.unpaired { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertTrue(store.unpaired, "\(read)")
            XCTAssertNil(store.summary.value, "\(read)")
            XCTAssertNil(store.counts.value, "\(read)")
            XCTAssertNil(store.questions.value, "\(read)")
            XCTAssertNil(defaults.data(forKey: Notifier.stateKey), "\(read)")
        }
    }

    func testAStoppedReadOfAFormerPairingSaysNothingOfTheNewOne() async throws {
        for read in [Pairing.Read.tasks, .tokens, .people] {
            let client = Pairing()
            let store = store(client)
            defer { store.stop() }
            await store.refreshAll()
            let answer = Gate()
            await client.end(read, answering: answer)
            switch read {
            case .tasks: store.showTasks(TaskQuery())
            case .tokens: store.requestTokenUse()
            default: store.showPeople(.week)
            }
            for _ in 0..<400 where await !client.asked { try await Task.sleep(for: .milliseconds(5)) }
            store.hideTasks()
            store.hidePeople()
            await client.pairAnew()
            await store.refreshAll()
            await answer.release()
            try await Task.sleep(for: .milliseconds(50))
            XCTAssertFalse(store.unpaired, "\(read)")
            XCTAssertEqual(store.questions.value?.rows.first?.taskId, "second", "\(read)")
        }
    }

    /// The first check fails, so the read of the page begins while no agent is known.
    func testAStoppedReadFromBeforeTheFirstAgentSaysNothingOfIt() async throws {
        for read in [Pairing.Read.tasks, .people] {
            let client = Pairing()
            let defaults = isolatedDefaults()
            let store = MenuBarStore(defaults: defaults, client: client, locate: { true }, center: CenterSpy())
            defer { store.stop() }
            await client.fail(true)
            await store.refreshAll()
            XCTAssertTrue(store.offline)
            let answer = Gate()
            await client.end(read, answering: answer)
            if read == .tasks { store.showTasks(TaskQuery()) } else { store.showPeople(.week) }
            for _ in 0..<400 where await !client.asked { try await Task.sleep(for: .milliseconds(5)) }
            store.hideTasks()
            store.hidePeople()
            await client.fail(false)
            await client.pairAnew()
            await store.refreshAll()
            await answer.release()
            try await Task.sleep(for: .milliseconds(50))
            XCTAssertFalse(store.unpaired, "\(read)")
            XCTAssertEqual(store.summary.value?.free, 40, "\(read)")
            XCTAssertEqual(store.questions.value?.rows.first?.taskId, "second", "\(read)")
            XCTAssertNotNil(defaults.data(forKey: Notifier.stateKey), "\(read)")
        }
    }

    /// The first check fails and the open page is read with "Reload" all the same. Then the app is paired anew and the
    /// next check names its first agent, while the page rests, while it is read on, or after it was asked to read on.
    func testTheFirstAgentDropsWhatAnOpenPageReadBeforeIt() async throws {
        enum Moment: CaseIterable { case resting, reading, waiting }
        for page in [Pairing.Read.tasks, .people] {
            for moment in Moment.allCases {
                let name = "\(page), \(moment)"
                let client = Pairing()
                let store = store(client)
                defer { store.stop() }
                func shown() -> [String?] {
                    page == .tasks ? store.tasks.value?.flatMap { $0.rows.map(\.taskId) } ?? []
                                   : store.people.value.map { [$0.names.members["a"]] } ?? []
                }
                func readOn() { if page == .tasks { store.moreTasks("a") } else { store.showPeople(.week) } }
                await client.fail(true)
                await store.refreshAll()
                XCTAssertTrue(store.offline, name)
                if page == .tasks { store.showTasks(TaskQuery()) } else { store.showPeople(.week) }
                for _ in 0..<400 where shown().isEmpty { try await Task.sleep(for: .milliseconds(5)) }
                XCTAssertEqual(shown(), ["first"], name)

                let answer = Gate(), check = Gate()
                if moment == .reading {
                    await client.end(page, answering: answer)
                    readOn()
                    for _ in 0..<400 where await !client.asked { try await Task.sleep(for: .milliseconds(5)) }
                }
                await client.fail(false)
                await client.pairAnew()
                await client.hold(check)
                store.opened()
                if moment == .waiting { readOn() }
                await check.release()
                for _ in 0..<400 where shown() != ["second"] { try await Task.sleep(for: .milliseconds(5)) }
                await answer.release()
                try await Task.sleep(for: .milliseconds(50))
                XCTAssertEqual(shown(), ["second"], name)
                XCTAssertFalse(store.tasks.failed, name)
                XCTAssertNil(store.people.error, name)
                XCTAssertFalse(store.unpaired, name)
                XCTAssertEqual(store.summary.value?.free, 40, name)
            }
        }
    }

    /// The page waits for the first check and is then read with the agent it named, so what it says of it counts.
    func testAPageThatWaitedForTheFirstAgentSaysThatItsPairingEnded() async throws {
        for read in [Pairing.Read.tasks, .people] {
            let client = Pairing()
            let store = store(client)
            defer { store.stop() }
            let check = Gate(), answer = Gate(), open = Gate()
            await open.release()
            await client.hold(check)
            await client.end(read, holdingCounts: open, answering: answer)
            store.opened()
            if read == .tasks { store.showTasks(TaskQuery()) } else { store.showPeople(.week) }
            await check.release()
            for _ in 0..<400 where store.questions.value == nil { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertFalse(store.unpaired, "\(read)")
            await answer.release()
            for _ in 0..<400 where !store.unpaired { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertTrue(store.unpaired, "\(read)")
            XCTAssertNil(store.summary.value, "\(read)")
        }
    }

    /// The jobs of the pages are ended before they began.
    func testAStopBeforeAPageIsReadStartsNone() async throws {
        let client = Numbered()
        let store = store(client)
        await store.refreshAll()
        store.showPeople(.week)
        store.requestTokenUse()
        store.showTasks(TaskQuery())
        XCTAssertNotNil(store.tokenJob)
        store.stop()
        try await Task.sleep(for: .milliseconds(50))
        let started = await [client.pages, client.charts]
        XCTAssertEqual(started, [0, 0])
    }

    /// After a restart only the notifier knows the former pairing. A stop during or after the check that names another
    /// one leaves nothing of it, and neither does the failed refresh that follows.
    func testAStoppedRefreshAfterARestartForgetsTheFormerPairing() async throws {
        for during in [true, false] {
            let defaults = isolatedDefaults()
            func start(_ client: Numbered) -> MenuBarStore {
                MenuBarStore(defaults: defaults, client: client, locate: { true }, center: CenterSpy())
            }
            let before = start(Numbered())
            await before.refreshAll()
            before.stop()
            XCTAssertNotNil(defaults.data(forKey: Notifier.stateKey))

            let client = Numbered()
            let store = start(client)
            let check = Gate(), again = Gate()
            await client.pair("second", answering: check, turns: [.init(read: .summary, gate: again)])
            let refresh = Task { await store.refreshAll() }
            try await client.began(1)
            if during { store.stop() }
            await check.release()
            if !during {
                try await client.began(2)
                store.stop()
            }
            await again.release()
            await refresh.value
            XCTAssertNil(defaults.data(forKey: Notifier.stateKey), "\(during)")
            await client.pair(nil, answering: check)
            await store.refreshAll()
            XCTAssertTrue(store.offline, "\(during)")
            XCTAssertNil(store.summary.value, "\(during)")
            XCTAssertNil(defaults.data(forKey: Notifier.stateKey), "\(during)")
        }
    }

    /// The window opens with a refresh, as a click in the menu does it. Without an answer of the check its page is not
    /// read and says so, until the person asks again.
    func testAPageThatOpensDuringTheCheckWaitsForIt() async throws {
        enum Answer: CaseIterable { case same, another, failed, stopped }
        for page in [WindowPage.subscriptions, .tasks] {
            for answer in Answer.allCases {
                let name = "\(page), \(answer)"
                let client = Numbered()
                let store = store(client)
                defer { store.stop() }
                await store.refreshAll()
                let check = Gate()
                let agent: String? = switch answer {
                case .same, .stopped: "first"
                case .another: "second"
                case .failed: nil
                }
                await client.pair(agent, answering: check)
                store.opened()
                let state = WindowState(store: store, page: page)
                state.load()
                try await client.began(2)
                var started = await [client.pages, client.charts]
                XCTAssertEqual(started, [0, 0], name)
                if answer == .stopped { store.stop() }
                await check.release()
                let read = answer == .same || answer == .another
                let chart = page == .subscriptions ? 1 : 0
                func shown() -> Bool {
                    page == .tasks ? store.tasks.value != nil : store.people.value != nil && store.tokenUse.value != nil
                }
                func failed() -> Bool {
                    page == .tasks ? store.tasks.failed : store.people.error == .timeout && store.tokenUse.failed
                }
                for _ in 0..<400 where !(read ? shown() : answer == .stopped || failed()) {
                    try await Task.sleep(for: .milliseconds(5))
                }
                try await Task.sleep(for: .milliseconds(50))
                started = await [client.pages, client.charts]
                XCTAssertEqual(started, read ? [1, chart] : [0, 0], name)
                XCTAssertEqual(shown(), read, name)
                XCTAssertEqual(failed(), answer == .failed, name)
                guard answer == .failed else { continue }
                state.load()
                for _ in 0..<400 where !shown() { try await Task.sleep(for: .milliseconds(5)) }
                XCTAssertTrue(shown(), name)
                XCTAssertFalse(failed(), name)
            }
        }
    }

    func testAStoppedRefreshStillHearsFromItsCheckThatThePairingEnded() async throws {
        let client = Numbered()
        let store = store(client)
        await store.refreshAll()
        let check = Gate()
        await client.pair(nil, answering: check, failing: .unpaired)
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        store.stop()
        await check.release()
        await refresh.value
        XCTAssertTrue(store.unpaired)
        XCTAssertNil(store.summary.value)
        XCTAssertNil(store.counts.value)
        try await client.began(2)
    }

    func testAnOpenPageIsReadOnlyAfterTheCheckOfThePairing() async throws {
        let client = Numbered()
        let store = store(client)
        defer { store.stop() }
        func read(_ pages: Int) async throws {
            for _ in 0..<400 where await client.pages < pages { try await Task.sleep(for: .milliseconds(5)) }
            for _ in 0..<400 where store.people.value == nil || store.tasks.value == nil {
                try await Task.sleep(for: .milliseconds(5))
            }
            let count = await client.pages
            XCTAssertEqual(count, pages)
        }
        await store.refreshAll()
        store.showPeople(.week)
        store.showTasks(TaskQuery())
        try await read(2)
        let check = Gate()
        await client.pair("first", answering: check)
        let refresh = Task { await store.refreshAll() }
        try await client.began(2)
        try await read(2)
        await check.release()
        await refresh.value
        try await read(4)
    }

    /// Without a pairing to compare with, an answer from before the check could belong to a former one.
    func testTheFirstReadsStartBesideTheCheckOnlyWithARememberedPairing() async throws {
        let defaults = isolatedDefaults()
        for (agent, early, shown) in [("first", 0, 1), ("first", 1, 1), ("second", 1, 2)] {
            let check = Gate()
            let client = Numbered(agent: agent, check: check)
            let store = MenuBarStore(defaults: defaults, client: client, locate: { true }, center: CenterSpy())
            let refresh = Task { await store.refreshAll() }
            try await Task.sleep(for: .milliseconds(50))
            try await client.began(early)
            XCTAssertNil(store.summary.value)
            XCTAssertNil(store.counts.value)
            await check.release()
            await refresh.value
            XCTAssertEqual(store.summary.value?.free, Double(shown))
            XCTAssertEqual(store.counts.value?.questions, shown)
            store.stop()
        }
    }

    func testTokensAreReadWithEveryRefreshOfTheirPageAndAFailureMarksTheLastAnswer() async {
        var date = Date(timeIntervalSince1970: 0)
        let stub = Stub()
        let store = store(stub, now: { date })
        let state = WindowState(store: store)
        defer { store.stop() }
        func calls() async -> Int {
            await store.tokenJob?.value
            return await stub.tokenCalls
        }
        func refresh() async -> Int {
            await store.refreshAll()
            return await calls()
        }
        state.navigate(.tasks)
        var count = await refresh()
        XCTAssertEqual(count, 0, "no page, no read")
        state.navigate(.subscriptions)
        count = await calls()
        XCTAssertEqual(count, 1)
        XCTAssertEqual(store.tokenUse.fetchedAt, date)
        date = date.addingTimeInterval(1)
        count = await refresh()
        XCTAssertEqual(count, 2, "no answer of a read before serves")
        XCTAssertTrue(store.tokenUse.failed)
        XCTAssertEqual(store.tokenUse.value?.tokens["one"], [34])
        XCTAssertEqual(store.tokenUse.fetchedAt, Date(timeIntervalSince1970: 0))
        XCTAssertEqual(store.readAt, date)
        XCTAssertFalse(store.offline)
        XCTAssertFalse(store.unpaired)
        state.navigate(.settings)
        XCTAssertNil(store.tokenUse.value, "a page that is gone leaves nothing behind")
        count = await refresh()
        XCTAssertEqual(count, 2)
        state.navigate(.subscriptions)
        count = await calls()
        XCTAssertEqual(count, 3)
    }

    /// The days of the chart are those of the hub. An older hub names none, and the app takes none of its own.
    func testWithoutTheDaysOfTheHubNoTokensAreRead() async {
        struct Older: AgentReading {
            func fetchSummary() -> Summary { Summary(free: 40) }
            func fetchCounts() -> TaskCounts { TaskCounts(mine: [:], all: [:]) }
            func fetchTokenUse(_ days: Overview.Tokens) throws -> TokenUse {
                XCTFail("read without a day of the hub")
                throw ReadError.badResponse
            }
        }
        let store = store(Older())
        defer { store.stop() }
        let state = WindowState(store: store)
        state.load()
        await store.refreshAll()
        XCTAssertNil(store.tokenJob)
        XCTAssertNil(store.tokenUse.value)
        XCTAssertFalse(store.offline)
    }

    func testTheQuestionsAreThoseOfTheLastReadAndAFailureSaysSo() async {
        let client = Stub()
        let store = store(client)
        defer { store.stop() }
        await store.refreshAll()
        XCTAssertEqual(OverviewModel(store: store).questions.map(\.title), ["Old"])
        await client.fail(questions: true)
        await store.refreshAll()
        XCTAssertEqual(OverviewModel(store: store).listStatus, "The tasks could not be loaded.")
        XCTAssertTrue(OverviewModel(store: store).retry)
        XCTAssertFalse(store.offline)
        await client.fail(questions: false)
        await client.clearQuestions()
        await store.refreshAll()
        XCTAssertTrue(OverviewModel(store: store).questions.isEmpty)
        XCTAssertEqual(OverviewModel(store: store).listStatus, "No question or approval waits.")
        XCTAssertFalse(OverviewModel(store: store).retry)
    }

    func testEveryOpeningReadsAgain() async throws {
        let stub = Stub()
        let store = store(stub)
        defer { store.stop() }
        await store.refreshAll()
        store.opened()
        for _ in 0..<200 where await stub.summaries < 2 { try await Task.sleep(for: .milliseconds(5)) }
        let summaries = await stub.summaries
        XCTAssertEqual(summaries, 2)
    }

    func testInstallAfterLaunchIsFoundOnOpeningAndRefresh() async throws {
        for opening in [true, false] {
            var installed = false
            let store = MenuBarStore(defaults: isolatedDefaults(), client: Stub(), locate: { installed })
            defer { store.stop() }
            XCTAssertFalse(store.available)
            XCTAssertTrue(store.unpaired)
            installed = true
            if opening { store.opened() } else { await store.refreshAll() }
            XCTAssertTrue(store.available)
            for _ in 0..<200 where store.unpaired { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertFalse(store.unpaired)
            XCTAssertNotNil(store.readAt)
            installed = false
            await store.refreshAll()
            XCTAssertFalse(store.available)
            XCTAssertTrue(store.unpaired)
            XCTAssertNil(store.summary.value)
        }
    }

    func testMissingPairingIsShownAsSuch() async {
        let store = store(Unpaired())
        defer { store.stop() }
        await store.refreshAll()
        XCTAssertTrue(store.unpaired)
        XCTAssertNil(store.status.free)
        XCTAssertNil(store.status.badge)
    }

    func testNothingOfAnEndedPairingStaysWhicheverReadFindsItEnded() async throws {
        for read in Pairing.Read.allCases {
            for late in [false, true] where !late || read == .summary {
                var date = Date(timeIntervalSince1970: 0)
                let client = Pairing()
                let defaults = isolatedDefaults()
                let store = MenuBarStore(defaults: defaults, client: client, locate: { true }, now: { date },
                                         center: CenterSpy())
                defer { store.stop() }
                func until(_ ready: () -> Bool) async throws {
                    for _ in 0..<400 where !ready() { try await Task.sleep(for: .milliseconds(5)) }
                    XCTAssertTrue(ready(), "\(read)")
                }
                await store.refreshAll()
                store.showTasks(TaskQuery(scope: .all, situation: .person))
                store.showPeople(.week)
                store.requestTokenUse()
                try await until { store.tokenUse.value != nil && store.people.value != nil && store.tasks.value != nil }
                XCTAssertEqual(store.questions.value?.rows.count, 1)
                XCTAssertNotNil(defaults.data(forKey: Notifier.stateKey))

                let gate = late ? Gate() : nil
                await client.end(read, holdingCounts: gate)
                date = date.addingTimeInterval(1800)
                let refresh = Task { await store.refreshAll() }
                try await until { store.unpaired }
                await gate?.release()
                await refresh.value
                XCTAssertTrue(store.unpaired, "\(read)")
                XCTAssertNil(store.questions.value, "\(read)")
                XCTAssertNil(store.tasks.value, "\(read)")
                XCTAssertNil(store.people.value, "\(read)")
                XCTAssertNil(store.summary.value, "\(read)")
                XCTAssertNil(store.counts.value, "\(read)")
                XCTAssertNil(store.tokenUse.value, "\(read)")
                XCTAssertNil(defaults.data(forKey: Notifier.stateKey), "\(read)")
            }
        }
    }

    func testAPairingReplacedBetweenTwoReadsIsNoticedWithoutAnyError() async throws {
        let client = Pairing()
        let center = CenterSpy()
        let store = MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true }, center: center)
        defer { store.stop() }
        func until(_ ready: () -> Bool) async throws {
            for _ in 0..<400 where !ready() { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertTrue(ready())
        }
        await store.refreshAll()
        XCTAssertEqual(store.questions.value?.rows.first?.taskId, "first")

        await client.fail(true)
        await store.refreshAll()
        XCTAssertTrue(store.offline)
        XCTAssertEqual(store.summary.value?.free, 40, "without an answer nothing is known of another pairing")
        await client.fail(false)
        await store.refreshAll()
        XCTAssertFalse(store.offline)
        store.showPeople(.week)
        store.requestTokenUse()
        store.showTasks(TaskQuery())
        try await until { store.tokenUse.value != nil && store.people.value != nil && store.tasks.value != nil }
        store.hidePeople()
        store.hideTasks()

        await client.pairAnew()
        await store.refreshAll()
        XCTAssertFalse(store.unpaired)
        XCTAssertNil(store.tasks.value)
        XCTAssertNil(store.people.value)
        XCTAssertNil(store.tokenUse.value)
        XCTAssertEqual(store.summary.value?.free, 40)
        XCTAssertEqual(store.questions.value?.rows.first?.taskId, "second")
        XCTAssertTrue(center.notices.isEmpty, "the questions of another person are no news")
    }

    func testSummaryAndBothCountersCanStartBeforeAnyResponse() async throws {
        let started = expectation(description: "Summary and two counters entered the injected runner")
        started.expectedFulfillmentCount = 3
        let gate = Gate()
        let client = AgentClient(run: { arguments in
            switch arguments {
            case ["api", "GET", "/v1/me/subscriptions/summary"], ["api", "GET", "/v1/me/tasks/counts?mine=1"],
                 ["api", "GET", "/v1/me/tasks/counts"]:
                started.fulfill()
                await gate.wait()
            case ["api", "GET", "/v1/agent/me"]:
                return TaskFixture.json(["ok": true, "answer": ["agent_id": "agent"]])
            default: return TaskFixture.orgs([])
            }
            if arguments[2].hasSuffix("summary") { return summaryAnswer }
            return Data(#"{"ok":true,"answer":{"by_situation":{"answer":0,"working":\#(arguments[2].hasSuffix("mine=1") ? 2 : 8)}}}"#.utf8)
        })
        let store = store(client)
        defer { store.stop() }
        let job = Task { await store.refreshAll() }
        await fulfillment(of: [started], timeout: 5)
        await gate.release()
        await job.value
        XCTAssertEqual(store.summary.value?.free, 48.1)
        XCTAssertEqual(store.counts.value?.count(.all, .working), 8)
        XCTAssertEqual(store.counts.value?.count(.mine, .working), 2)
    }

    func testIndependentFailureRetainsValueAndOriginalSuccessTime() async throws {
        let stub = Stub()
        let store = store(stub)
        defer { store.stop() }
        await store.refreshAll()
        let first = try XCTUnwrap(store.summary.fetchedAt)
        await stub.fail(summary: true, counts: false)
        await store.refreshAll()
        XCTAssertEqual(store.summary.value?.free, 1)
        XCTAssertTrue(store.summary.failed)
        XCTAssertTrue(store.offline)
        XCTAssertEqual(store.summary.fetchedAt, first)
        XCTAssertEqual(store.counts.value?.questions, 2)
        let second = try XCTUnwrap(store.counts.fetchedAt)
        await stub.fail(summary: false, counts: true)
        await store.refreshAll()
        XCTAssertEqual(store.counts.value?.questions, 2)
        XCTAssertTrue(store.counts.failed)
        XCTAssertEqual(store.counts.fetchedAt, second)
        XCTAssertFalse(store.summary.failed)
        XCTAssertEqual(store.summary.value?.free, 3)
        XCTAssertTrue(store.needsRefresh(at: second.addingTimeInterval(601)))
        XCTAssertFalse(store.needsRefresh(at: second.addingTimeInterval(600)))
    }

    func testInitialFailureHasNoTimeOrInventedValuesAndRecovers() async {
        let stub = Stub()
        await stub.fail(summary: true, counts: true)
        let store = store(stub)
        defer { store.stop() }
        await store.refreshAll()
        XCTAssertTrue(store.summary.failed && store.counts.failed)
        XCTAssertNil(store.readAt)
        XCTAssertNil(store.summary.value)
        XCTAssertNil(store.counts.value)
        await stub.fail(summary: false, counts: false)
        await store.refreshAll()
        XCTAssertFalse(store.offline)
        XCTAssertEqual(store.summary.value?.free, 2)
        XCTAssertEqual(store.counts.value?.questions, 2)
    }

    func testDuplicateRefreshDoesNotStartAnotherPair() async {
        let stub = Stub()
        await stub.block()
        let store = store(stub)
        defer { store.stop() }
        let first = Task { await store.refreshAll() }
        await stub.waitUntilBlocked()
        await store.refreshAll()
        await stub.release()
        await first.value
        let calls = await [stub.summaries, stub.counters]
        XCTAssertEqual(calls, [1, 1])
    }

    func testStartReadsOnceAndWakingReadsAgainOnlyAfterTheInterval() async throws {
        var date = Date(timeIntervalSince1970: 0)
        let stub = Stub()
        let store = store(stub, now: { date })
        defer { store.stop() }
        store.woke()
        store.start()
        store.start()
        for _ in 0..<200 where store.readAt == nil { try await Task.sleep(for: .milliseconds(5)) }
        store.woke()
        date = date.addingTimeInterval(601)
        store.woke()
        for _ in 0..<200 where store.readAt != date { try await Task.sleep(for: .milliseconds(5)) }
        let summaries = await stub.summaries
        XCTAssertEqual(summaries, 2)
        XCTAssertEqual(store.failures, 0)
    }

    func testMissingToolAndDemoNeverCallTheClient() async {
        let stub = Stub()
        let absent = MenuBarStore(defaults: isolatedDefaults(), client: stub, locate: { false })
        absent.start()
        await absent.refreshAll()
        for state in DemoState.allCases {
            let store = MenuBarStore(defaults: isolatedDefaults(), client: stub, locate: { false }, demo: state)
            store.start()
            store.opened()
            await store.refreshAll()
            XCTAssertEqual(store.offline, state == .offline)
            XCTAssertEqual(store.unpaired, state == .unpaired)
            XCTAssertEqual(store.summary.value == nil, state == .unpaired)
            XCTAssertEqual(store.summary.value?.overview?.urgency.paused ?? [], state == .low ? ["low"] : [])
        }
        let calls = await [stub.summaries, stub.counters, stub.tokenCalls]
        XCTAssertEqual(calls, [0, 0, 0])
    }

    func testIntervalAndDelayAfterFailures() async {
        XCTAssertEqual((0...7).map { MenuBarStore.delay(failures: $0) }, [600, 60, 120, 240, 480, 600, 600, 600])
        let defaults = isolatedDefaults()
        let store = MenuBarStore(defaults: defaults, locate: { false }, demo: .live)
        XCTAssertEqual(store.pollingMinutes, 10)
        for minutes in [5, 10, 30, 7] {
            store.setPollingMinutes(minutes)
            let expected = minutes == 7 ? 30 : minutes
            let restored = MenuBarStore(defaults: defaults, locate: { false }, demo: .live)
            XCTAssertEqual(restored.pollingMinutes, expected)
            let date = restored.readAt ?? .distantPast
            XCTAssertFalse(restored.needsRefresh(at: date.addingTimeInterval(Double(expected * 60))))
            XCTAssertTrue(restored.needsRefresh(at: date.addingTimeInterval(Double(expected * 60 + 1))))
        }
    }
}
