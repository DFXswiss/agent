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

    func testDemoShowsEveryStateOfTheAvailabilityAndOfThePeople() async {
        func models(_ state: DemoState) -> (AvailabilityModel, PeopleModel) {
            let store = sample(state)
            return (AvailabilityModel(store.summary, now: store.summary.fetchedAt ?? Date()),
                    PeopleModel(store.people[.fiveHour], period: .fiveHour))
        }
        let (live, several) = models(.live)
        XCTAssertEqual(live.free, "35.9% free")
        XCTAssertEqual(live.releases.count, 5)
        XCTAssertEqual(live.releases.first?.free, "36.7% free")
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
        XCTAssertEqual(offline.free, live.free)
        XCTAssertTrue(failed.retry)
    }

    func testChartNamesTheTokensOfItsHourPerProvider() async throws {
        let model = SubscriptionsModel(store: sample(.live), provider: nil)
        let last = try XCTUnwrap(model.hours.last?.hour)
        let use = try XCTUnwrap(model.use(at: last.addingTimeInterval(1800)))
        XCTAssertEqual(use.hour, last)
        XCTAssertEqual(use.lines.count, model.providers.count)
        XCTAssertTrue(use.lines.first?.hasPrefix(Kinds.shared.kinds[0].name + ": ") == true)
        XCTAssertNil(model.use(at: last.addingTimeInterval(3600)))
        let one = SubscriptionsModel(store: sample(.live), provider: model.providers.last)
        XCTAssertEqual(one.providers, model.providers, "a colour belongs to the place among all providers")
        XCTAssertEqual(Set(one.hours.map(\.provider)), Set(model.providers.suffix(1)))
    }

    func testSubscriptionsOfOneProviderAndOfAll() async throws {
        for state in DemoState.allCases where state != .unpaired {
            let store = sample(state)
            let summary = try XCTUnwrap(store.summary.value)
            for provider in [nil] + summary.groups.map({ Optional($0.provider) }) {
                let model = SubscriptionsModel(store: store, provider: provider)
                XCTAssertEqual(model.outlook.measured.last?.free,
                               provider == nil ? summary.free : summary.group(provider)?.free)
                XCTAssertEqual(model.outlook.measured.count, 336)
                XCTAssertEqual(model.outlook.ranges.isEmpty, state == .offline)
                XCTAssertEqual(model.outlook.historyDays, 28)
                XCTAssertEqual(model.tokensPerDay?.count, 8)
                XCTAssertTrue(model.historyPrepared && model.usagePrepared)
                let subscriptions = provider == nil ? summary.subscriptions : summary.group(provider)?.subscriptions
                XCTAssertEqual(model.histogram.columns.reduce(0, +), subscriptions?.compactMap { $0 }.count)
            }
        }
        let live = SubscriptionsModel(store: sample(.live), provider: nil)
        XCTAssertEqual(live.usable, "82 of 84 subscriptions usable")
        XCTAssertTrue(live.usageText.hasSuffix("tokens so far today."))
        XCTAssertTrue(live.average?.hasSuffix(" per day on average") == true)
        let empty = SubscriptionsModel(store: sample(.unpaired), provider: nil)
        XCTAssertEqual(empty.usageText, "Loading…")
        XCTAssertNil(empty.usable)
        XCTAssertNil(empty.average)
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
