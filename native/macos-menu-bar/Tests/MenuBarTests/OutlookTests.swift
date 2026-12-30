import XCTest
@testable import MenuBar

final class OutlookTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    override func setUp() { read(as: .en) }

    private func outlook(_ values: [Double?], free: Double = 36, low: Double? = 10, provider: String? = nil,
                         offline: Bool = false) -> Outlook {
        let dates = values.indices.map { now.addingTimeInterval(Double($0 - values.count) * 7200) }
        let summary = Summary(free: free, groups: [ProviderGroup("one", free: free)], thresholds: low.map { ["low": $0] })
        return Outlook(course: Course(dates: dates, values: ["one": values]), provider: provider, summary: summary,
                       now: now, offline: offline)
    }

    func testInterpolatedDeciles() {
        let sorted = [-10.0, -5, 0, 10, 30]
        XCTAssertEqual(Outlook.quantile(sorted, 0.1), -8, accuracy: 1e-8)
        XCTAssertEqual(Outlook.quantile(sorted, 0.9), 22, accuracy: 1e-8)
        XCTAssertEqual(Outlook.quantile([7], 0.9), 7)
    }

    func testBandUsesTenthAndNinetiethPercentileOfUnequalChanges() throws {
        let values = (0...84).map { 0.01 * Double($0 * $0) }
        let rising = try XCTUnwrap(outlook(values, free: 50).tomorrow)
        XCTAssertEqual(rising.lower, 50, accuracy: 1e-6)
        XCTAssertEqual(rising.upper, 66.992, accuracy: 1e-6)

        let falling = try XCTUnwrap(outlook(values.map { 100 - $0 }, free: 50).tomorrow)
        XCTAssertEqual(falling.lower, 33.008, accuracy: 1e-6)
        XCTAssertEqual(falling.upper, 50, accuracy: 1e-6)
    }

    func testExactTimeDifferencesIgnoreNullEndpointsAndDoNotCompressGaps() {
        // A ramp of one point in two hours changes by 3 points in six hours and by 24 in two days.
        var values: [Double?] = (0...84).map { Double($0) }
        values[10] = nil
        let model = outlook(values)
        XCTAssertEqual(model.ranges.count, 9)
        XCTAssertEqual(model.ranges.map(\.lower), Array(repeating: 36.0, count: 9))
        XCTAssertEqual(model.ranges.map(\.upper), [36, 39, 42, 45, 48, 51, 54, 57, 60])
        XCTAssertEqual(model.measured.last?.date, now)
        XCTAssertEqual(model.measured.last?.free, 36)
        XCTAssertEqual(model.measured[9].segment, 0)
        XCTAssertEqual(model.measured[10].segment, 1)
        XCTAssertEqual(model.tomorrow?.text, "36% to 48%")
        XCTAssertEqual(model.ranges.last?.date, now.addingTimeInterval(48 * 3600))
        XCTAssertEqual(model.tableRows.first, ["Day", "Lowest", "Highest"])
        XCTAssertEqual(model.tableRows.last, ["In 24 hours", "36%", "48%"])
        XCTAssertEqual(model.tableRows.count, 9)
        XCTAssertFalse(model.midnights.isEmpty)
        XCTAssertTrue(model.midnights.allSatisfy { $0 > model.start && $0 < model.end })
    }

    func testADateThatDoesNotFitBeforeTheEndOfTheChartIsLeftOut() {
        read(as: .en, zone: "UTC")
        // The chart ends at 08:00: the last midnight is 8 of 216 hours before its end.
        let model = outlook([])
        XCTAssertEqual(model.end.timeIntervalSince(model.midnights.last!), 8 * 3600)
        XCTAssertEqual(model.dateLabels(width: 45 + 60 * 27), model.midnights)
        XCTAssertEqual(model.dateLabels(width: 43 + 60 * 27), model.midnights.dropLast())
        XCTAssertEqual(model.dateLabels(width: 544), model.midnights.dropLast())
        XCTAssertEqual(model.dateLabels(width: 0), [])
    }

    func testTwoDayCycleProducesDifferentBandsAfterOneAndTwoDays() {
        let cycle: [Double?] = (0...84).map { ($0 / 12).isMultiple(of: 2) ? 24 : 48 }
        let model = outlook(cycle)
        XCTAssertEqual(model.tomorrow?.lower, 12)
        XCTAssertEqual(model.tomorrow?.upper, 60)
        XCTAssertEqual(model.ranges.last?.lower, 36)
        XCTAssertEqual(model.ranges.last?.upper, 36)
        XCTAssertEqual(model.headline, "36% free")
        XCTAssertEqual(model.verdict, "Probably 12% to 60% will be free this time tomorrow.")
        read(as: .de)
        XCTAssertEqual(model.verdict, "Morgen um diese Zeit sind wahrscheinlich 12\u{00A0}% bis 60\u{00A0}% frei.")
    }

    func testSevenDaySpanAndFortyEightPairsAreBothRequired() {
        var values = [Double?](repeating: 30, count: 85)
        XCTAssertTrue(outlook(Array(values.dropFirst())).ranges.isEmpty)
        XCTAssertEqual(outlook(values).ranges.count, 9)
        // 85 - 24 = 61 pairs. Each missing interior observation removes two.
        for index in 25...30 { values[index] = nil }
        values[7] = nil
        XCTAssertEqual(outlook(values).ranges.count, 9)
        values[8] = nil
        XCTAssertTrue(outlook(values).ranges.isEmpty)
        XCTAssertEqual(outlook(values).verdict, "There are not enough values for an outlook yet.")
    }

    func testClampingAndSentencesForEachStateOfTheThresholdAndForOneProvider() {
        let falling: [Double?] = (0...84).map { 100 - Double($0) }
        let paused = outlook(falling, free: 7)
        XCTAssertEqual(paused.warning, "The urgency Low is paused.")
        XCTAssertEqual(paused.tomorrow?.lower, 0)
        XCTAssertEqual(paused.tomorrow?.upper, 7)
        let possible = outlook(falling, free: 22)
        XCTAssertEqual(possible.verdict, "Probably 10% to 22% will be free this time tomorrow.")
        XCTAssertEqual(possible.warning, "The urgency Low may pause in the next two days.")
        XCTAssertEqual(possible.note, "The band shows how much the share changed in the last 7 days.")
        XCTAssertEqual(outlook(falling, free: 34).warning,
                       "The urgency Low is unlikely to pause in the next two days.")
        XCTAssertNil(outlook(falling, low: nil).warning)
        let provider = outlook(falling.reversed(), free: 97, provider: "one")
        XCTAssertEqual(provider.tomorrow?.lower, 97)
        XCTAssertEqual(provider.tomorrow?.upper, 100)
        XCTAssertNil(provider.warning)
        XCTAssertNil(provider.low)
    }

    func testOfflineShowsTheCourseWithoutAnOutlook() {
        let offline = outlook((0...84).map { 100 - Double($0) }, offline: true)
        XCTAssertEqual(offline.headline, "last 36% free")
        XCTAssertEqual(offline.measured.count, 86)
        XCTAssertTrue(offline.ranges.isEmpty)
        XCTAssertNil(offline.verdict)
        XCTAssertNil(offline.warning)
        XCTAssertNil(offline.note)
        XCTAssertEqual(offline.tableRows.count, 8)
    }

    func testMissingHistoryDistinguishesLoadingAndFailure() {
        let loading = Outlook(course: nil, provider: nil, summary: nil, now: now)
        XCTAssertEqual(loading.verdict, "Loading the subscriptions…")
        let failed = Outlook(course: nil, provider: nil, summary: nil, now: now, failed: true)
        XCTAssertEqual(failed.verdict, "The course cannot be read right now.")
        XCTAssertNil(failed.headline)
        XCTAssertTrue(failed.measured.isEmpty)
        XCTAssertTrue(failed.ranges.isEmpty)
    }
}
