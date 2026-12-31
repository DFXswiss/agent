import XCTest
@testable import MenuBar

final class SummaryTests: XCTestCase {
    private let now = HubTime.parse("2026-12-28T11:42:00Z")!

    override func setUp() { read(as: .en) }

    private func summary(replacing old: String = "", with new: String = "") throws -> Summary {
        let text = String(decoding: summaryAnswer, as: UTF8.self)
        XCTAssertTrue(old.isEmpty || text.contains(old), old)
        return try SummaryResponse.decode(Data(text.replacingOccurrences(of: old, with: new).utf8)).summary()
    }

    func testFiguresAndTheOrderOfTheProvidersAreThoseOfTheHub() throws {
        let summary = try summary()
        XCTAssertEqual(summary.free, 48.1)
        XCTAssertEqual([summary.total, summary.usable], [5, 4])
        XCTAssertEqual(summary.groups.map(\.provider), ["two", "one"])
        XCTAssertEqual(summary.groups.map(\.free), [92, 33.5])
        XCTAssertEqual(summary.groups.map(\.usable), [1, 3])
    }

    func testTheFiguresOfASmallViewAreTakenAsTheyAre() throws {
        let overview = try XCTUnwrap(summary().overview)
        XCTAssertEqual(overview.releases, [
            .init(date: HubTime.parse("2026-12-28T12:30:00Z")!, gain: 0.4, free: 61),
            .init(date: HubTime.parse("2026-12-29T07:00:00Z")!, gain: 9.9, free: 62.5)
        ])
        XCTAssertEqual(overview.tenths, [7, 0, 0, 1, 0, 0, 0, 0, 0, 2])
        XCTAssertEqual(overview.urgency, .init(paused: ["normal"], lowest: 77.7,
                                               lowRunsAgain: HubTime.parse("2026-12-30T08:00:00Z")))
        XCTAssertEqual(overview.tokens.zone.identifier, "Europe/Zurich")
        XCTAssertEqual(overview.tokens.today, HubTime.parse("2026-12-27T23:00:00Z"))
        XCTAssertEqual(overview.tokens.first, HubTime.parse("2026-12-21T23:00:00Z"))
        XCTAssertEqual(overview.tokens.sum(nil)?.average, 2000)
        XCTAssertEqual(overview.tokens.sum("one")?.today, 3000)
        XCTAssertNil(overview.tokens.sum("two"))
    }

    /// The guard of the rule "the hub delivers the values, the app only shows them". The answer holds everything the app
    /// once computed from - a preview, thresholds, the share of each organization and of each subscription - and it
    /// contradicts the figures of the hub, so a computed one would show.
    @MainActor
    func testTheAppShowsTheFiguresOfTheHubAlsoWhereItsOtherFieldsSayOtherwise() async throws {
        struct Hub: AgentReading {
            func fetchSummary() throws -> Summary { try SummaryResponse.decode(summaryAnswer).summary() }
            func fetchCounts() -> TaskCounts { TaskCounts(mine: ["answer": 9], all: [:]) }
            func fetchQuestions() -> Questions { Questions(rows: [TaskRow(taskId: "a", orgId: nil)]) }
        }
        let now = now
        let store = MenuBarStore(defaults: isolatedDefaults(), client: Hub(), locate: { true }, now: { now })
        defer { store.stop() }
        await store.refreshAll()

        let head = HeadModel(store.summary, now: now)
        XCTAssertEqual(head.releases.map(\.gain), ["+0.4%", "+9.9%"])
        XCTAssertEqual(head.releases.map(\.share), [61, 62.5])
        let small = OverviewModel(store: store, now: now)
        XCTAssertEqual(small.status, "Paused by urgency: Normal")
        XCTAssertEqual(small.runsAgain, "Low runs again: Wed 09:00, without further use.")
        XCTAssertEqual(small.count, "9")
        XCTAssertEqual(HistogramModel(store.summary).columns, [7, 0, 0, 1, 0, 0, 0, 0, 0, 2])
        let hours = TokenUse(hours: [now], tokens: ["one": [5], "two": [6]])
        for (provider, line) in [(nil, "1K so far today, 2K per day on average"), ("one", "3K so far today, 4K per day on average"),
                                 ("two", "The use of today and the average are not known right now.")] as [(String?, String)] {
            let model = TokenModel(Reading(value: hours, fetchedAt: now), summary: store.summary, provider: provider, at: now)
            XCTAssertEqual(model.line, line)
        }
        let (_, notice) = Notice.decide(known: NoticeState(paused: []), questions: nil,
                                        urgency: store.summary.value?.overview?.urgency)
        XCTAssertEqual(notice?.title, "Urgency Normal is paused")
        XCTAssertEqual(notice?.body, "77.7% is free.")
    }

    /// Every part an older hub does not serve is left out with a sentence.
    @MainActor
    func testAnOlderHubLeavesThePartsOutWithASentence() async throws {
        struct Older: AgentReading {
            func fetchSummary() throws -> Summary {
                let text = String(decoding: summaryAnswer, as: UTF8.self).replacingOccurrences(of: #""overview""#, with: #""other""#)
                return try SummaryResponse.decode(Data(text.utf8)).summary()
            }
            func fetchCounts() -> TaskCounts { TaskCounts(mine: [:], all: [:]) }
        }
        let now = now
        let store = MenuBarStore(defaults: isolatedDefaults(), client: Older(), locate: { true }, now: { now })
        defer { store.stop() }
        let state = WindowState(store: store)
        state.load()
        await store.refreshAll()
        XCTAssertNil(store.summary.value?.overview)
        XCTAssertNil(store.tokenJob, "without the days of the hub no hours are asked for")
        let head = HeadModel(store.summary, now: now)
        XCTAssertEqual(head.figure, Figure("48.1"))
        XCTAssertTrue(head.releases.isEmpty)
        XCTAssertEqual(head.message, "The next releases are not known right now.")
        let small = OverviewModel(store: store, now: now)
        XCTAssertEqual(small.urgencies, .unknown)
        XCTAssertEqual(small.status, "Paused by urgency: Unknown")
        XCTAssertNil(small.runsAgain)
        let page = SubscriptionsModel(state)
        XCTAssertNil(page.histogram.columns)
        XCTAssertEqual(page.histogram.message, "The distribution is not known right now.")
        XCTAssertEqual(page.tokens.line, "The use of today and the average are not known right now.")
        XCTAssertTrue(page.tokens.hours.isEmpty && page.tokens.dateLabels(width: 759).isEmpty)
        XCTAssertEqual(page.tokens.note, "The token use per hour is not known right now.")
    }

    /// The hub names a day of its own zone. This Mac may stand where that day begins at another time.
    func testTheDayOfTheHubBeginsAtItsMidnightWhereverThisMacStands() throws {
        for zone in ["Asia/Tokyo", "America/New_York"] {
            read(as: .en, zone: zone)
            let tokens = try XCTUnwrap(summary().overview).tokens
            XCTAssertEqual(tokens.today, HubTime.parse("2026-12-27T23:00:00Z"), zone)
            XCTAssertEqual(tokens.first, HubTime.parse("2026-12-21T23:00:00Z"), zone)
        }
    }

    /// The answers the contract of the hub allows (`contracts/fixtures`, SUB-OVERVIEW) are the ones the app reads: a
    /// field the hub renames, leaves out or gives another type would count as an older hub here.
    func testTheAnswersOfTheContractAreReadWhole() throws {
        func overview(_ name: String) throws -> Overview {
            let file = "../../contracts/fixtures/api/subscriptions-summary.response/valid/\(name).json"
            let answer = try Data(contentsOf: Resources.package.appendingPathComponent(file))
            let data = Data(#"{"ok":true,"answer":"#.utf8) + answer + Data("}".utf8)
            return try XCTUnwrap(SummaryResponse.decode(data).answer.overview?.value, name)
        }
        let full = try overview("overview")
        XCTAssertEqual(full.releases?.map(\.gain), [20, 52, 7.5])
        XCTAssertEqual(full.releases?.map(\.free), [40.5, 92.5, 100])
        XCTAssertEqual(full.tenths, [2, 0, 0, 0, 2, 0, 0, 0, 0, 0])
        XCTAssertEqual(full.urgency.paused, ["low", "normal"])
        XCTAssertEqual(full.urgency.lowest, 5)
        XCTAssertNotNil(full.urgency.lowRunsAgain)
        XCTAssertTrue(full.tokens.prepared)
        XCTAssertEqual(full.tokens.sums.map(\.today), [1500, 1200, 300])
        XCTAssertEqual(full.tokens.sums.map(\.average), [900, 900, 0])
        XCTAssertEqual(full.tokens.sum(nil)?.today, 1500)
        let empty = try overview("overview-no-figure")
        XCTAssertNil(empty.releases)
        XCTAssertEqual(empty.urgency, .init())
        XCTAssertFalse(empty.tokens.prepared)
    }

    func testAMalformedOverviewCountsAsMissingAndLeavesTheOtherFigures() throws {
        for (old, new) in [("[7,0,0,1,0,0,0,0,0,2]", "[7,0,0]"), ("[7,0,0,1,", "[-7,0,0,1,"), ("Europe/Zurich", "Nowhere/None"),
                           (#""day":"2026-12-28""#, #""day":"2026-13-28""#), (#""day":"2026-12-28""#, #""day":"today""#),
                           (#""at":"2026-12-28T12:30:00.000Z""#, #""at":"soon""#), (#""today":3000"#, #""today":-1"#),
                           (#""paused":["normal"],"#, "")] {
            let summary = try summary(replacing: old, with: new)
            XCTAssertNil(summary.overview, new)
            XCTAssertEqual(summary.free, 48.1)
        }
    }

    func testMissingAndNullFieldsNeverInventAReading() throws {
        let data = Data(#"""
        {"ok":true,"answer":{"overview":null,"general":{"sections":[{"category":"workspace","headline":null,"groups":[
        {"provider":"one","usable":1},{"provider":"two","total":1,"usable":1,"headline":{}}]}]}}}
        """#.utf8)
        let found = try SummaryResponse.decode(data).summary()
        XCTAssertNil(found.free)
        XCTAssertNil(found.overview)
        XCTAssertEqual(found.groups.map(\.free), [nil, nil])
        XCTAssertThrowsError(try SummaryResponse.decode(Data(#"{"ok":false,"answer":{}}"#.utf8)))
        XCTAssertThrowsError(try SummaryResponse.decode(Data(#"{"ok":true,"answer":{}}"#.utf8)).summary())

        let unknown = try XCTUnwrap(summary(replacing: #""lowest_free_percent":77.7,"low_runs_again_at":"2026-12-30T08:00:00.000Z""#,
                                            with: #""lowest_free_percent":null,"low_runs_again_at":null"#).overview)
        XCTAssertEqual(unknown.urgency, .init(paused: ["normal"]))
    }

    func testTheDistributionIsLoadingUntilTheFirstAnswer() {
        XCTAssertEqual(HistogramModel(Reading()).message, "Loading the subscriptions…")
        XCTAssertEqual(HistogramModel(Reading(failed: true)).message, "The distribution is not known right now.")
        XCTAssertNil(HistogramModel(Reading(value: Summary(free: 1, overview: .sample()), failed: true)).message)
    }
}
