import XCTest
@testable import MenuBar

extension XCTestCase {
    func isolatedDefaults() -> UserDefaults {
        let suite = "MenuBarTests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        addTeardownBlock { UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite) }
        return defaults
    }

    /// Texts and days do not depend on the machine that runs the tests.
    func read(as language: Reader.Language, zone: String = "Europe/Zurich") {
        let before = (Reader.language, Reader.zone)
        Reader.language = language
        Reader.zone = TimeZone(identifier: zone)!
        addTeardownBlock { (Reader.language, Reader.zone) = before }
    }
}

/// Most tests read with one pairing and only some of the parts.
extension AgentReading {
    func fetchPairing() async throws -> String { "agent" }
    func fetchTokenUse(_ days: Overview.Tokens) async throws -> TokenUse { throw ReadError.badResponse }
    func fetchPeople(_ period: UsagePeriod) async throws -> People { throw ReadError.badResponse }
    func fetchQuestions() async throws -> Questions { Questions() }
    func fetchTasks(_ query: TaskQuery, limit: Int) async throws -> [TaskSection] { [] }
    func fetchMore(_ query: TaskQuery, of section: TaskSection) async throws -> TaskSection { section }
}

extension ProviderGroup {
    init(_ provider: String, total: Int = 3, free: Double?) {
        self.init(provider: provider, total: total, usable: total, free: free)
    }
}

extension Summary {
    init(free: Double?, groups: [ProviderGroup] = [], overview: Overview? = nil) {
        self.init(free: free, total: 0, usable: 0, groups: groups, overview: overview)
    }
}

extension Overview {
    /// The figures of a hub at a time, everything free unless the test says otherwise.
    static func sample(at now: Date = Date(), releases: [Release]? = [], urgency: Urgency = Urgency(),
                       zone: String = "Europe/Zurich", prepared: Bool = true, sums: [Tokens.Sum] = []) -> Overview {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: zone)!
        return Overview(releases: releases, tenths: [0, 0, 1, 0, 0, 0, 0, 0, 0, 4], urgency: urgency,
                        tokens: Tokens(zone: calendar.timeZone, today: calendar.startOfDay(for: now),
                                       prepared: prepared, sums: sums))
    }
}

/// An answer with two invented providers. Its figures do not add up on purpose: a test that sees another figure than
/// the one written here has found one the app computed.
let summaryAnswer = Data(#"""
{"ok":true,"answer":{"at":"2026-12-28T11:41:21.655Z","urgency_holds":{"orgs":[{"org_id":"a","held":2,"general":1.5}],
"thresholds":{"high":3.0,"low":10.0,"normal":6.0}},
"overview":{"at":"2026-12-28T11:41:00.000Z",
"releases":[{"at":"2026-12-28T12:30:00.000Z","gain_percent":0.4,"free_percent":61.0},
{"at":"2026-12-29T07:00:00.000Z","gain_percent":9.9,"free_percent":62.5}],
"tenths":[7,0,0,1,0,0,0,0,0,2],
"urgency":{"paused":["normal"],"lowest_free_percent":77.7,"low_runs_again_at":"2026-12-30T08:00:00.000Z"},
"tokens":{"zone":"Europe/Zurich","day":"2026-12-28","prepared":true,"providers":[
{"provider":null,"today":1000,"average":2000},{"provider":"one","today":3000,"average":4000}]}},
"general":{"preview":{"x":["2026-12-28T11:41:21.656Z","2026-12-29T07:00:00.000Z","2026-12-31T15:00:00.000Z"],
"lines":[{"category":"workspace","provider":"one","values":[33.5,50.2,76.0]},{"category":"workspace","provider":"two","values":[92.0,92.0,95.0]}]},
"sections":[{"category":"other","headline":{"free_percent":99},"groups":[]},
{"category":"workspace","total":5,"usable":4,"headline":{"accounts":4,"free_percent":48.1},
"subscriptions":[{"key":"a","free_percent":48.0},{"key":"b","free_percent":40.0},{"key":"c","free_percent":null}],
"groups":[{"provider":"two","total":1,"usable":1,"headline":{"accounts":1,"free_percent":92.0}},
{"provider":"one","total":4,"usable":3,"headline":{"accounts":3,"free_percent":33.5}}]}]}}}
"""#.utf8)
