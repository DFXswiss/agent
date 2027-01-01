import XCTest
@testable import MenuBar

final class TextsTests: XCTestCase {
    private let now = HubTime.parse("2026-12-30T12:00:00Z")!

    func testEveryKeyHasATextInBothLanguagesAndNoTextIsUnused() {
        XCTAssertEqual(Set(Texts.catalog.keys), Set(TextKey.allCases.map(\.rawValue)))
        for key in TextKey.allCases {
            for language in Reader.Language.allCases {
                XCTAssertFalse((Texts.catalog[key.rawValue]?[language.rawValue] ?? "").isEmpty, key.rawValue)
            }
        }
    }

    func testLanguageFollowsTheFirstLanguageOfTheSystem() {
        XCTAssertEqual(Reader.preferred(["de-CH", "en"]), .de)
        XCTAssertEqual(Reader.preferred(["en-GB", "de"]), .en)
        XCTAssertEqual(Reader.preferred(["fr-CH", "de"]), .en)
        XCTAssertEqual(Reader.preferred([]), .en)
    }

    func testValuesAreFilledIn() {
        read(as: .en)
        XCTAssertEqual(t(.usable, ["n": "1", "total": "2"]), "1 of 2 subscriptions usable")
        read(as: .de)
        XCTAssertEqual(t(.usable, ["n": "1", "total": "2"]), "1 von 2 Abos nutzbar")
        XCTAssertEqual(["low", "normal", "high", "urgent", "other"].map(urgencyName),
                       ["Niedrig", "Normal", "Hoch", "Dringend", "other"])
        XCTAssertEqual(WindowPage.allCases.map(\.title), ["Meine Abos", "Tasks", "Einstellungen"])
        XCTAssertEqual(TaskSituation.allCases.map(\.label),
                       ["Wartet auf Antwort", "Bei einer Person", "Läuft", "Läuft von selbst weiter", "Nicht bekannt",
                        "Steckt fest"])
    }

    func testNumbersAreWrittenAsTheWebClientWritesThem() {
        read(as: .en)
        XCTAssertEqual(Format.percent(48.1), "48.1%")
        XCTAssertEqual(Format.percent(48.0), "48%")
        XCTAssertEqual(Format.wholePercent(48.6), "49%")
        XCTAssertEqual([48.1, 48, nil, 101].map(Format.number), ["48.1", "48", "—", "—"])
        XCTAssertEqual([nil, -1, 101, .nan].map(Format.percent), ["—", "—", "—", "—"])
        XCTAssertEqual([32.7e9, 96.6e6, 950].map(Format.compact), ["32.7B", "96.6M", "950"])
        XCTAssertEqual(Format.count(1000), "1,000")
        XCTAssertEqual(Format.count(nil), "—")
        read(as: .de)
        XCTAssertEqual(Format.percent(48.1), "48,1\u{00A0}%")
        XCTAssertEqual([32.7e9, 96.6e6].map { Format.compact($0).replacingOccurrences(of: "\u{00A0}", with: " ") },
                       ["32,7 Mrd.", "96,6 Mio."])
        XCTAssertEqual(Format.count(1000), "1.000")
    }

    func testAgesAreWrittenAsTheWebClientWritesThem() {
        let minute = 60.0, hour = 3600.0, day = 86400.0
        let ages = [30, 5 * minute, hour, 23 * hour, day, 2 * day, 3 * day, 7 * day, 14 * day, 30 * day, 60 * day,
                    365 * day, 730 * day]
        func words() -> [String] { ages.map { Format.age(now.addingTimeInterval(-$0), now: now) } }
        read(as: .en)
        XCTAssertEqual(words(), ["now", "5 min ago", "1 h ago", "23 h ago", "yesterday", "2 days ago", "3 days ago",
                                 "last wk.", "2 wk. ago", "last mo.", "2 mo. ago", "last yr.", "2 yr. ago"])
        read(as: .de)
        XCTAssertEqual(words(), ["jetzt", "vor 5 Min.", "vor 1 Std.", "vor 23 Std.", "gestern", "vorgestern",
                                 "vor 3 Tagen", "letzte Woche", "vor 2 Wochen", "letzten Monat", "vor 2 Monaten",
                                 "letztes Jahr", "vor 2 Jahren"])
        XCTAssertEqual(Format.age(nil, now: now), "—")
    }

    func testClockNamesTheDayInTheZoneOfTheReader() {
        func words() -> [String] {
            [0, 1, 2, -1, 7].map { Format.dayClock(now.addingTimeInterval($0 * 86400), now: now) }
        }
        read(as: .en)
        XCTAssertEqual(words(), ["13:00", "Tomorrow 13:00", "Fri 13:00", "Tue 13:00", "01/06/2027 13:00"])
        XCTAssertEqual(Format.day(now), "Wed 12/30")
        let tokyo = TimeZone(identifier: "Asia/Tokyo")!
        XCTAssertEqual(Format.day(now.addingTimeInterval(4 * 3600), in: tokyo), "Thu 12/31")
        XCTAssertEqual(Format.dayClock(now, now: now, in: tokyo), "21:00")
        XCTAssertEqual(Format.asOf(now, offline: false, now: now), "As of 13:00")
        XCTAssertEqual(Format.asOf(now.addingTimeInterval(-86400), offline: false, now: now), "As of Tue 13:00")
        XCTAssertEqual(Format.asOf(now, offline: true, now: now), "Offline · As of 13:00")
        XCTAssertEqual(Format.asOf(nil, offline: true, now: now), "Offline")
        XCTAssertEqual(Format.asOf(nil, offline: false, now: now), "Loading…")
        read(as: .de, zone: "UTC")
        XCTAssertEqual(words(), ["12:00", "Morgen 12:00", "Fr. 12:00", "Di. 12:00", "06.01.2027 12:00"])
        XCTAssertEqual(Format.day(now), "Mi. 30.12.")
    }

    func testAGainKeepsItsDecimal() {
        read(as: .en)
        XCTAssertEqual(Format.fixedPercent(50), "50.0%")
        XCTAssertEqual([1, 0.94, 12.25].map(Format.points), ["1.0", "0.9", "12.2"])
        read(as: .de)
        XCTAssertEqual(Format.fixedPercent(50), "50,0\u{00A0}%")
        XCTAssertEqual(Format.points(1), "1,0")
    }

    func testTimeLeftNamesItsTwoLargestUnits() {
        let minute = 60.0, hour = 3600.0, day = 86400.0
        let spans = [1, minute, 61, hour, 2 * hour + 14 * minute, day - 30, day + 5 * minute, 2 * day + 3 * hour]
        func words() -> [String] { spans.map { Format.until(now.addingTimeInterval($0), now: now) } }
        read(as: .en)
        XCTAssertEqual(words(), ["in 1 min", "in 1 min", "in 2 min", "in 1 hr", "in 2 hr 14 min", "in 1 day",
                                 "in 1 day", "in 2 days 3 hr"])
        XCTAssertEqual(Format.until(now, now: now), "now")
        read(as: .de)
        XCTAssertEqual(words().suffix(2), ["in 1 Tag", "in 2 Tage 3 Std."])
    }

    func testTimesOfTheHubWithAndWithoutFractions() {
        XCTAssertEqual(HubTime.parse("1970-01-01T00:00:01.500Z"), Date(timeIntervalSince1970: 1.5))
        XCTAssertEqual(HubTime.parse("1970-01-01T00:00:01Z"), Date(timeIntervalSince1970: 1))
        XCTAssertNil(HubTime.parse("today"))
        XCTAssertEqual(HubTime.query(Date(timeIntervalSince1970: 1)), "1970-01-01T00%3A00%3A01.000Z")
    }

    func testNamesOfTheProvidersComeFromTheRegistry() {
        XCTAssertFalse(Kinds.shared.kinds.isEmpty)
        for kind in Kinds.shared.kinds { XCTAssertEqual(Kinds.shared.name(kind.family), kind.name) }
        XCTAssertEqual(Kinds.shared.name("later"), "later")
    }

    func testBundledFileIsMissingWithoutABundleAndTheRepositoryServes() {
        XCTAssertNil(Resources.data("missing.json", source: Resources.package.appendingPathComponent("missing.json")))
        XCTAssertNotNil(Resources.data("kinds.json", source: Kinds.source))
    }
}
