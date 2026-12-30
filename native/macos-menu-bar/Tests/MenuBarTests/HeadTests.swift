import XCTest
@testable import MenuBar

final class HeadTests: XCTestCase {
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

    private func model(_ points: [(minutes: Double, free: Double)], at minutes: Double = 0) -> HeadModel {
        let group = ProviderGroup("one", free: points.first?.free, curve: curve(points))
        let summary = Summary(free: points.first?.free, groups: [group])
        return HeadModel(Reading(value: summary, fetchedAt: now), now: now.addingTimeInterval(minutes * 60))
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

    func testAColumnNamesItsDayOnlyWhenItIsNotTodayAndSaysPercentagePoints() {
        let points = [(minutes: 0.0, free: 48.6), (30, 49.5), (81, 50.5), (660, 51.2), (1440, 52)]
        func columns() -> [[String]] { model(points).releases.map { [$0.day ?? "", $0.time, $0.remaining, $0.gain] } }
        XCTAssertEqual(columns(), [["", "13:30", "in 30 min", "+0.9%"],
                                   ["", "14:21", "in 1 hr 21 min", "+1.0%"],
                                   ["Thu 12/31", "00:00", "in 11 hr", "+0.7%"],
                                   ["Thu 12/31", "13:00", "in 1 day", "+0.8%"]])
        XCTAssertEqual(model(points).releases.map(\.spoken).first, "13:30, in 30 min, 0.9 percentage points more")
        XCTAssertEqual(model(points).releases.map(\.spoken).last,
                       "Thu 12/31 13:00, in 1 day, 0.8 percentage points more")
        read(as: .de)
        XCTAssertEqual(columns()[1], ["", "14:21", "in 1 Std. 21 Min.", "+1,0\u{00A0}%"])
        XCTAssertEqual(columns()[2][0], "Do. 31.12.")
        XCTAssertEqual(model(points).releases.first?.spoken, "13:30, in 30 Min., 0,9 Prozentpunkte mehr")
    }

    func testAColumnGoesWithTheClockAndWithoutANewRead() {
        let points = [(minutes: 0.0, free: 40.0), (30, 41), (60, 42)]
        XCTAssertEqual(model(points, at: 29).releases.map(\.remaining), ["in 1 min", "in 31 min"])
        XCTAssertEqual(model(points, at: 30).releases.map(\.time), ["14:00"])
        XCTAssertNil(model(points, at: 30).message)
        XCTAssertEqual(model(points, at: 60).message, "No release in the next 7 days.")
    }

    func testAMissingPreviewIsNotTheSameAsNoRelease() {
        let bare = Summary(free: 40, groups: [ProviderGroup("one", free: 40)])
        let unknown = "The next releases are not known right now."
        XCTAssertEqual(HeadModel(Reading(value: bare, fetchedAt: now), now: now).message, unknown)
        XCTAssertEqual(HeadModel(Reading(failed: true), now: now).message, unknown)
        XCTAssertEqual(HeadModel(Reading(), now: now).message, "Loading the subscriptions…")
        XCTAssertEqual(model([(0, 100), (60, 100)]).message, "No release in the next 7 days.")
    }

    // MARK: The figure and the providers

    func testTheFigureIsTheOneOfTheHubWithItsFullName() throws {
        let summary = try SummaryResponse.decode(summaryAnswer).summary()
        let model = HeadModel(Reading(value: summary, fetchedAt: now), now: now)
        XCTAssertEqual(model.figure, Figure("48.1"))
        XCTAssertEqual(model.share, 48.1)
        XCTAssertEqual(model.label, "Net free (DFX Workspace): 48.1% free")
        XCTAssertEqual(model.usable, "4 of 5 subscriptions usable")
        XCTAssertNil(model.asking)
        XCTAssertFalse(model.offline)
        let offline = HeadModel(Reading(value: summary, fetchedAt: now, failed: true), now: now)
        XCTAssertTrue(offline.offline)
        XCTAssertEqual(offline.figure, model.figure)
        let empty = HeadModel(Reading(), now: now)
        XCTAssertEqual(empty.figure, Figure("—"))
        XCTAssertEqual(empty.label, "Net free (DFX Workspace): —")
        XCTAssertNil(empty.share)
        XCTAssertNil(empty.usable)
        XCTAssertTrue(empty.tiles.isEmpty)
    }

    func testUsableCountsOfTheCountedAndActionNeededComesFromTheHub() throws {
        let text = String(decoding: summaryAnswer, as: UTF8.self)
            .replacingOccurrences(of: #""total":5,"usable":4,"#, with: #""total":5,"usable":4,"counted":4,"asking":2,"#)
            .replacingOccurrences(of: #""total":4,"usable":3,"#, with: #""total":4,"usable":0,"counted":3,"asking":1,"#)
        let summary = try SummaryResponse.decode(Data(text.utf8)).summary()
        let model = HeadModel(Reading(value: summary, fetchedAt: now), now: now)
        XCTAssertEqual(model.usable, "4 of 4 subscriptions usable")
        XCTAssertEqual(model.asking, "action needed: 2")
        XCTAssertEqual(model.tiles.map { [$0.name, $0.free, $0.usable ?? ""] },
                       [["two", "92%", "1 of 1 usable"], ["one", "33.5%", "0 of 3 usable"]])
        XCTAssertEqual(model.tiles.map(\.share), [92, 33.5])
    }

    func testOneProviderHasItsTileAndNothingCountedIsNotUsable() {
        let summary = Summary(free: nil, groups: [ProviderGroup("one", accounts: 0, free: nil)])
        let tiles = HeadModel(Reading(value: summary, fetchedAt: now), now: now).tiles
        XCTAssertEqual(tiles.map(\.name), ["one"])
        XCTAssertEqual(tiles.map(\.free), ["—"])
        XCTAssertEqual(tiles.map(\.share), [0])
        XCTAssertNil(tiles[0].usable)
        let many = Summary(free: 5, groups: (0..<12).map { ProviderGroup("provider-\($0)", free: 5) })
        XCTAssertEqual(HeadModel(Reading(value: many, fetchedAt: now), now: now).tiles.count, 10)
    }

    // MARK: What the card draws

    /// Both languages, every tenth and the whole numbers without a decimal.
    func testTheDigitsRollFromZeroToTheFigure() {
        for language in Reader.Language.allCases {
            read(as: language)
            for tenth in 0...1000 {
                let share = Double(tenth) / 10
                let model = model([(0, share)])
                let end = HeadPose(model, filled: true)
                XCTAssertEqual(model.figure.text(at: end.rows), Format.number(share))
                XCTAssertEqual(end.rows.count, model.figure.glyphs.count)
                XCTAssertTrue(end.rows.allSatisfy(Figure.rows.contains))
                XCTAssertEqual(Set(HeadPose(model, filled: false).rows), [0])
            }
        }
        XCTAssertEqual(model([(0, 49.6)]).figure.text(at: HeadPose(model([(0, 49.6)]), filled: false).rows), "00,0")
        XCTAssertEqual(Figure("—").text(at: HeadPose(HeadModel(Reading(), now: now), filled: true).rows), "—")
    }

    func testADigitKeepsItsWheelWhenAnotherOneComesOrGoes() {
        func places(_ number: String) -> [Double] { Figure(number).glyphs.map(\.place) }
        XCTAssertEqual(places("9.6"), [0, -0.5, -1])
        XCTAssertEqual(places("10.1"), [1, 0, -0.5, -1])
        XCTAssertEqual(places("49,6"), places("49.6"))
        XCTAssertEqual(places("100"), [2, 1, 0])
    }

    func testTheLightArcReachesToTheLastReleaseAtRestAndToTheOneUnderThePointer() {
        let model = model([(0, 49.6), (1, 50.5), (21, 51.3), (31, 51.8), (60, 52.4), (81, 52.6), (90, 60)])
        let rest = HeadPose(model, filled: true)
        XCTAssertEqual([rest.arc, rest.reach], [49.6, 52.6])
        XCTAssertEqual([rest.fill, rest.rail], [0, 0.8])
        XCTAssertEqual(rest.lit, 1)
        let poses = (0...4).map { HeadPose(model, filled: true, focus: $0) }
        XCTAssertEqual(poses.map(\.reach), [50.5, 51.3, 51.8, 52.4, 52.6])
        XCTAssertEqual(poses.map(\.fill), [0, 0.2, 0.4, 0.6, 0.8])
        XCTAssertEqual(poses.map(\.lit), [1, 2, 3, 4, 5])
        XCTAssertEqual(poses.map(\.rows), Array(repeating: rest.rows, count: 5), "the figure always means now")
        XCTAssertEqual(poses.map(\.arc), Array(repeating: 49.6, count: 5))
        XCTAssertEqual(HeadPose(model, filled: true, focus: 5), rest, "a release that has gone gives the rest state")
    }

    func testFewerReleasesKeepTheirPlaceFromTheLeftAndNoneLightsNothing() {
        let two = HeadPose(model([(0, 40), (30, 41), (60, 42)]), filled: true)
        XCTAssertEqual([two.rail, two.reach], [0.2, 42])
        XCTAssertEqual(HeadPose(model([(0, 40), (30, 41)]), filled: true).rail, 0)
        let none = HeadPose(model([(0, 40), (30, 40)]), filled: true)
        XCTAssertEqual([none.rail, none.fill, none.arc, none.reach], [0, 0, 40, 40])
        XCTAssertEqual(none.lit, 0)
        // The figure of the hub may already be above the preview: the light arc never ends inside the blue one.
        let summary = Summary(free: 45, groups: [ProviderGroup("one", free: 45, curve: curve([(0, 40), (30, 41)]))])
        XCTAssertEqual(HeadPose(HeadModel(Reading(value: summary, fetchedAt: now), now: now), filled: true).reach, 45)
    }

    func testTheCardStartsEmpty() {
        let start = HeadPose(model([(0, 49.6), (30, 50)]), filled: false)
        XCTAssertEqual([start.arc, start.reach], [0.01, 0.01])
        XCTAssertEqual(start.bars, [0])
        XCTAssertEqual(HeadPose(model([(0, 49.6), (30, 50)]), filled: true).bars, [49.6])
        XCTAssertEqual(HeadPose(model([(0, 0)]), filled: true).arc, 0.01, "nothing free still shows the round end")
    }

    // MARK: The motion

    func testThePageAndAnotherFigureStartTheMotion() {
        XCTAssertEqual(Motion.start(from: nil, to: 49.6, reduceMotion: false), .moves)
        XCTAssertEqual(Motion.start(from: 49.6, to: 50.5, reduceMotion: false), .moves)
        XCTAssertEqual(Motion.start(from: 49.6, to: nil, reduceMotion: false), .nothing)
        XCTAssertEqual(Motion.start(from: nil, to: nil, reduceMotion: false), .nothing)
    }

    func testReduceMotionGivesTheEndStateAtOnce() {
        XCTAssertEqual(Motion.start(from: nil, to: 49.6, reduceMotion: true), .atOnce)
        XCTAssertEqual(Motion.start(from: 49.6, to: 50.5, reduceMotion: true), .atOnce)
        XCTAssertEqual(Motion.start(from: 49.6, to: 49.6, reduceMotion: true), .nothing)
    }

    func testAnUnchangedReadStartsNoMotion() throws {
        let summary = try SummaryResponse.decode(summaryAnswer).summary()
        func state(read seconds: Double) -> (HeadModel, HeadPose, Motion.Cause) {
            let date = now.addingTimeInterval(seconds)
            let model = HeadModel(Reading(value: summary, fetchedAt: date), now: date)
            return (model, HeadPose(model, filled: true), Motion.Cause(filled: true, figure: model.figure, focus: nil))
        }
        let (first, again) = (state(read: 0), state(read: 600))
        XCTAssertEqual(Motion.start(from: first.0.share, to: again.0.share, reduceMotion: false), .nothing)
        XCTAssertEqual(first.1, again.1)
        XCTAssertEqual(first.2, again.2)
        // A figure that reads the same is no other figure.
        XCTAssertEqual(Motion.start(from: 49.61, to: 49.62, reduceMotion: false), .nothing)
        let other = Motion.Cause(filled: true, figure: Figure("48.2"), focus: nil)
        XCTAssertNotEqual(first.2, other)
    }

    func testTheMotionHasTheValuesOfTheDesign() {
        XCTAssertEqual([Motion.stiffness, Motion.damping, Motion.roll, Motion.rail, Motion.dot, Motion.rise,
                        Motion.distance, Motion.wait], [230, 24, 0.7, 0.5, 0.24, 0.42, 12, 0.1])
        XCTAssertTrue(Motion.curve == (0.2, 0.72, 0.2, 1))
        for (column, delay) in [0, 0.06, 0.12, 0.18, 0.24].enumerated() {
            XCTAssertEqual(Motion.delay(column), delay, accuracy: 1e-9)
        }
    }
}
