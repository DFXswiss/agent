import XCTest
@testable import MenuBar

private let hoursJSON = #"""
{"ok":true,"answer":{"hours":[{"start":"2026-03-29T21:00:00.000Z","tokens":100},
                              {"start":"2026-03-29T22:00:00.000Z","tokens":350},
                              {"start":"2026-03-29T23:00:00.000Z","tokens":15}],
  "lines":[{"category":"workspace","provider":"one","tokens":[100,300,null]},
           {"category":"workspace","provider":"two","tokens":[null,50,15]},
           {"category":"other","provider":"two","tokens":[10,20,30]}],"prepared":false}}
"""#

private actor TokenScript {
    private(set) var paths: [String] = []
    func run(_ arguments: [String]) throws -> Data {
        guard arguments.count == 3, arguments.prefix(2).elementsEqual(["api", "GET"]) else {
            throw ReadError.badResponse
        }
        paths.append(arguments[2])
        return Data((paths.count == 2 ? hoursJSON : #"{"ok":true,"answer":{"order":{"id":"a&b"}}}"#).utf8)
    }
}

final class TokenUseTests: XCTestCase {
    override func setUp() { read(as: .en) }

    private func use(_ text: String = hoursJSON) throws -> TokenUse {
        try TokenUseResponse.decode(Data(text.utf8)).tokenUse()
    }

    func testABadAnswerRaisesBadResponse() {
        for (old, new) in [(hoursJSON, "{}"), ("100,300,null", "100,300"), ("50,15", "50,-1"), ("false", "null"),
                           (#""provider":"one""#, #""provider":"two""#),
                           ("2026-03-29T22", "2026-03-29T20"), ("T22:00", "T22:30"),
                           ("2026-03-29T22:00:00.000Z", "yesterday"), (#""ok":true"#, #""ok":false"#)] {
            XCTAssertThrowsError(try use(hoursJSON.replacingOccurrences(of: old, with: new)), new) {
                XCTAssertEqual($0 as? ReadError, .badResponse)
            }
        }
    }

    func testHoursKeepTheOrderOfTheProvidersAndStayInTheirTime() throws {
        let use = try use()
        XCTAssertFalse(use.prepared)
        let start = try XCTUnwrap(HubTime.parse("2026-03-29T22:00:00Z"))
        let end = start.addingTimeInterval(5400)
        let parts = use.perHour(providers: ["two", "one"], from: start, now: end)
        let next = start.addingTimeInterval(3600)
        XCTAssertEqual(parts, [.init(hour: start, provider: "two", tokens: 50),
                               .init(hour: start, provider: "one", tokens: 300),
                               .init(hour: next, provider: "two", tokens: 15)])
        XCTAssertEqual(use.perHour(providers: ["one"], from: .distantPast, now: start).map(\.tokens), [100, 300])
        XCTAssertEqual(use.perHour(providers: ["three"], from: start, now: end), [])
        XCTAssertEqual(TokenUse.parts(parts, at: next.addingTimeInterval(-1)).map(\.tokens), [50, 300])
        XCTAssertEqual(TokenUse.parts(parts, at: next).map(\.tokens), [15])
        XCTAssertEqual(TokenUse.parts(parts, at: start.addingTimeInterval(-1)), [])
    }

    private func days(_ now: String, zone: String = "Europe/Zurich") throws -> Overview.Tokens {
        Overview.sample(at: try XCTUnwrap(HubTime.parse(now)), zone: zone).tokens
    }

    /// The hub says 30 March, whatever this Mac says, and its week holds the hour that the summer time takes away.
    func testTheHoursOfTheDaysOfTheHubAreReadAndTheirOrderIsRepeated() async throws {
        read(as: .en, zone: "Asia/Tokyo")
        let script = TokenScript()
        let client = AgentClient(run: { try await script.run($0) }, sleep: { _ in })
        let use = try await client.fetchTokenUse(try days("2026-03-30T12:00:00Z"))
        XCTAssertEqual(use.tokens["two"], [nil, 50, 15])
        let path = "/v1/me/subscriptions/usage/hours?since=2026-03-23T23%3A00%3A00.000Z&minute=0"
        let paths = await script.paths
        XCTAssertEqual(paths, [path, path + "&order=a%26b"])
    }

    func testTheHoursOfAZoneBetweenTwoFullHoursBeginAtItsMinute() async throws {
        let script = TokenScript()
        let client = AgentClient(run: { try await script.run($0) }, sleep: { _ in })
        _ = try await client.fetchTokenUse(try days("2026-12-30T12:10:00Z", zone: "Asia/Kolkata"))
        let paths = await script.paths
        XCTAssertEqual(paths.first, "/v1/me/subscriptions/usage/hours?since=2026-12-23T18%3A30%3A00.000Z&minute=30")
        let now = try XCTUnwrap(HubTime.parse("2026-12-30T12:10:00Z"))
        let summary = Summary(free: 40, overview: .sample(at: now, zone: "Asia/Kolkata"))
        let model = TokenModel(Reading(fetchedAt: now), summary: Reading(value: summary, fetchedAt: now), provider: nil, at: now)
        XCTAssertEqual(model.end, HubTime.parse("2026-12-30T12:30:00Z"))
    }

    // MARK: The card

    /// 13:30 on a Wednesday in the zone of the hub.
    private let now = HubTime.parse("2026-12-30T12:30:00Z")!

    /// The hours hold other sums than the hub sends, so a sum of the app would show.
    private let sums = [Overview.Tokens.Sum(provider: nil, today: 11e6, average: 22e6),
                        Overview.Tokens.Sum(provider: "two", today: 3e6, average: 4e6)]

    private func summary(at now: Date, prepared: Bool = true, zone: String = "Europe/Zurich") -> Reading<Summary> {
        let overview = Overview.sample(at: now, zone: zone, prepared: prepared, sums: sums)
        let groups = ["one", "two", "three"].map { ProviderGroup($0, free: 40) }
        return Reading(value: Summary(free: 40, groups: groups, overview: overview), fetchedAt: now)
    }

    private func reading(at now: Date, prepared: Bool = true, failed: Bool = false) -> Reading<TokenUse> {
        let first = HubTime.parse("2026-12-22T23:00:00Z")!
        let hours = (0..<200).map { first.addingTimeInterval(Double($0) * 3600) }
        let use = TokenUse(hours: hours, tokens: ["one": hours.map { _ in 1_000_000 }, "two": hours.map { _ in 500_000 }],
                           prepared: prepared)
        return Reading(value: use, fetchedAt: now, failed: failed)
    }

    private func model(_ provider: String? = nil, now: Date? = nil) -> TokenModel {
        let now = now ?? self.now
        return TokenModel(reading(at: now), summary: summary(at: now), provider: provider, at: now)
    }

    func testTheLineHoldsTheSumsOfTheHubAndTheSwitchChangesIt() {
        XCTAssertEqual(model().line, "11M so far today, 22M per day on average")
        XCTAssertEqual(model("two").line, "3M so far today, 4M per day on average")
        XCTAssertEqual(model("one").line, "The use of today and the average are not known right now.",
                       "a provider without a sum of the hub")
        XCTAssertEqual(Set(model("two").hours.map(\.provider)), ["two"])
        XCTAssertEqual(model("two").providers, ["one", "two", "three"], "a colour belongs to the place among all providers")
        read(as: .de)
        XCTAssertEqual(model().line.replacingOccurrences(of: "\u{00A0}", with: " "),
                       "Heute bisher 11 Mio., im Mittel 22 Mio. pro Tag")
    }

    func testTheChartShowsSevenDaysOfTheHubAndEndsWithTheHourOfNow() {
        for zone in ["Europe/Zurich", "Asia/Tokyo", "America/New_York"] {
            read(as: .en, zone: zone)
            let model = model()
            XCTAssertEqual(model.start, HubTime.parse("2026-12-23T23:00:00Z"))
            XCTAssertEqual(model.end, HubTime.parse("2026-12-30T13:00:00Z"))
            XCTAssertEqual(model.hours.first?.hour, model.start)
            XCTAssertEqual(model.hours.last?.hour, model.end.addingTimeInterval(-3600))
            XCTAssertEqual(model.dateLabels(width: 759).last?.text, "Wed 12/30")
            XCTAssertEqual(model.use(at: self.now)?.time, "13:00")
            XCTAssertEqual(model.note, zone == "Europe/Zurich" ? nil : "Days and times are those of the zone Europe/Zurich.")
        }
    }

    func testDatesThatWouldRunIntoEachOtherLeaveOutEverySecondOne() {
        let model = model()
        func days(_ width: Double) -> [String] { model.dateLabels(width: width).map(\.text) }
        let all = ["Thu 12/24", "Fri 12/25", "Sat 12/26", "Sun 12/27", "Mon 12/28", "Tue 12/29", "Wed 12/30"]
        XCTAssertEqual(days(759), all, "the default window")
        XCTAssertEqual(days(527), Array(all.dropLast()), "the smallest window, before today has room")
        // 158 hours: at 2.5 points an hour a day is exactly as wide as a date.
        XCTAssertEqual(days(45 + 158 * 2.5), Array(all.dropLast()))
        XCTAssertEqual(days(43 + 158 * 2.5), ["Fri 12/25", "Sun 12/27", "Tue 12/29"])
        XCTAssertEqual(days(44), [])
        let labels = model.dateLabels(width: 759)
        XCTAssertEqual(labels[0].center, model.start.addingTimeInterval(12 * 3600), "a date stands under its day")
        XCTAssertEqual(labels[6].center, model.end.addingTimeInterval(-7 * 3600))
    }

    func testTheDateOfTodayStaysInsideTheChartAndIsLeftOutAfterMidnight() throws {
        let morning = model(now: HubTime.parse("2026-12-30T07:30:00Z"))
        let label = try XCTUnwrap(morning.dateLabels(width: 759).last)
        XCTAssertEqual(label.text, "Wed 12/30")
        let points = 715 / morning.end.timeIntervalSince(morning.start)
        XCTAssertEqual(morning.end.timeIntervalSince(label.center) * points, 30, accuracy: 1e-6)
        let night = model(now: HubTime.parse("2026-12-29T23:30:00Z"))
        XCTAssertEqual(night.dateLabels(width: 759).last?.text, "Tue 12/29")
        // A wide chart has room for today, whose centre then lies in yesterday.
        let wide = night.dateLabels(width: 1200)
        XCTAssertEqual(wide.compactMap { TokenModel.label(at: $0.center, of: wide)?.text }.suffix(2),
                       ["Tue 12/29", "Wed 12/30"])
        XCTAssertEqual(wide.last.map { Format.day($0.center) }, "Tue 12/29")
    }

    func testMissingSumsAreLoadingOrUnknownAndMissingHoursSaySo() {
        let unknown = "The use of today and the average are not known right now."
        func model(_ use: Reading<TokenUse>, _ summary: Reading<Summary>) -> TokenModel {
            TokenModel(use, summary: summary, provider: nil, at: now)
        }
        XCTAssertEqual(model(Reading(), Reading()).line, "Loading…")
        XCTAssertNil(model(Reading(), Reading()).note)
        XCTAssertEqual(model(Reading(), Reading(failed: true)).line, unknown)
        let missing = "The token use per hour is not known right now."
        XCTAssertEqual(model(Reading(), Reading(failed: true)).note, missing)
        let older = model(reading(at: now), Reading(value: Summary(free: 40), fetchedAt: now))
        XCTAssertEqual(older.line, unknown, "the hours alone are no reason to add them up")
        XCTAssertEqual(older.note, missing, "a chart that is left out leaves a sentence")
        XCTAssertTrue(older.hours.isEmpty)
        XCTAssertEqual(older.dateLabels(width: 759), [])

        let hub = summary(at: now)
        XCTAssertEqual(model(Reading(), hub).line, "11M so far today, 22M per day on average")
        XCTAssertEqual(model(Reading(), hub).note, "Loading…")
        XCTAssertEqual(model(Reading(failed: true), hub).note, "The token use cannot be read right now.")
        let unprepared = "The token use is still being added up: older hours may be missing."
        XCTAssertEqual(model(reading(at: now, prepared: false), hub).note, unprepared)
        XCTAssertEqual(model(reading(at: now), summary(at: now, prepared: false)).note, unprepared)
        XCTAssertNil(model(reading(at: now), hub).note)
    }

    func testAFailedReadNamesTheTimeOfItsFigures() {
        func note(_ clock: Date, prepared: Bool = true, failed: Bool = true) -> String? {
            TokenModel(reading(at: now, prepared: prepared, failed: failed), summary: summary(at: now), provider: nil,
                       at: clock).note
        }
        let failed = "The token use cannot be read right now."
        XCTAssertEqual(note(now.addingTimeInterval(3600)), failed + " As of 13:30.")
        XCTAssertEqual(note(now.addingTimeInterval(86400)), failed + " As of Wed 13:30.")
        XCTAssertNil(note(now.addingTimeInterval(3600), failed: false))
        XCTAssertEqual(note(now.addingTimeInterval(43200), failed: false), "As of Wed 13:30.",
                       "the today of the figures is over")
        XCTAssertEqual(note(now, prepared: false),
                       failed + " As of 13:30. The token use is still being added up: older hours may be missing.")
    }

    func testTheChartNamesTheTokensOfItsHourPerProvider() throws {
        let model = model()
        let last = try XCTUnwrap(model.hours.last?.hour)
        let use = try XCTUnwrap(model.use(at: last.addingTimeInterval(1800)))
        XCTAssertEqual(use.hour, last)
        XCTAssertEqual(use.lines, ["one: 1M tokens", "two: 500K tokens"])
        XCTAssertNil(model.use(at: last.addingTimeInterval(3600)))
    }
}
