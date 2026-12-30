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

    func testMidnightOfTheReaderSplitsTokensAndTodayIsNotInTheAverage() throws {
        let now = try XCTUnwrap(HubTime.parse("2026-03-30T00:00:00Z"))
        let use = try use()
        let days = try XCTUnwrap(use.perDay(provider: nil, now: now))
        XCTAssertEqual(days.count, 8)
        XCTAssertEqual(days.suffix(2).map(\.tokens), [100, 365])
        XCTAssertEqual(days.last?.day.timeIntervalSince(days[6].day), 23 * 3600)
        XCTAssertEqual(TokenUse.average(days), 100.0 / 7, accuracy: 1e-8)
        XCTAssertEqual(use.perDay(provider: "two", now: now)?.last?.tokens, 65)
        XCTAssertEqual(use.perDay(provider: "one", now: now)?.last?.tokens, 300)
        XCTAssertEqual(use.perDay(provider: "three", now: now)?.map(\.tokens), Array(repeating: 0, count: 8))
        XCTAssertFalse(use.prepared)
    }

    func testHoursKeepTheOrderOfTheProvidersAndStayInTheirTime() throws {
        let use = try use()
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

    func testOnlyTheHoursAreReadAndTheirOrderIsRepeatedAcrossTheSummerTimeChange() async throws {
        let now = try XCTUnwrap(HubTime.parse("2026-03-30T00:00:00Z"))
        let script = TokenScript()
        let client = AgentClient(run: { try await script.run($0) }, now: { now }, sleep: { _ in })
        let use = try await client.fetchTokenUse()
        XCTAssertEqual(use.tokens["two"], [nil, 50, 15])
        let path = "/v1/me/subscriptions/usage/hours?since=2026-03-22T23%3A00%3A00.000Z&minute=0"
        let paths = await script.paths
        XCTAssertEqual(paths, [path, path + "&order=a%26b"])
    }

    func testTheHoursOfAZoneBetweenTwoFullHoursBeginAtItsMinute() async throws {
        read(as: .en, zone: "Asia/Kolkata")
        let now = try XCTUnwrap(HubTime.parse("2026-12-30T12:10:00Z"))
        let script = TokenScript()
        let client = AgentClient(run: { try await script.run($0) }, now: { now }, sleep: { _ in })
        _ = try await client.fetchTokenUse()
        let paths = await script.paths
        XCTAssertEqual(paths.first, "/v1/me/subscriptions/usage/hours?since=2026-12-22T18%3A30%3A00.000Z&minute=30")
        let model = TokenModel(Reading(fetchedAt: now), provider: nil, providers: [])
        XCTAssertEqual(model.end, HubTime.parse("2026-12-30T12:30:00Z"))
    }

    // MARK: The card

    /// 13:00 on a Wednesday in the zone of the reader. The first week has 24 tokens a day, today has 13 hours.
    private let now = HubTime.parse("2026-12-30T12:30:00Z")!

    private func model(_ provider: String? = nil, now: Date? = nil, prepared: Bool = true) -> TokenModel {
        let first = HubTime.parse("2026-12-22T23:00:00Z")!
        let hours = (0..<200).map { first.addingTimeInterval(Double($0) * 3600) }
        let use = TokenUse(hours: hours, tokens: ["one": hours.map { _ in 1_000_000 }, "two": hours.map { _ in 500_000 }],
                           prepared: prepared)
        return TokenModel(Reading(value: use, fetchedAt: now ?? self.now), provider: provider, providers: ["one", "two"],
                          at: now ?? self.now)
    }

    func testTheSwitchChangesTheBarsAndTheLine() {
        XCTAssertEqual(model().line, "21M so far today, 36M per day on average")
        XCTAssertEqual(model("two").line, "7M so far today, 12M per day on average")
        XCTAssertEqual(Set(model("two").hours.map(\.provider)), ["two"])
        XCTAssertEqual(model("two").providers, ["one", "two"], "a colour belongs to the place among all providers")
        read(as: .de)
        XCTAssertEqual(model().line.replacingOccurrences(of: "\u{00A0}", with: " "),
                       "Heute bisher 21 Mio., im Mittel 36 Mio. pro Tag")
    }

    func testTheChartShowsSevenDaysAndEndsWithTheHourOfNow() {
        let model = model()
        XCTAssertEqual(model.start, HubTime.parse("2026-12-23T23:00:00Z"))
        XCTAssertEqual(model.end, HubTime.parse("2026-12-30T13:00:00Z"))
        XCTAssertEqual(model.hours.first?.hour, model.start)
        XCTAssertEqual(model.hours.last?.hour, model.end.addingTimeInterval(-3600))
    }

    func testDatesThatWouldRunIntoEachOtherLeaveOutEverySecondOne() {
        let model = model()
        func days(_ width: Double) -> [String] { model.dateLabels(width: width).map { Format.day($0.day) } }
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
        XCTAssertEqual(Format.day(label.day), "Wed 12/30")
        let points = 715 / morning.end.timeIntervalSince(morning.start)
        XCTAssertEqual(morning.end.timeIntervalSince(label.center) * points, 30, accuracy: 1e-6)
        let night = model(now: HubTime.parse("2026-12-29T23:30:00Z"))
        XCTAssertEqual(night.dateLabels(width: 759).map(\.day).last.map(Format.day), "Tue 12/29")
        // A wide chart has room for today, whose centre then lies in yesterday.
        let wide = night.dateLabels(width: 1200)
        XCTAssertEqual(wide.compactMap { TokenModel.label(at: $0.center, of: wide)?.text }.suffix(2),
                       ["Tue 12/29", "Wed 12/30"])
        XCTAssertEqual(wide.last.map { Format.day($0.center) }, "Tue 12/29")
    }

    func testMissingTokensAreLoadingOrUnreadableAndUnpreparedOnesSaySo() {
        XCTAssertEqual(TokenModel(Reading(), provider: nil, providers: []).line, "Loading…")
        let unreadable = "The token use cannot be read right now."
        XCTAssertEqual(TokenModel(Reading(failed: true), provider: nil, providers: []).line, unreadable)
        let unknown = TokenUse(hours: [now], tokens: ["one": [nil]])
        XCTAssertEqual(TokenModel(Reading(value: unknown, fetchedAt: now), provider: nil, providers: ["one"]).line,
                       unreadable)
        XCTAssertNil(model().note)
        XCTAssertEqual(model(prepared: false).note,
                       "The token use is still being added up: older hours may be missing.")
    }

    func testNoUseIsZeroAndAFailedReadNamesTheTimeOfItsFigures() throws {
        XCTAssertEqual(model("three").line, "0 so far today, 0 per day on average")
        let empty = try use(hoursJSON.replacingOccurrences(of: "workspace", with: "other"))
        let none = TokenModel(Reading(value: empty, fetchedAt: now), provider: nil, providers: [])
        XCTAssertEqual(none.line, "0 so far today, 0 per day on average")
        XCTAssertTrue(none.hours.isEmpty)

        func note(_ clock: Date, prepared: Bool = true, failed: Bool = true) -> String? {
            let use = TokenUse(hours: [now], tokens: ["one": [1]], prepared: prepared)
            return TokenModel(Reading(value: use, fetchedAt: now, failed: failed), provider: nil, providers: ["one"],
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
