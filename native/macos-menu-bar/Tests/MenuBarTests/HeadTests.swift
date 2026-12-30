import XCTest
@testable import MenuBar

final class HeadTests: XCTestCase {
    /// 13:00 on a Wednesday in the zone of the reader.
    private let now = HubTime.parse("2026-12-30T12:00:00Z")!

    override func setUp() { read(as: .en) }

    private typealias Step = (minutes: Double, gain: Double, free: Double)

    private func model(_ free: Double?, _ steps: [Step]? = [], at minutes: Double = 0) -> HeadModel {
        let releases = steps?.map {
            Overview.Release(date: now.addingTimeInterval($0.minutes * 60), gain: $0.gain, free: $0.free)
        }
        let summary = Summary(free: free, groups: [ProviderGroup("one", free: free)],
                              overview: .sample(at: now, releases: releases))
        return HeadModel(Reading(value: summary, fetchedAt: now), now: now.addingTimeInterval(minutes * 60))
    }

    // MARK: The releases

    func testAColumnNamesItsDayOnlyWhenItIsNotTodayAndSaysPercentagePoints() {
        let steps: [Step] = [(30, 0.9, 49.5), (81, 1, 50.5), (660, 0.7, 51.2), (1440, 0.8, 52)]
        func columns() -> [[String]] { model(48.6, steps).releases.map { [$0.day ?? "", $0.time, $0.remaining, $0.gain] } }
        XCTAssertEqual(columns(), [["", "13:30", "in 30 min", "+0.9%"],
                                   ["", "14:21", "in 1 hr 21 min", "+1.0%"],
                                   ["Thu 12/31", "00:00", "in 11 hr", "+0.7%"],
                                   ["Thu 12/31", "13:00", "in 1 day", "+0.8%"]])
        let spoken = model(48.6, steps).releases.map(\.spoken)
        XCTAssertEqual(spoken.first, "13:30, in 30 min, 0.9 percentage points more")
        XCTAssertEqual(spoken.last, "Thu 12/31 13:00, in 1 day, 0.8 percentage points more")
        read(as: .de)
        XCTAssertEqual(columns()[1], ["", "14:21", "in 1 Std. 21 Min.", "+1,0\u{00A0}%"])
        XCTAssertEqual(columns()[2][0], "Do. 31.12.")
        XCTAssertEqual(model(48.6, steps).releases.first?.spoken, "13:30, in 30 Min., 0,9 Prozentpunkte mehr")
    }

    func testAColumnGoesWithTheClockAndTheOthersStayAsTheHubSentThem() {
        let steps: [Step] = [(30, 5, 41), (60, 6, 42)]
        XCTAssertEqual(model(40, steps, at: 29).releases.map(\.remaining), ["in 1 min", "in 31 min"])
        let later = model(40, steps, at: 30)
        XCTAssertEqual(later.releases.map(\.time), ["14:00"])
        XCTAssertEqual(later.releases.map(\.gain), ["+6.0%"])
        XCTAssertEqual(later.releases.map(\.share), [42])
        XCTAssertNil(later.message)
        XCTAssertEqual(model(40, steps, at: 60).message, "The next releases are not known right now.",
                       "what comes after the last one the hub sent is not known here")
    }

    func testMissingReleasesAreNotTheSameAsNoRelease() {
        let unknown = "The next releases are not known right now."
        XCTAssertEqual(model(40, nil).message, unknown)
        XCTAssertEqual(HeadModel(Reading(value: Summary(free: 40), fetchedAt: now), now: now).message, unknown)
        XCTAssertEqual(HeadModel(Reading(failed: true), now: now).message, unknown)
        XCTAssertEqual(HeadModel(Reading(), now: now).message, "Loading the subscriptions…")
        XCTAssertEqual(model(100).message, "No release in the next 7 days.")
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
        let summary = Summary(free: nil, groups: [ProviderGroup("one", total: 0, free: nil)])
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
                let model = model(share)
                let end = HeadPose(model, filled: true)
                XCTAssertEqual(model.figure.text(at: end.rows), Format.number(share))
                XCTAssertEqual(end.rows.count, model.figure.glyphs.count)
                XCTAssertTrue(end.rows.allSatisfy(Figure.rows.contains))
                XCTAssertEqual(Set(HeadPose(model, filled: false).rows), [0])
            }
        }
        XCTAssertEqual(model(49.6).figure.text(at: HeadPose(model(49.6), filled: false).rows), "00,0")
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
        let model = model(49.6, [(1, 0.9, 50.5), (21, 0.8, 51.3), (31, 0.5, 51.8), (60, 0.6, 52.4), (81, 0.2, 52.6)])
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
        let two = HeadPose(model(40, [(30, 1, 41), (60, 1, 42)]), filled: true)
        XCTAssertEqual([two.rail, two.reach], [0.2, 42])
        XCTAssertEqual(HeadPose(model(40, [(30, 1, 41)]), filled: true).rail, 0)
        let none = HeadPose(model(40), filled: true)
        XCTAssertEqual([none.rail, none.fill, none.arc, none.reach], [0, 0, 40, 40])
        XCTAssertEqual(none.lit, 0)
        // The figure may already be above the releases, which the hub keeps a little longer: the light arc never ends
        // inside the blue one.
        XCTAssertEqual(HeadPose(model(45, [(30, 1, 41)]), filled: true).reach, 45)
    }

    func testTheCardStartsEmpty() {
        let model = model(49.6, [(30, 0.4, 50)])
        let start = HeadPose(model, filled: false)
        XCTAssertEqual([start.arc, start.reach], [0.01, 0.01])
        XCTAssertEqual(start.bars, [0])
        XCTAssertEqual(HeadPose(model, filled: true).bars, [49.6])
        XCTAssertEqual(HeadPose(self.model(0), filled: true).arc, 0.01, "nothing free still shows the round end")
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
