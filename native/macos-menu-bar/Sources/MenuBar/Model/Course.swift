import Foundation

/// Net free over the last 28 days and the token use per hour, one line per provider.
struct Course: Sendable {
    static let step: TimeInterval = 7200

    let dates: [Date]
    let values: [String: [Double?]]
    /// The hub has read every value of the course. Until then it is never shown as whole.
    var prepared = true
    var usage: Usage?

    struct Usage: Sendable {
        let hours: [Date]
        let tokens: [String: [Int?]]
        let prepared: Bool
    }

    struct Day: Equatable {
        let day: Date
        let tokens: Int
    }

    /// The line of one provider, or of all of them weighted by their counted subscriptions.
    /// The hub sends no line of the total.
    func readings(provider: String?, groups: [ProviderGroup]) -> [Double?] {
        if let provider { return values[provider] ?? Array(repeating: nil, count: dates.count) }
        return dates.indices.map { index in
            var sum = 0.0
            var weight = 0.0
            for group in groups where group.accounts > 0 {
                guard let line = values[group.provider], line.indices.contains(index), let value = line[index] else {
                    continue
                }
                sum += value * Double(group.accounts)
                weight += Double(group.accounts)
            }
            return weight > 0 ? sum / weight : nil
        }
    }

    /// The tokens of one provider in one hour, as the hub counts them.
    struct HourPart: Equatable {
        let hour: Date
        let provider: String
        let tokens: Int
    }

    /// The hours of the chart from `start` until `now`, a part per provider in the order of `providers`.
    func tokensPerHour(providers: [String], from start: Date, now: Date) -> [HourPart]? {
        guard let usage, providers.contains(where: { usage.tokens[$0] != nil }) else { return nil }
        return usage.hours.enumerated().filter { $0.element >= start && $0.element <= now }.flatMap { index, hour in
            providers.compactMap { provider in
                guard let line = usage.tokens[provider], line.indices.contains(index), let tokens = line[index],
                      tokens > 0 else { return nil }
                return HourPart(hour: hour, provider: provider, tokens: tokens)
            }
        }
    }

    /// The parts of the hour a time lies in.
    static func parts(_ parts: [HourPart], at date: Date) -> [HourPart] {
        parts.filter { $0.hour <= date && date < $0.hour.addingTimeInterval(3600) }
    }

    /// The tokens of the last seven days and of today, by the days of the reader. The hub counts per hour.
    func tokensPerDay(provider: String?, now: Date) -> [Day]? {
        guard let usage else { return nil }
        let lines = usage.tokens.filter { provider == nil || $0.key == provider }
        guard lines.values.contains(where: { $0.contains(where: { $0 != nil }) }) else { return nil }
        let calendar = Reader.calendar
        let today = calendar.startOfDay(for: now)
        let days = (-7...0).compactMap { calendar.date(byAdding: .day, value: $0, to: today) }
        var totals = Dictionary(uniqueKeysWithValues: days.map { ($0, 0) })
        for (index, hour) in usage.hours.enumerated() where hour <= now {
            let day = calendar.startOfDay(for: hour)
            guard var sum = totals[day] else { continue }
            for line in lines.values {
                guard line.indices.contains(index) else { return nil }
                guard let tokens = line[index] else { continue }
                let addition = sum.addingReportingOverflow(tokens)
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

struct CourseResponse: Decodable {
    let ok: Bool
    let answer: Answer

    struct Answer: Decodable {
        let general: General?
        let historyPage: HistoryPage?
        let order: SummaryResponse.Order?
        let hours: [Hour]?
        let lines: [Line]?
        let prepared: Bool?
    }
    struct General: Decodable { let history: History? }
    struct HistoryPage: Decodable {
        let next: String?
        let prepared: Bool?
    }
    struct History: Decodable {
        let since, until: String
        let step: Int
        let x: [String]
        let lines: [Line]
    }
    struct Hour: Decodable {
        let start: String
        let tokens: Int
    }
    struct Line: Decodable {
        let category: String
        let provider: String?
        let values: [Double?]?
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

    private func dates(_ strings: [String], step: Int? = nil) throws -> [Date] {
        var result: [Date] = []
        for string in strings {
            guard let date = HubTime.parse(string) else { throw ReadError.badResponse }
            if let previous = result.last {
                let delta = date.timeIntervalSince(previous)
                guard delta > 0 else { throw ReadError.badResponse }
                if let step, delta.truncatingRemainder(dividingBy: Double(step)) != 0 { throw ReadError.badResponse }
            }
            result.append(date)
        }
        return result
    }

    private func providers(_ lines: [Line]) throws -> [String: Line] {
        var result: [String: Line] = [:]
        for line in lines where line.category == "workspace" {
            guard let provider = line.provider, result[provider] == nil else { throw ReadError.badResponse }
            result[provider] = line
        }
        guard !result.isEmpty else { throw ReadError.badResponse }
        return result
    }

    func course() throws -> Course {
        guard let history = answer.general?.history, history.step == Int(Course.step), !history.x.isEmpty else {
            throw ReadError.badResponse
        }
        let x = try dates(history.x, step: history.step)
        let bounds = try dates([history.since, history.until])
        guard x[0] >= bounds[0], x[x.count - 1] <= bounds[1] else { throw ReadError.badResponse }
        let values = try providers(history.lines).mapValues { line -> [Double?] in
            guard let values = line.values, values.count == x.count,
                  values.compactMap({ $0 }).allSatisfy({ (0...100).contains($0) }) else { throw ReadError.badResponse }
            return values
        }
        let page = answer.historyPage
        return Course(dates: x, values: values, prepared: page?.next == nil && page?.prepared != false)
    }

    func usage() throws -> Course.Usage {
        guard let hours = answer.hours, !hours.isEmpty, hours.allSatisfy({ $0.tokens >= 0 }),
              let lines = answer.lines, let prepared = answer.prepared else { throw ReadError.badResponse }
        let starts = try dates(hours.map(\.start), step: 3600)
        let tokens = try providers(lines).mapValues { line -> [Int?] in
            guard let tokens = line.tokens, tokens.count == starts.count,
                  tokens.compactMap({ $0 }).allSatisfy({ $0 >= 0 }) else { throw ReadError.badResponse }
            return tokens
        }
        return Course.Usage(hours: starts, tokens: tokens, prepared: prepared)
    }
}
