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
            XCTAssertEqual(model.questions.map(\.id), store.questions.value?.rows.prefix(3).map(\.taskId))
            XCTAssertEqual(model.count, state == .big ? "99+" : "4")
            XCTAssertEqual(model.showAll, state == .big ? "Show all 120" : "Show all 4")
            XCTAssertEqual(model.rows.map(\.situation), [.stuck, .person, .pending, .working])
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

    func testAPassedTimeIsNoLongerNamedAsTheOneWhenLowRunsAgain() async {
        let store = sample(.low)
        XCTAssertNotNil(OverviewModel(store: store, now: Date()).runsAgain)
        let later = OverviewModel(store: store, now: Date().addingTimeInterval(76 * 3600))
        XCTAssertNil(later.runsAgain)
        XCTAssertEqual(later.status, "Paused by urgency: Low", "the hub alone says when a pause ends")
    }

    func testOverviewShowsAtMostTenProvidersAndAnUnknownOneByItsID() async {
        struct Many: AgentReading {
            func fetchSummary() -> Summary {
                Summary(free: 5, groups: (0..<12).map { ProviderGroup("provider-\($0)", free: nil) })
            }
            func fetchCounts() throws -> TaskCounts { throw ReadError.timeout }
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
                    PeopleModel(store.people, period: .fiveHour))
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
            XCTAssertEqual(all.histogram.columns, summary.overview?.tenths)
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

    /// An older hub sends no overview: every part that needs it is left out and says so, and nothing stands in for it.
    func testEveryPartOfAnOlderHubIsLeftOutWithASentence() async throws {
        struct Older: AgentReading {
            func fetchSummary() throws -> Summary {
                let text = String(decoding: summaryAnswer, as: UTF8.self).replacingOccurrences(of: "\"overview\":", with: "\"x\":")
                return try SummaryResponse.decode(Data(text.utf8)).summary()
            }
            func fetchCounts() -> TaskCounts { TaskCounts(mine: ["answer": 0], all: [:]) }
        }
        let store = MenuBarStore(defaults: isolatedDefaults(), client: Older(), locate: { true })
        defer { store.stop() }
        await store.refreshAll()
        XCTAssertFalse(store.offline)
        XCTAssertEqual(store.status.text, "48.1% free")
        let overview = OverviewModel(store: store)
        XCTAssertEqual(overview.urgencies, .unknown)
        XCTAssertEqual(overview.status, "Paused by urgency: Unknown")
        XCTAssertNil(overview.runsAgain)
        let head = HeadModel(store.summary, now: Date())
        XCTAssertTrue(head.releases.isEmpty)
        XCTAssertEqual(head.message, "The next releases are not known right now.")
        let page = SubscriptionsModel(WindowState(store: store))
        XCTAssertNil(page.histogram.columns)
        XCTAssertEqual(page.histogram.message, "The distribution is not known right now.")
        XCTAssertTrue(page.tokens.hours.isEmpty)
        XCTAssertEqual(page.tokens.line, "The use of today and the average are not known right now.")
        XCTAssertEqual(page.tokens.note, "The token use per hour is not known right now.")
    }

    func testTheDemoListsFilterPageAndSearch() async {
        let store = sample()
        let state = WindowState(store: store, page: .tasks, scope: .all, situation: .working)
        state.load()
        XCTAssertEqual(state.tasks.segments.last, "Stuck 400")
        XCTAssertEqual(state.tasks.sections.map(\.rows.count), [20])
        XCTAssertEqual(state.tasks.sections[0].total, "Tasks: 900")
        XCTAssertNil(state.tasks.sections[0].heading)
        store.moreTasks("example")
        XCTAssertEqual(state.tasks.sections[0].rows.count, 40)
        state.filters.urgency = "low"
        XCTAssertEqual(state.tasks.message, "No task matches the filters.")
        state.filters.urgency = "urgent"
        XCTAssertEqual(state.tasks.sections[0].total, "Tasks: 40")
        state.filters.urgency = ""
        state.filters.text = "task 822"
        XCTAssertEqual(state.tasks.sections.map { $0.rows.map(\.title) }, [["Example task 822"]])
        XCTAssertNil(state.tasks.sections[0].total)
        XCTAssertFalse(state.tasks.sections[0].more)
        state.navigate(.subscriptions)
        XCTAssertEqual(state.page, .subscriptions)
        XCTAssertNil(store.tasks.value)
    }
}
