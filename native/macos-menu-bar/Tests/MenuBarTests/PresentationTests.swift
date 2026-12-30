import XCTest
@testable import MenuBar

@MainActor
final class PresentationTests: XCTestCase {
    override func setUp() async throws { read(as: .en) }

    private func sample(_ state: DemoState = .big) -> MenuBarStore {
        MenuBarStore(defaults: isolatedDefaults(), locate: { false }, demo: state)
    }

    func testStatusShowsTheFigureOfTheHubAndACappedCount() async {
        let initial = StatusModel(free: nil, questions: nil, offline: false)
        XCTAssertEqual(initial.text, "DFX")
        XCTAssertNil(initial.badge)
        XCTAssertEqual(initial.label, "DFX Agent")
        XCTAssertNil(StatusModel(free: 0, questions: 0, offline: false).badge)
        XCTAssertEqual(StatusModel(free: 48.1, questions: 4, offline: false).label,
                       "DFX Agent, 48.1% free, Waiting for you: 4")
        XCTAssertEqual(StatusModel(free: 101, questions: nil, offline: false).text, "DFX")
        XCTAssertEqual(StatusModel(free: 100, questions: 120, offline: false).badge, "99+")
        read(as: .de)
        XCTAssertEqual(StatusModel(free: 48.1, questions: 4, offline: false).text, "48,1\u{00A0}% frei")
    }

    func testOverviewInEveryDemoState() async {
        for state in DemoState.allCases {
            let store = sample(state)
            let model = OverviewModel(store: store)
            XCTAssertEqual(model.unpaired, state == .unpaired)
            guard state != .unpaired else {
                XCTAssertEqual(model.readAt, "Not paired")
                XCTAssertEqual(model.free, "—")
                continue
            }
            XCTAssertEqual(model.providers.map(\.name), Kinds.shared.kinds.map(\.name))
            XCTAssertEqual(model.questions.count, 3)
            XCTAssertEqual(model.questions.map(\.id),
                           TaskOrder.urgency.sorted(store.lists[.questions]?.rows ?? []).prefix(3).map(\.taskId))
            XCTAssertEqual(model.count, state == .big ? "99+" : "4")
            XCTAssertEqual(model.showAll, state == .big ? "Show all 120" : "Show all 4")
            XCTAssertEqual(model.rows.map(\.situation), [.stuck, .person, .working])
            XCTAssertEqual(model.offline, state == .offline)
            XCTAssertEqual(model.readAt.hasPrefix("Offline · As of "), state == .offline)
            XCTAssertEqual(model.runsAgain != nil, state == .low)
            XCTAssertNil(model.listStatus)
            switch state {
            case .low: XCTAssertEqual(model.status, "Paused by urgency: Low")
            case .offline: XCTAssertEqual(model.status, "Paused by urgency: Unknown")
            default: XCTAssertEqual(model.status, "No urgency is paused")
            }
        }
    }

    func testOverviewShowsAtMostTenProvidersAndAnUnknownOneByItsID() async {
        struct Many: AgentReading {
            func fetchSummary() -> Summary {
                Summary(free: 5, groups: (0..<12).map { ProviderGroup("provider-\($0)", free: nil) })
            }
            func fetchCounts() throws -> TaskCounts { throw ReadError.timeout }
            func fetchList(scope: TaskScope, situation: TaskSituation, search: String) throws -> TaskList {
                throw ReadError.timeout
            }
        }
        let store = MenuBarStore(defaults: isolatedDefaults(), client: Many(), locate: { true })
        defer { store.stop() }
        XCTAssertEqual(OverviewModel(store: store).listStatus, "Loading…")
        await store.refreshAll()
        let model = OverviewModel(store: store)
        XCTAssertEqual(model.providers.count, 10)
        XCTAssertEqual(model.providers.first?.name, "provider-0")
        XCTAssertEqual(model.providers.first?.text, "—")
        XCTAssertEqual(model.urgencies, .unknown)
        XCTAssertEqual(model.listStatus, "The tasks could not be loaded.")
        XCTAssertTrue(model.retry)
        XCTAssertEqual(model.count, "—")
    }

    func testConnectionAndReadTime() async {
        XCTAssertEqual(WindowState(store: sample()).connection, "Paired through agent-platform")
        let offline = WindowState(store: sample(.offline))
        XCTAssertEqual(offline.connection, offline.readAt)
        XCTAssertTrue(offline.readAt.hasPrefix("Offline"))
        XCTAssertEqual(WindowState(store: sample(.unpaired)).connection, "Not paired")
    }

    func testDemoShowsEveryStateOfTheHeadCardAndOfThePeople() async {
        func models(_ state: DemoState) -> (HeadModel, PeopleModel) {
            let store = sample(state)
            return (HeadModel(store.summary, now: store.summary.fetchedAt ?? Date()),
                    PeopleModel(store.people[.fiveHour], period: .fiveHour))
        }
        let (live, several) = models(.live)
        XCTAssertEqual(live.figure, Figure("35.9"))
        XCTAssertEqual(live.usable, "82 of 84 subscriptions usable")
        XCTAssertEqual(live.releases.count, 5)
        XCTAssertEqual(live.releases.first?.share, 36.7)
        XCTAssertEqual(live.tiles.map(\.name), Kinds.shared.kinds.map(\.name))
        XCTAssertNil(live.asking)
        XCTAssertEqual(models(.big).0.asking, "action needed: 2")
        XCTAssertEqual(several.rows.count, 6)
        XCTAssertEqual(several.rows.map(\.name).prefix(5),
                       ["Person A", "you", "Person C", "Name not known yet", "Agent of Person B"])
        XCTAssertNil(several.showAll)
        XCTAssertEqual(models(.big).1.showAll, "Show all 37")
        XCTAssertEqual(models(.low).1.rows.map(\.percent), ["100%"])
        let (quiet, nobody) = models(.quiet)
        XCTAssertTrue(quiet.releases.isEmpty)
        XCTAssertEqual(quiet.message, "No release in the next 7 days.")
        XCTAssertEqual(nobody.message, "Nobody used a subscription in this period.")
        let (offline, failed) = models(.offline)
        XCTAssertEqual(offline.figure, live.figure)
        XCTAssertTrue(offline.offline)
        XCTAssertTrue(failed.retry)
    }

    func testTheProviderSwitchChangesTheTokensAndNeverTheDistribution() async throws {
        for name in DemoState.allCases where name != .unpaired {
            let state = WindowState(store: sample(name))
            let summary = try XCTUnwrap(state.store.summary.value)
            let all = SubscriptionsModel(state)
            XCTAssertEqual(all.tokens.shown, summary.groups.map(\.provider))
            XCTAssertEqual(all.histogram.columns.reduce(0, +), summary.subscriptions.compactMap { $0 }.count)
            XCTAssertTrue(all.tokens.line.hasSuffix(" per day on average"))
            XCTAssertNil(all.tokens.note)
            for provider in all.tokens.providers {
                state.provider = provider
                let one = SubscriptionsModel(state)
                XCTAssertEqual(Set(one.tokens.hours.map(\.provider)), [provider])
                XCTAssertNotEqual(one.tokens.line, all.tokens.line)
                XCTAssertEqual(one.histogram, all.histogram)
            }
        }
    }

    func testPagesFollowTheFilteredOrder() async throws {
        let store = sample()
        let state = WindowState(store: store, page: .tasks, scope: .all, situation: .working)
        let rows = try XCTUnwrap(store.lists[state.filters.key]?.rows)
        XCTAssertEqual(state.tasks.rows.count, 20)
        XCTAssertEqual(state.tasks.loaded, "200 of 900 tasks loaded")
        XCTAssertEqual(state.tasks.shown, "20 of 200")
        state.taskPage.more()
        XCTAssertEqual(state.tasks.rows.count, 40)
        for order in TaskOrder.allCases {
            state.filters.order = order
            for urgency in ["high", "urgent", "normal", "low", ""] {
                state.filters.urgency = urgency
                let expected = order.sorted(rows.filter { urgency.isEmpty || $0.urgency == urgency })
                XCTAssertEqual(state.tasks.rows.map(\.id), expected.prefix(20).map(\.taskId))
                for _ in 0..<12 { state.taskPage.more() }
                XCTAssertEqual(state.tasks.rows.map(\.id), expected.map(\.taskId))
                XCTAssertFalse(state.tasks.more)
            }
        }
        state.filters.urgency = "low"
        XCTAssertEqual(state.tasks.message, "No task matches the filters.")
        state.filters.urgency = ""
        state.filters.scope = .mine
        XCTAssertEqual(state.tasks.rows.count, 20)
        XCTAssertNil(state.tasks.loaded)
        state.filters.situation = .answer
        XCTAssertEqual(state.tasks.segments.first, "Waiting for an answer 120")
    }

    func testRowNamesItsUrgencyAndFailure() async {
        let row = TaskRow(taskId: "a", orgId: nil, title: "", urgency: "high", state: "failed")
        let model = TasksModel.Row(row, now: Date())
        XCTAssertEqual(model.details, "High, Failed")
        XCTAssertEqual(model.title, "Task without a readable title")
        XCTAssertEqual(model.age, "—")
        XCTAssertNil(model.url)
        XCTAssertEqual(TasksModel.Row(TaskRow(taskId: "a", orgId: nil, urgency: "normal"), now: Date()).details, "")
    }

    func testEmptyListNamesItsSituation() async {
        let list = TaskList(rows: [], total: 0, fetchedAt: Date())
        let messages = TaskSituation.allCases.map {
            TasksModel(filters: TaskFilters(situation: $0), page: TaskPage(), base: list, result: nil, counts: nil).message
        }
        XCTAssertEqual(messages, ["No question or approval waits.", "No task waits for a person.",
                                  "No agent is running.", "Nothing is stuck."])
        let failed = TasksModel(filters: TaskFilters(), page: TaskPage(), base: TaskList(failed: true), result: nil,
                                counts: nil)
        XCTAssertTrue(failed.retry)
        XCTAssertEqual(failed.message, "The tasks could not be loaded.")
    }

    func testOnlyIncompleteListsUseTheSearchOfTheHubAndLateResultsStayHidden() async throws {
        let questions = try XCTUnwrap(sample().lists[.questions])
        var filters = TaskFilters(text: "Example task 12")
        func model(_ list: TaskList, result: TaskList? = nil) -> TasksModel {
            TasksModel(filters: filters, page: TaskPage(), base: list, result: result, counts: nil)
        }
        XCTAssertEqual(model(questions).rows.count, 2)
        XCTAssertFalse(model(questions).remote)
        XCTAssertNil(model(questions).loaded)
        var partial = questions
        partial.total = 900
        let late = TaskList(rows: questions.rows, total: 120, query: "Example task 12")
        XCTAssertEqual(model(partial, result: late).rows.count, 20)
        filters.text = "new text"
        XCTAssertTrue(model(partial, result: late).remote)
        XCTAssertTrue(model(partial, result: late).rows.isEmpty)
        XCTAssertEqual(model(partial, result: late).message, "Loading…")
        filters.text = "  E  "
        XCTAssertFalse(model(partial).remote)
        XCTAssertEqual(model(partial).rows.count, 20)
        partial.total = nil
        XCTAssertNil(model(partial).loaded)
    }

    func testDelayedDemoSearchReachesBeyondTheFirstTwoHundredForTheCurrentTextOnly() async throws {
        let store = sample()
        let state = WindowState(store: store, page: .tasks, scope: .all, situation: .working)
        state.load()
        state.filters.text = "task 812"
        XCTAssertTrue(state.tasks.remote)
        XCTAssertTrue(state.tasks.rows.isEmpty)
        state.filters.text = "task 822"
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertTrue(state.tasks.rows.isEmpty)
        for _ in 0..<300 where state.tasks.rows.isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(state.tasks.rows.map(\.title), ["Example task 822"])
        XCTAssertNil(state.tasks.loaded)
        state.filters.text = ""
        XCTAssertTrue(store.searches.isEmpty)
        state.navigate(.subscriptions)
        XCTAssertEqual(state.page, .subscriptions)
    }
}
