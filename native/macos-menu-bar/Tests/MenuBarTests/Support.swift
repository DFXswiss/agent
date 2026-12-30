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

/// Most tests read with one pairing.
extension AgentReading {
    func fetchPairing() async throws -> String { "agent" }
}

extension ProviderGroup {
    init(_ provider: String, accounts: Int = 3, free: Double?, curve: FreeCurve? = nil) {
        self.init(provider: provider, total: accounts, usable: accounts, accounts: accounts, free: free,
                  subscriptions: [], curve: curve)
    }
}

extension Summary {
    init(free: Double?, groups: [ProviderGroup] = [], thresholds: [String: Double]? = nil,
         organizationFree: Double? = nil) {
        self.init(free: free, total: 0, usable: 0, subscriptions: [], groups: groups, thresholds: thresholds,
                  organizationFree: organizationFree)
    }
}

/// An answer with two invented providers.
let summaryAnswer = Data(#"""
{"ok":true,"answer":{"at":"2026-12-28T11:41:21.655Z","urgency_holds":{"orgs":[],"thresholds":{"high":3.0,"low":10.0,"normal":6.0}},
"general":{"preview":{"x":["2026-12-28T11:41:21.656Z","2026-12-29T07:00:00.000Z","2026-12-31T15:00:00.000Z","2027-01-03T08:00:00.000Z"],
"lines":[{"category":"other","provider":"one","values":[100,100,100,100]},
{"category":"workspace","provider":"one","values":[33.5,50.2,76.0,100.0]},{"category":"workspace","provider":"two","values":[92.0,92.0,95.0,100.0]}]},
"sections":[{"category":"other","headline":{"free_percent":99},"groups":[]},
{"category":"workspace","total":5,"usable":4,"headline":{"accounts":4,"free_percent":48.1},
"subscriptions":[{"key":"a","free_percent":48.0},{"key":"b","free_percent":40.0},{"key":"c","free_percent":12.5},{"key":"d","free_percent":null},{"key":"e","free_percent":92.0}],
"groups":[{"provider":"two","total":1,"usable":1,"headline":{"accounts":1,"free_percent":92.0},"subscriptions":[{"key":"e","free_percent":92.0}]},
{"provider":"one","total":4,"usable":3,"headline":{"accounts":3,"free_percent":33.5},"subscriptions":[{"key":"a","free_percent":48.0},{"key":"b","free_percent":40.0},{"key":"c","free_percent":12.5},{"key":"d","free_percent":null}]}]}]}}}
"""#.utf8)
