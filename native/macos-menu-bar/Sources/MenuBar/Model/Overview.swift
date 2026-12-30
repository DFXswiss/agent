import Foundation

/// The figures the hub keeps for a small view: the field `overview` of `GET /v1/me/subscriptions/summary` (ADR-4570).
/// The app shows them as they are and computes none of them. An older hub does not send the field, and a malformed one
/// counts as missing: then the app leaves these parts out and says so.
struct Overview: Sendable {
    /// A coming step upwards of net free over all providers, if nothing more is used.
    struct Release: Equatable, Sendable {
        let date: Date
        /// How many percentage points it adds to the share before it.
        let gain: Double
        /// The share that is free afterwards.
        let free: Double
    }

    struct Urgency: Equatable, Sendable {
        /// The paused urgencies in the order of the hub.
        var paused: [String] = []
        /// The lowest free share of the organizations that wait for one.
        var lowest: Double?
        var lowRunsAgain: Date?
    }

    /// The sums of the tokens, in the days of the hub.
    struct Tokens: Sendable {
        struct Sum: Sendable {
            /// Nothing for all providers together.
            let provider: String?
            let today: Double
            let average: Double
        }

        /// How many days the chart shows, today as the last one.
        static let days = 7

        let zone: TimeZone
        /// The midnight today began with.
        let today: Date
        let prepared: Bool
        let sums: [Sum]

        func sum(_ provider: String?) -> Sum? { sums.first { $0.provider == provider } }

        var calendar: Calendar {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = zone
            return calendar
        }

        /// The midnight the first day of the chart begins with.
        var first: Date { day(1 - Self.days) }
        func day(_ offset: Int) -> Date { calendar.date(byAdding: .day, value: offset, to: today) ?? today }
    }

    /// The next ones, or nothing while the hub does not know them.
    let releases: [Release]?
    /// How many subscriptions stand in each tenth of the scale of net free.
    let tenths: [Int]
    let urgency: Urgency
    let tokens: Tokens
}

extension Overview: Decodable {
    private struct Wire: Decodable {
        struct Release: Decodable {
            let at: String
            let gainPercent, freePercent: Double
        }
        struct Urgency: Decodable {
            let paused: [String]
            let lowestFreePercent: Double?
            let lowRunsAgainAt: String?
        }
        struct Tokens: Decodable {
            struct Sum: Decodable {
                let provider: String?
                let today, average: Double
            }
            let zone, day: String
            let prepared: Bool
            let providers: [Sum]
        }
        let releases: [Release]?
        let tenths: [Int]
        let urgency: Urgency
        let tokens: Tokens
    }

    init(from decoder: Decoder) throws {
        let wire = try Wire(from: decoder)
        func time(_ text: String) throws -> Date {
            guard let date = HubTime.parse(text) else { throw ReadError.badResponse }
            return date
        }
        guard wire.tenths.count == 10, wire.tenths.allSatisfy({ $0 >= 0 }),
              wire.tokens.providers.allSatisfy({ $0.today >= 0 && $0.average >= 0 }),
              let zone = TimeZone(identifier: wire.tokens.zone),
              let today = Self.midnight(wire.tokens.day, in: zone) else { throw ReadError.badResponse }
        releases = try wire.releases?.map { Release(date: try time($0.at), gain: $0.gainPercent, free: $0.freePercent) }
        tenths = wire.tenths
        urgency = Urgency(paused: wire.urgency.paused, lowest: wire.urgency.lowestFreePercent.asPercent,
                          lowRunsAgain: try wire.urgency.lowRunsAgainAt.map(time))
        tokens = Tokens(zone: zone, today: today, prepared: wire.tokens.prepared,
                        sums: wire.tokens.providers.map {
                            Tokens.Sum(provider: $0.provider, today: $0.today, average: $0.average)
                        })
    }

    /// The midnight a day such as `2026-12-30` begins with.
    static func midnight(_ day: String, in zone: TimeZone) -> Date? {
        let parts = day.split(separator: "-").map { Int($0) }
        guard parts.count == 3, let year = parts[0], let month = parts[1], let number = parts[2] else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let fields = DateComponents(year: year, month: month, day: number)
        guard let date = calendar.date(from: fields),
              calendar.dateComponents([.year, .month, .day], from: date) == fields else { return nil }
        return calendar.startOfDay(for: date)
    }
}
