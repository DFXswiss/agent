import Foundation

/// The tokens of every hour since a midnight seven days ago, a line per provider, as the hub counts them.
struct TokenUse: Sendable {
    let hours: [Date]
    let tokens: [String: [Int?]]
    /// The hub has added up every hour. Until then older ones may be missing.
    var prepared = true

    struct Day: Equatable {
        let day: Date
        let tokens: Int
    }

    /// The tokens of one provider in one hour.
    struct HourPart: Equatable {
        let hour: Date
        let provider: String
        let tokens: Int
    }

    /// The hours of the chart from `start` until `now`, a part per provider in the order of `providers`.
    func perHour(providers: [String], from start: Date, now: Date) -> [HourPart] {
        hours.enumerated().filter { $0.element >= start && $0.element <= now }.flatMap { index, hour in
            providers.compactMap { provider in
                guard let line = tokens[provider], line.indices.contains(index), let count = line[index],
                      count > 0 else { return nil }
                return HourPart(hour: hour, provider: provider, tokens: count)
            }
        }
    }

    /// The parts of the hour a time lies in.
    static func parts(_ parts: [HourPart], at date: Date) -> [HourPart] {
        parts.filter { $0.hour <= date && date < $0.hour.addingTimeInterval(3600) }
    }

    /// The tokens of the last seven days and of today, by the days of the reader. The hub counts per hour and sends
    /// no line for a provider nobody used.
    func perDay(provider: String?, now: Date) -> [Day]? {
        let lines = tokens.filter { provider == nil || $0.key == provider }
        guard lines.isEmpty || lines.values.contains(where: { $0.contains(where: { $0 != nil }) }) else { return nil }
        let calendar = Reader.calendar
        let today = calendar.startOfDay(for: now)
        let days = (-7...0).compactMap { calendar.date(byAdding: .day, value: $0, to: today) }
        var totals = Dictionary(uniqueKeysWithValues: days.map { ($0, 0) })
        for (index, hour) in hours.enumerated() where hour <= now {
            let day = calendar.startOfDay(for: hour)
            guard var sum = totals[day] else { continue }
            for line in lines.values {
                guard line.indices.contains(index) else { return nil }
                guard let count = line[index] else { continue }
                let addition = sum.addingReportingOverflow(count)
                guard !addition.overflow else { return nil }
                sum = addition.partialValue
            }
            totals[day] = sum
        }
        return days.compactMap { day in totals[day].map { Day(day: day, tokens: $0) } }
    }

    /// The mean of the whole days: today is not over and does not count.
    static func average(_ days: [Day]) -> Double {
        days.dropLast().reduce(0.0) { $0 + Double($1.tokens) } / 7
    }
}

struct TokenUseResponse: Decodable {
    let ok: Bool
    let answer: Answer

    struct Answer: Decodable {
        let order: SummaryResponse.Order?
        let hours: [Hour]?
        let lines: [Line]?
        let prepared: Bool?
    }
    struct Hour: Decodable {
        let start: String
        let tokens: Int
    }
    struct Line: Decodable {
        let category: String
        let provider: String?
        let tokens: [Int?]?
    }

    static func decode(_ data: Data) throws -> Self {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let response = try? decoder.decode(Self.self, from: data), response.ok else {
            throw ReadError.badResponse
        }
        return response
    }

    func tokenUse() throws -> TokenUse {
        guard let hours = answer.hours, !hours.isEmpty, hours.allSatisfy({ $0.tokens >= 0 }),
              let lines = answer.lines, let prepared = answer.prepared else { throw ReadError.badResponse }
        var starts: [Date] = []
        for hour in hours {
            guard let date = HubTime.parse(hour.start) else { throw ReadError.badResponse }
            if let previous = starts.last {
                let delta = date.timeIntervalSince(previous)
                guard delta > 0, delta.truncatingRemainder(dividingBy: 3600) == 0 else { throw ReadError.badResponse }
            }
            starts.append(date)
        }
        var tokens: [String: [Int?]] = [:]
        for line in lines where line.category == "workspace" {
            guard let provider = line.provider, tokens[provider] == nil,
                  let counts = line.tokens, counts.count == starts.count,
                  counts.compactMap({ $0 }).allSatisfy({ $0 >= 0 }) else { throw ReadError.badResponse }
            tokens[provider] = counts
        }
        return TokenUse(hours: starts, tokens: tokens, prepared: prepared)
    }
}
