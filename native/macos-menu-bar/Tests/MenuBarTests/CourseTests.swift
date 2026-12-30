import XCTest
@testable import MenuBar

private let historyJSON = #"""
{"ok":true,"answer":{"general":{"history":{
  "since":"2026-03-29T20:00:00.000Z","until":"2026-03-30T02:00:00.000Z","step":7200,
  "x":["2026-03-29T20:00:00.000Z","2026-03-29T22:00:00.000Z","2026-03-30T00:00:00.000Z"],
  "lines":[{"category":"workspace","provider":"one","values":[20,30,null]},
           {"category":"workspace","provider":"two","values":[80,null,null]},
           {"category":"other","provider":"one","values":[99,99,99]}]}}}}
"""#

private let hoursJSON = #"""
{"ok":true,"answer":{"hours":[{"start":"2026-03-29T21:00:00.000Z","tokens":100},
                              {"start":"2026-03-29T22:00:00.000Z","tokens":350},
                              {"start":"2026-03-29T23:00:00.000Z","tokens":15}],
  "lines":[{"category":"workspace","provider":"one","tokens":[100,300,null]},
           {"category":"workspace","provider":"two","tokens":[null,50,15]},
           {"category":"other","provider":"two","tokens":[10,20,30]}],"prepared":false}}
"""#

private actor CourseScript {
    private(set) var paths: [String] = []
    func run(_ arguments: [String]) throws -> Data {
        guard arguments.count == 3, arguments.prefix(2).elementsEqual(["api", "GET"]) else {
            throw ReadError.badResponse
        }
        paths.append(arguments[2])
        switch paths.count {
        case 2: return Data(historyJSON.utf8)
        case 4: return Data(hoursJSON.utf8)
        default: return Data(#"{"ok":true,"answer":{"order":{"id":"a&b"}}}"#.utf8)
        }
    }
}

final class CourseTests: XCTestCase {
    override func setUp() { read(as: .en) }

    private func answer(_ text: String) throws -> CourseResponse { try CourseResponse.decode(Data(text.utf8)) }

    func testLineOfAllProvidersUsesOnlyMeasuredWeightsAndIgnoresOtherCategories() throws {
        let course = try answer(historyJSON).course()
        let groups = [ProviderGroup("one", accounts: 3, free: nil), ProviderGroup("two", accounts: 1, free: nil)]
        XCTAssertEqual(course.readings(provider: nil, groups: groups), [35, 30, nil])
        XCTAssertEqual(course.readings(provider: "two", groups: groups), [80, nil, nil])
        XCTAssertEqual(course.readings(provider: "three", groups: groups), [nil, nil, nil])
        XCTAssertEqual(course.readings(provider: nil, groups: [ProviderGroup("one", accounts: 0, free: nil)]),
                       [nil, nil, nil])
        XCTAssertEqual(course.dates.count, 3)
        XCTAssertTrue(course.prepared)
    }

    func testCourseWithPagesOrValuesToComeIsNotPrepared() throws {
        func prepared(_ page: String) throws -> Bool {
            try answer(String(historyJSON.dropLast(2)) + #","history_page":\#(page)}}"#).course().prepared
        }
        XCTAssertTrue(try prepared(#"{"next":null}"#))
        XCTAssertTrue(try prepared(#"{"next":null,"prepared":true}"#))
        XCTAssertFalse(try prepared(#"{"next":"abc","prepared":true}"#))
        XCTAssertFalse(try prepared(#"{"next":null,"prepared":false}"#))
    }

    func testBadHistoryAndUsageRaiseBadResponse() {
        func invalid(_ error: Error) {
            guard case ReadError.badResponse = error else { return XCTFail("Expected badResponse") }
        }
        for data in ["{}", hoursJSON, historyJSON.replacingOccurrences(of: "20,30,null", with: "20,30"),
                     historyJSON.replacingOccurrences(of: "80,null,null", with: "101,null,null"),
                     historyJSON.replacingOccurrences(of: "20,30,null", with: "-1,30,null"),
                     historyJSON.replacingOccurrences(of: #""provider":"two""#, with: #""provider":"one""#),
                     historyJSON.replacingOccurrences(of: "2026-03-29T22", with: "2026-03-29T19"),
                     historyJSON.replacingOccurrences(of: "2026-03-29T22", with: "2026-03-29T21"),
                     historyJSON.replacingOccurrences(of: "2026-03-29T22:00:00.000Z", with: "yesterday"),
                     historyJSON.replacingOccurrences(of: #""step":7200"#, with: #""step":3600"#)] {
            XCTAssertThrowsError(try answer(data).course()) { invalid($0) }
        }
        for data in ["{}", historyJSON, hoursJSON.replacingOccurrences(of: "100,300,null", with: "100,300"),
                     hoursJSON.replacingOccurrences(of: "50,15", with: "50,-1"),
                     hoursJSON.replacingOccurrences(of: "false", with: "null")] {
            XCTAssertThrowsError(try answer(data).usage()) { invalid($0) }
        }
    }

    func testMidnightOfTheReaderSplitsTokensAndTodayIsNotInTheAverage() throws {
        var course = try answer(historyJSON).course()
        let now = try XCTUnwrap(HubTime.parse("2026-03-30T00:00:00Z"))
        XCTAssertNil(course.tokensPerDay(provider: nil, now: now))
        course.usage = try answer(hoursJSON).usage()
        let days = try XCTUnwrap(course.tokensPerDay(provider: nil, now: now))
        XCTAssertEqual(days.count, 8)
        XCTAssertEqual(days.suffix(2).map(\.tokens), [100, 365])
        XCTAssertEqual(days.last?.day.timeIntervalSince(days[6].day), 23 * 3600)
        XCTAssertEqual(Course.average(days), 100.0 / 7, accuracy: 1e-8)
        XCTAssertEqual(course.tokensPerDay(provider: "two", now: now)?.last?.tokens, 65)
        XCTAssertEqual(course.tokensPerDay(provider: "one", now: now)?.last?.tokens, 300)
        XCTAssertNil(course.tokensPerDay(provider: "three", now: now))
        XCTAssertEqual(course.usage?.prepared, false)
    }

    func testHoursOfTheChartKeepTheOrderOfTheProvidersAndStayInItsTime() throws {
        var course = try answer(historyJSON).course()
        let start = try XCTUnwrap(HubTime.parse("2026-03-29T22:00:00Z"))
        let end = start.addingTimeInterval(5400)
        XCTAssertNil(course.tokensPerHour(providers: ["one"], from: start, now: end))
        course.usage = try answer(hoursJSON).usage()
        let parts = try XCTUnwrap(course.tokensPerHour(providers: ["two", "one"], from: start, now: end))
        let next = start.addingTimeInterval(3600)
        XCTAssertEqual(parts, [.init(hour: start, provider: "two", tokens: 50),
                               .init(hour: start, provider: "one", tokens: 300),
                               .init(hour: next, provider: "two", tokens: 15)])
        XCTAssertEqual(course.tokensPerHour(providers: ["one"], from: .distantPast, now: start)?.map(\.tokens), [100, 300])
        XCTAssertNil(course.tokensPerHour(providers: ["three"], from: start, now: end))
        XCTAssertEqual(Course.parts(parts, at: next.addingTimeInterval(-1)).map(\.tokens), [50, 300])
        XCTAssertEqual(Course.parts(parts, at: next).map(\.tokens), [15])
        XCTAssertEqual(Course.parts(parts, at: start.addingTimeInterval(-1)), [])
    }

    func testBothOrdersRepeatEncodedQueriesAcrossTheSummerTimeChange() async throws {
        let now = try XCTUnwrap(HubTime.parse("2026-03-30T00:00:00Z"))
        let script = CourseScript()
        let client = AgentClient(run: { try await script.run($0) }, now: { now }, sleep: { _ in })
        let course = try await client.fetchCourse()
        XCTAssertEqual(course.values["one"], [20, 30, nil])
        XCTAssertEqual(course.usage?.tokens["two"], [nil, 50, 15])
        let history = "/v1/me/subscriptions/summary?since=2026-03-02T02%3A00%3A00.000Z&until=2026-03-30T02%3A00%3A00.000Z&step=7200"
        let usage = "/v1/me/subscriptions/usage/hours?since=2026-03-22T23%3A00%3A00.000Z"
        let paths = await script.paths
        XCTAssertEqual(paths, [history, history + "&order=a%26b", usage, usage + "&order=a%26b"])
    }

    func testMissingUsageRetainsHistory() async throws {
        let client = AgentClient(run: { arguments in
            if arguments.last?.contains("/usage/hours") == true { throw ReadError.timeout }
            return Data(historyJSON.utf8)
        }, sleep: { _ in })
        let course = try await client.fetchCourse()
        XCTAssertEqual(course.dates.count, 3)
        XCTAssertNil(course.usage)
    }
}
