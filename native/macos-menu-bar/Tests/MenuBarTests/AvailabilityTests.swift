import XCTest
@testable import MenuBar

final class AvailabilityTests: XCTestCase {
    /// 13:00 on a Wednesday in the zone of the reader.
    private let now = HubTime.parse("2026-12-30T12:00:00Z")!

    override func setUp() { read(as: .en) }

    private func curve(_ points: [(minutes: Double, free: Double)]) -> FreeCurve {
        FreeCurve(dates: points.map { now.addingTimeInterval($0.minutes * 60) }, values: points.map(\.free))
    }

    private func releases(_ points: [(minutes: Double, free: Double)], after minutes: Double = 0) -> [[Double]] {
        Release.next(curve(points), after: now.addingTimeInterval(minutes * 60)).map {
            [$0.date.timeIntervalSince(now) / 60, $0.gain, $0.free]
        }
    }

    private func model(_ points: [(minutes: Double, free: Double)], at minutes: Double = 0) -> AvailabilityModel {
        let group = ProviderGroup("one", free: points.first?.free, curve: curve(points))
        let summary = Summary(free: points.first?.free, groups: [group])
        return AvailabilityModel(Reading(value: summary, fetchedAt: now), now: now.addingTimeInterval(minutes * 60))
    }

    // MARK: The releases

    func testStepsTooSmallToBeSeenCountWithTheNextOne() {
        XCTAssertEqual(releases([(0, 48.6), (30, 48.62), (60, 48.64), (90, 48.7), (120, 49.5)]),
                       [[90, 0.1, 48.7], [120, 0.8, 49.5]])
        XCTAssertEqual(releases([(0, 10), (30, 10.04), (60, 10.08)]), [[60, 0.1, 10.1]])
        XCTAssertEqual(releases([(0, 10), (30, 10.04)]), [])
    }

    func testTheFirstFiveAreShownAndAPassedOneMakesRoom() {
        let points = (0...7).map { (minutes: Double($0) * 30, free: 40 + Double($0)) }
        XCTAssertEqual(releases(points).map { $0[0] }, [30, 60, 90, 120, 150])
        XCTAssertEqual(releases(points, after: 29.9).map { $0[0] }, [30, 60, 90, 120, 150])
        XCTAssertEqual(releases(points, after: 30), [[60, 1, 42], [90, 1, 43], [120, 1, 44], [150, 1, 45], [180, 1, 46]])
        XCTAssertEqual(releases(points, after: 185).map { $0[0] }, [210])
        XCTAssertEqual(releases(points, after: 210), [])
    }

    func testAFallIsNoReleaseAndTheNextStepCountsFromThere() {
        XCTAssertEqual(releases([(0, 50), (30, 48), (60, 49), (90, 49)]), [[60, 1, 49]])
    }

    func testAPreviewThatBeginsLaterHasNoStepAtItsFirstPoint() {
        XCTAssertEqual(releases([(10, 50), (40, 51)]), [[40, 1, 51]])
        XCTAssertEqual(releases([]), [])
    }

    func testStepsOfOneProviderAloneCountWithItsWeightOverAll() throws {
        let one = ProviderGroup("one", accounts: 3, free: 10, curve: curve([(0, 10), (30, 14), (60, 14)]))
        let two = ProviderGroup("two", accounts: 1, free: 50, curve: curve([(0, 50), (30, 50), (60, 50)]))
        let combined = try XCTUnwrap(Summary(free: 20, groups: [one, two]).combined)
        XCTAssertEqual(Release.next(combined, after: now),
                       [Release(date: now.addingTimeInterval(1800), gain: 3, free: 23)])
    }

    func testRowsNameTheDayOnlyWhenItIsNotToday() {
        let points = [(minutes: 0.0, free: 48.6), (30, 49.5), (599, 50), (660, 51.2), (1440, 52)]
        func rows() -> [[String]] { model(points).releases.map { [$0.time, $0.remaining, $0.gain, $0.free] } }
        XCTAssertEqual(rows(), [["13:30", "in 30 min", "+0.9 pp", "49.5% free"],
                                ["22:59", "in 9 hr 59 min", "+0.5 pp", "50.0% free"],
                                ["Thu 12/31 00:00", "in 11 hr", "+1.2 pp", "51.2% free"],
                                ["Thu 12/31 13:00", "in 1 day", "+0.8 pp", "52.0% free"]])
        XCTAssertEqual(model(points).releases.first?.spokenGain, "0.9 percentage points more")
        read(as: .de)
        XCTAssertEqual(rows().first, ["13:30", "in 30 Min.", "+0,9 PP", "49,5\u{00A0}% frei"])
        XCTAssertEqual(rows()[2][0], "Do. 31.12. 00:00")
        XCTAssertEqual(model(points).releases.first?.spokenGain, "0,9 Prozentpunkte mehr")
    }

    func testARowGoesWithTheClockAndWithoutANewRead() {
        let points = [(minutes: 0.0, free: 40.0), (30, 41), (60, 42)]
        XCTAssertEqual(model(points, at: 29).releases.map(\.remaining), ["in 1 min", "in 31 min"])
        XCTAssertEqual(model(points, at: 30).releases.map(\.time), ["14:00"])
        XCTAssertNil(model(points, at: 30).message)
        XCTAssertEqual(model(points, at: 60).message, "No release in the next 7 days.")
    }

    func testAMissingPreviewIsNotTheSameAsNoRelease() {
        let bare = Summary(free: 40, groups: [ProviderGroup("one", free: 40)])
        let unknown = "The next releases are not known right now."
        XCTAssertEqual(AvailabilityModel(Reading(value: bare, fetchedAt: now), now: now).message, unknown)
        XCTAssertEqual(AvailabilityModel(Reading(failed: true), now: now).message, unknown)
        XCTAssertEqual(AvailabilityModel(Reading(), now: now).message, "Loading the subscriptions…")
        XCTAssertEqual(model([(0, 100), (60, 100)]).message, "No release in the next 7 days.")
    }

    // MARK: The head figure and the totals

    func testTheHeadFigureIsTheOneOfTheHubWithItsFullName() throws {
        let summary = try SummaryResponse.decode(summaryAnswer).summary()
        let model = AvailabilityModel(Reading(value: summary, fetchedAt: now), now: now)
        XCTAssertEqual(model.free, "48.1% free")
        XCTAssertEqual(model.share, 48.1)
        XCTAssertEqual(model.label, "Net free (DFX Workspace): 48.1% free")
        XCTAssertEqual(model.usable, "4 of 5 subscriptions usable")
        XCTAssertEqual(model.readAt, "As of 13:00")
        let offline = AvailabilityModel(Reading(value: summary, fetchedAt: now, failed: true), now: now)
        XCTAssertEqual(offline.readAt, "Offline · As of 13:00")
        XCTAssertEqual(offline.free, "48.1% free")
        let empty = AvailabilityModel(Reading(), now: now)
        XCTAssertEqual(empty.free, "—")
        XCTAssertNil(empty.share)
        XCTAssertNil(empty.usable)
        XCTAssertNil(empty.section)
    }

    func testTotalsOfEveryProviderAsTheHubCountsThem() throws {
        let text = String(decoding: summaryAnswer, as: UTF8.self)
            .replacingOccurrences(of: #""total":5,"usable":4,"#, with: #""total":5,"usable":4,"counted":4,"#)
            .replacingOccurrences(of: #""total":4,"usable":3,"#, with: #""total":4,"usable":0,"counted":3,"asking":1,"unverifiable":2,"next_release":"2026-12-30T14:14:00.000Z","#)
        let summary = try SummaryResponse.decode(Data(text.utf8)).summary()
        let model = AvailabilityModel(Reading(value: summary, fetchedAt: now), now: now)
        XCTAssertEqual(model.usable, "4 of 4 subscriptions usable")
        XCTAssertEqual(model.section?.name, "DFX Workspace")
        XCTAssertEqual(model.section?.total, "5 subscriptions")
        XCTAssertEqual(model.section?.usable, "usable now: 4 of 4")
        XCTAssertEqual(model.providers.map(\.name), ["two", "one"])
        XCTAssertEqual(model.providers[0].total, "1 subscription")
        XCTAssertEqual(model.providers[0].warnings, [])
        XCTAssertNil(model.providers[0].release)
        XCTAssertFalse(model.providers[0].usedUp)
        let one = model.providers[1]
        XCTAssertEqual(one.usable, "usable now: 0 of 3")
        XCTAssertTrue(one.usedUp)
        XCTAssertEqual(one.warnings, ["2 not verifiable", "action needed: 1"])
        XCTAssertEqual(one.release, "next release 15:14 (in 2 hr 14 min)")
        XCTAssertEqual(one.free, "net 33.5% free")
    }

    func testOneProviderIsNamedInTheLineOfTheSectionAndNothingCountedIsNotUsable() {
        let summary = Summary(free: nil, groups: [ProviderGroup("one", accounts: 0, free: nil)])
        let model = AvailabilityModel(Reading(value: summary, fetchedAt: now), now: now)
        XCTAssertEqual(model.section?.name, "DFX Workspace · one")
        XCTAssertTrue(model.providers.isEmpty)
        XCTAssertNil(model.section?.usable)
        XCTAssertEqual(model.section?.free, "no data")
    }

    func testBarsChangeTheirColourAtTheMarksOfTheWebClient() {
        XCTAssertEqual([0, 0.1, 20, 20.1].map(FreeLevel.head), [.low, .warn, .warn, .ok])
        XCTAssertEqual([0, 10, 10.1, 30, 30.1].map(FreeLevel.total), [.low, .low, .warn, .warn, .ok])
    }
}
