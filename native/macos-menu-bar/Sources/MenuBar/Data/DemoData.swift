import Foundation

enum DemoState: String, CaseIterable {
    case live, big, low, quiet, offline, unpaired

    /// The state the environment asks for, or nothing outside the demo mode.
    static var environment: DemoState? {
        guard AppEnvironment.demo else { return nil }
        return AppEnvironment.value("STATE").flatMap(DemoState.init) ?? .live
    }
}

/// Invented figures, tasks and people. They come from no hub and name no person, task or repository.
struct DemoData {
    let date: Date
    let offline: Bool
    let summary: Summary
    let course: Course
    let counts: TaskCounts
    let people: [UsagePeriod: PeopleReading]
    let rows: [TaskListKey: [TaskRow]]

    init(_ state: DemoState, now: Date) {
        offline = state == .offline
        date = offline ? now.addingTimeInterval(-600) : now
        summary = Self.summary(state, now: now)
        course = Self.course(summary, at: date)
        let big = state == .big
        counts = TaskCounts(
            mine: big ? ["answer": 120, "person": 300, "working": 40, "stuck": 60]
                      : ["answer": 4, "person": 6, "working": 1, "stuck": 9],
            all: big ? ["answer": 900, "person": 2800, "working": 900, "stuck": 400]
                     : ["answer": 32, "person": 100, "working": 18, "stuck": 45])
        people = Self.people(state, at: date)
        rows = Self.rows(counts, big: big, at: date)
    }

    /// The first provider in the state asked for; the others are nearly free.
    private static func summary(_ state: DemoState, now: Date) -> Summary {
        let dates = [0, 0.6, 1.1, 1.7, 2.2, 3.1, 26, 75, 141].map { now.addingTimeInterval($0 * 3600) }
        let quiet = Array(repeating: 100.0, count: dates.count)
        let first: [Double]
        switch state {
        case .quiet: first = quiet
        case .low: first = [3, 3.3, 3.32, 3.9, 4.4, 4.6, 5, 76, 100]
        default: first = [33, 33.9, 33.91,35.1, 36.9, 37.6, 50, 76, 100]
        }
        let others = state == .quiet ? quiet : [92, 92, 92, 92, 92, 92, 92, 95, 100]
        func counts(_ values: [Double], asking: Int = 0) -> TotalCounts {
            let release = zip(dates, values).first { $0.1 > values[0] }?.0
            return TotalCounts(counted: nil, nextRelease: release, asking: asking)
        }
        let groups = Kinds.shared.kinds.enumerated().map { index, kind -> ProviderGroup in
            guard index == 0 else {
                return ProviderGroup(provider: kind.family, total: 4, usable: 4, accounts: 4, free: others[0],
                                     subscriptions: state == .quiet ? [100, 100, 100, 100] : [99, 95, 90, 84],
                                     curve: FreeCurve(dates: dates, values: others), counts: counts(others))
            }
            let free = first[0]
            let measured = state == .big ? 594 : 78
            let spread = state == .quiet ? 0 : (state == .low ? 0.5 : 5)
            let samples = (0..<measured).map { Optional(free + Double($0 % 13 - 6) * spread) }
            return ProviderGroup(provider: kind.family, total: measured + 2, usable: measured, accounts: measured,
                                 free: free, subscriptions: samples + [nil, nil],
                                 curve: FreeCurve(dates: dates, values: first),
                                 counts: counts(first, asking: state == .big ? 2 : 0))
        }
        let accounts = groups.reduce(0.0) { $0 + Double($1.accounts) }
        let sum = groups.reduce(0.0) { $0 + Double($1.accounts) * ($1.free ?? 0) }
        return Summary(free: (sum / accounts * 10).rounded() / 10, total: groups.reduce(0) { $0 + $1.total },
                       usable: groups.reduce(0) { $0 + $1.usable }, subscriptions: groups.flatMap(\.subscriptions),
                       groups: groups, thresholds: ["low": 10, "normal": 6, "high": 3], organizationFree: nil,
                       counts: counts(first))
    }

    private static func course(_ summary: Summary, at date: Date) -> Course {
        let dates = (0..<336).reversed().map { date.addingTimeInterval(-Double($0) * Course.step) }
        let calendar = Reader.calendar
        let start = calendar.date(byAdding: .day, value: -7, to: calendar.startOfDay(for: date)) ?? date
        let hours = Array(stride(from: start, through: date, by: 3600))
        var values: [String: [Double?]] = [:]
        var tokens: [String: [Int?]] = [:]
        for (index, group) in summary.groups.enumerated() {
            guard let free = group.free else { continue }
            values[group.provider] = dates.indices.map { step -> Double? in
                if step == dates.count - 1 { return free }
                let wave = 9 * sin(Double(step) / 8 + Double(index) * 1.7) + 5 * cos(Double(step) / 17)
                return min(100, max(0, free + wave))
            }
            tokens[group.provider] = hours.enumerated().map { number, hour -> Int? in
                let time = Double(calendar.component(.hour, from: hour))
                let day = 1 + 0.7 * sin((time - 9) / 24 * 2 * .pi) + 0.2 * sin(Double(number) * 1.3)
                return Int(day * (index == 0 ? 1_200_000_000 : 90_000_000))
            }
        }
        return Course(dates: dates, values: values, usage: .init(hours: hours, tokens: tokens, prepared: true))
    }

    /// Several people, one, nobody, or a read that failed. Among many stand the reader, an agent and one without a name.
    private static func people(_ state: DemoState, at date: Date) -> [UsagePeriod: PeopleReading] {
        guard state != .offline else {
            return Dictionary(uniqueKeysWithValues: UsagePeriod.allCases.map { ($0, PeopleReading(error: .timeout)) })
        }
        let counts: [DemoState: Int] = [.live: 6, .big: 37, .low: 1]
        let ids = (0..<(counts[state] ?? 0)).map { String(format: "00000000-0000-0000-0001-%012d", $0) }
        var names = PeopleNames()
        for (index, id) in ids.enumerated() where index != 3 && index != 4 {
            let letter = String(UnicodeScalar(UInt8(65 + index % 26)))
            let name = t(.demoPerson, ["n": index < 26 ? letter : letter + letter])
            names.members[id] = index == 5 ? name + "-Example-Example-Example-Example" : name
        }
        if ids.count > 4 {
            names.me = ids[1]
            names.agents = [ids[4]]
        }
        let weights = ids.indices.map { pow(0.8, Double($0)) }
        let sum = weights.reduce(0, +)
        return Dictionary(uniqueKeysWithValues: [(UsagePeriod.fiveHour, 6.3e9), (.week, 2.1e11)].map { period, tokens in
            let people = zip(ids, weights).enumerated().map { index, person in
                PeopleUsage.Person(id: person.0, tokens: Int(tokens * person.1 / sum), share: person.1 / sum,
                                   sessions: max(1, 40 - index * 7))
            }
            let usage = PeopleUsage(people: people, total: people.count)
            return (period, PeopleReading(value: People(usage: usage, names: names), fetchedAt: date))
        })
    }

    private static func rows(_ counts: TaskCounts, big: Bool, at date: Date) -> [TaskListKey: [TaskRow]] {
        var rows: [TaskListKey: [TaskRow]] = [:]
        for (index, key) in TaskListKey.all.enumerated() {
            rows[key] = (0..<(counts.count(key.scope, key.situation) ?? 0)).map { number in
                let age = big ? Double(number * 3700) : Double(number + 1) * 86400
                return TaskRow(taskId: String(format: "00000000-0000-0000-0000-%012d", index * 10000 + number), orgId: nil,
                               title: t(.demoTask, ["n": String(number + 1)]),
                               urgency: number % 23 == 0 ? "urgent" : (number % 7 == 0 ? "high" : "normal"),
                               state: number % 13 == 2 ? "failed" : "open",
                               lastActivityAt: date.addingTimeInterval(-age).ISO8601Format())
            }
        }
        return rows
    }
}
