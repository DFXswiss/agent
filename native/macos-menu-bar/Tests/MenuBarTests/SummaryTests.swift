import XCTest
@testable import MenuBar

final class SummaryTests: XCTestCase {
    func testFiguresAndTheOrderOfTheProvidersAreThoseOfTheHub() throws {
        let summary = try SummaryResponse.decode(summaryAnswer).summary()
        XCTAssertEqual(summary.free, 48.1)
        XCTAssertEqual(summary.total, 5)
        XCTAssertEqual(summary.usable, 4)
        XCTAssertEqual(summary.subscriptions, [48, 40, 12.5, nil, 92])
        XCTAssertEqual(summary.groups.map(\.provider), ["two", "one"])
        let one = try XCTUnwrap(summary.group("one"))
        XCTAssertEqual(one.free, 33.5)
        XCTAssertEqual(one.accounts, 3)
        XCTAssertEqual(one.usable, 3)
        XCTAssertEqual(one.subscriptions, [48, 40, 12.5, nil])
        XCTAssertNil(summary.group(nil))
        XCTAssertNil(summary.group("three"))
    }

    func testPreviewOfAllProvidersIsWeightedByTheirSubscriptions() throws {
        let summary = try SummaryResponse.decode(summaryAnswer).summary()
        let combined = try XCTUnwrap(summary.combined)
        XCTAssertEqual(combined.values.count, 4)
        for (actual, expected) in zip(combined.values, [48.125, 60.65, 80.75, 100]) {
            XCTAssertEqual(actual, expected, accuracy: 0.0001)
        }
        XCTAssertEqual(combined.reach(75), combined.dates[2])
        XCTAssertNil(Summary(free: 5, groups: [ProviderGroup("one", free: 5)]).combined)
        let dates = [0.0, 1].map(Date.init(timeIntervalSince1970:))
        let first = ProviderGroup("one", free: 5, curve: FreeCurve(dates: dates, values: [1, 2]))
        let other = ProviderGroup("two", free: 5, curve: FreeCurve(dates: [dates[0]], values: [1]))
        XCTAssertNil(Summary(free: 5, groups: [first, other]).combined)
    }

    func testMissingAndNullFieldsNeverInventAReading() throws {
        let data = Data(#"""
        {"ok":true,"answer":{"urgency_holds":null,"general":{"preview":null,
        "sections":[{"category":"workspace","headline":null,"groups":[
        {"provider":"one","usable":1,"subscriptions":[{},{"free_percent":null}]},
        {"provider":"two","total":1,"usable":1,"headline":{"accounts":1}}]}]}}}
        """#.utf8)
        let summary = try SummaryResponse.decode(data).summary()
        XCTAssertNil(summary.free)
        XCTAssertNil(summary.combined)
        XCTAssertNil(summary.thresholds)
        XCTAssertNil(summary.compared)
        XCTAssertEqual(summary.paused, [])
        XCTAssertFalse(summary.urgencyKnown)
        XCTAssertNil(summary.lowRunsAgain)
        XCTAssertEqual(summary.groups.map(\.free), [nil, nil])
        XCTAssertThrowsError(try SummaryResponse.decode(Data(#"{"ok":false,"answer":{}}"#.utf8)))
        XCTAssertThrowsError(try SummaryResponse.decode(Data(#"{"ok":true,"answer":{}}"#.utf8)).summary())
    }

    func testAPointWithoutAFigureLeavesTheOtherFiguresAlone() throws {
        let text = String(decoding: summaryAnswer, as: UTF8.self).replacingOccurrences(of: "50.2,", with: "null,")
        let summary = try SummaryResponse.decode(Data(text.utf8)).summary()
        XCTAssertEqual(summary.free, 48.1)
        XCTAssertNil(summary.group("one")?.curve)
        XCTAssertEqual(summary.group("two")?.curve?.values.count, 4)
        XCTAssertNil(summary.combined)
    }

    func testReachIncludesTolerance() {
        let dates = [0.0, 1, 2, 3].map(Date.init(timeIntervalSince1970:))
        let curve = FreeCurve(dates: dates, values: [49.94, 49.95, 50.1, 76])
        XCTAssertEqual(curve.reach(50), dates[1])
        XCTAssertNil(curve.reach(100))
    }

    func testUrgencyIsPausedStrictlyBelowItsThresholdAndTheScarcestOrganizationCounts() throws {
        func paused(_ free: Double) -> [String] {
            Summary(free: free, thresholds: ["low": 10, "normal": 6, "high": 3, "urgent": 99]).paused
        }
        XCTAssertEqual(paused(10), [])
        XCTAssertEqual(paused(9.99), ["low"])
        XCTAssertEqual(paused(5.99), ["low", "normal"])
        XCTAssertEqual(paused(2.99), ["low", "normal", "high"])
        let data = Data(#"""
        {"ok":true,"answer":{"urgency_holds":{"thresholds":{"low":10,"normal":6,"high":3},
        "orgs":[{"held":1,"general":null},{"held":2,"general":8},{"held":3,"general":5.5}]},
        "general":{"sections":[{"category":"workspace","headline":{"free_percent":48.1}}]}}}
        """#.utf8)
        let summary = try SummaryResponse.decode(data).summary()
        XCTAssertEqual(summary.compared, 5.5)
        XCTAssertEqual(summary.paused, ["low", "normal"])
        XCTAssertNil(summary.lowRunsAgain)
    }

    func testEveryQuotaOfAnOrganizationCountsAndAHeldTaskIsNeverCalledRunning() throws {
        func summary(_ figures: String) throws -> Summary {
            try SummaryResponse.decode(Data(#"""
            {"ok":true,"answer":{"urgency_holds":{"thresholds":{"low":10,"normal":6,"high":3},
            "orgs":[{"org_id":"a","held":2,\#(figures)}]},
            "general":{"sections":[{"category":"workspace","headline":{"free_percent":50}}]}}}
            """#.utf8)).summary()
        }
        for figures in [#""general":5,"second":60,"third":70"#, #""general":50,"second":5,"third":70"#,
                        #""general":50,"second":null,"third":5"#] {
            let found = try summary(figures)
            XCTAssertEqual(found.paused, ["low", "normal"], figures)
            XCTAssertEqual(found.generalDecides, figures.hasPrefix(#""general":5,"#), figures)
        }
        for figures in [#""general":50,"second":60"#, #""general":null,"second":null"#] {
            let found = try summary(figures)
            XCTAssertEqual(found.held, 2)
            XCTAssertEqual(found.paused, [], figures)
            XCTAssertFalse(found.urgencyKnown, figures)
        }
        let date = Date()
        var other = Summary(free: 8, groups: [ProviderGroup("one", free: 8, curve: FreeCurve(dates: [date], values: [20]))],
                            thresholds: ["low": 10], organizationFree: 8)
        XCTAssertEqual(other.lowRunsAgain, date)
        other.generalDecides = false
        XCTAssertNil(other.lowRunsAgain, "the preview is about the general quota")
    }

    func testUrgencyIsKnownWithEveryThresholdOrAPause() {
        func known(_ marks: [String: Double]) -> Bool { Summary(free: 50, thresholds: marks).urgencyKnown }
        XCTAssertFalse(known(["low": 10, "normal": 6]))
        XCTAssertFalse(known(["low": 101, "normal": 6, "high": 3]))
        XCTAssertTrue(known(["low": 60]))
        XCTAssertTrue(known(["low": 10, "normal": 6, "high": 0]))
    }

    func testLowRunsAgainOnlyWhenTheOrganizationHasTheFigureOfTheWorkspace() {
        let date = Date()
        let group = ProviderGroup("one", free: 8, curve: FreeCurve(dates: [date], values: [20]))
        func again(_ organization: Double) -> Date? {
            Summary(free: 8, groups: [group], thresholds: ["low": 10], organizationFree: organization).lowRunsAgain
        }
        XCTAssertEqual(again(8.49), date)
        XCTAssertNil(again(8.5))
        XCTAssertNil(again(7.5))
    }

    func testHistogramBordersAndInvalidMeasurements() {
        let histogram = Histogram([0, 9.99, 10, 19.99, 20, 89.99, 90, 99.9, 100, nil, -1, 101, .nan, .infinity])
        XCTAssertEqual(histogram.columns, [2, 2, 1, 0, 0, 0, 0, 0, 1, 3])
        XCTAssertEqual(Histogram([]).columns, Array(repeating: 0, count: 10))
        XCTAssertEqual(Histogram((0..<600).map { Double($0 % 100) }).columns, Array(repeating: 60, count: 10))
    }
}
