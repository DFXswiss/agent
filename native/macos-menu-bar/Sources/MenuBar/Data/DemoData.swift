import Foundation

enum DemoState: String, CaseIterable {
    case live, big, low, offline, unpaired

    /// The state the environment asks for, or nothing outside the demo mode.
    static var environment: DemoState? {
        guard AppEnvironment.demo else { return nil }
        return AppEnvironment.value("STATE").flatMap(DemoState.init) ?? .live
    }
}

/// Invented figures and tasks. They come from no hub and name no person, task or repository.
struct DemoData {
    let date: Date
    let offline: Bool
    let summary: Summary
    let course: Course
    let counts: TaskCounts
    let rows: [TaskListKey: [TaskRow]]

    init(_ state: DemoState, now: Date) {
        offline = state == .offline
        date = offline ? now.addingTimeInterval(-600) : now
        summary = Self.summary(low: state == .low, big: state == .big, now: now)
        course = Self.course(summary, at: date)
        let big = state == .big
        counts = TaskCounts(
            mine: big ? ["answer": 120, "person": 300, "working": 40, "stuck": 60]
                      : ["answer": 4, "person": 6, "working": 1, "stuck": 9],
            all: big ? ["answer": 900, "person": 2800, "working": 900, "stuck": 400]
                     : ["answer": 32, "person": 100, "working": 18, "stuck": 45])
        rows = Self.rows(counts, big: big, at: date)
    }

    private static func summary(low: Bool, big: Bool, now: Date) -> Summary {
        let dates = [0, 20, 75, 141].map { now.addingTimeInterval(Double($0) * 3600) }
        let groups = Kinds.shared.kinds.enumerated().map { index, kind -> ProviderGroup in
            guard index == 0 else {
                return ProviderGroup(provider: kind.family, total: 4, usable: 4, accounts: 4, free: 92,
                                     subscriptions: [99, 95, 90, 84],
                                     curve: FreeCurve(dates: dates, values: [92, 92, 95, 100]))
            }
            let free = low ? 3.0 : 33.0
            let measured = big ? 594 : 78
            let samples = (0..<measured).map { Optional(free + Double($0 % 13 - 6) * (low ? 0.5 : 5)) }
            return ProviderGroup(provider: kind.family, total: measured + 2, usable: measured, accounts: measured,
                                 free: free, subscriptions: samples + [nil, nil],
                                 curve: FreeCurve(dates: dates, values: [free, low ? 5 : 50, 76, 100]))
        }
        return Summary(free: low ? 7 : 36, total: groups.reduce(0) { $0 + $1.total },
                       usable: groups.reduce(0) { $0 + $1.usable }, subscriptions: groups.flatMap(\.subscriptions),
                       groups: groups, thresholds: ["low": 10, "normal": 6, "high": 3], organizationFree: nil)
    }

    private static func course(_ summary: Summary, at date: Date) -> Course {
        let dates = (0..<336).reversed().map { date.addingTimeInterval(-Double($0) * Course.step) }
        let calendar = Reader.calendar
        let today = calendar.startOfDay(for: date)
        let days = (-7...0).compactMap { calendar.date(byAdding: .day, value: $0, to: today) }
        var values: [String: [Double?]] = [:]
        var tokens: [String: [Int?]] = [:]
        for (index, group) in summary.groups.enumerated() {
            guard let free = group.free else { continue }
            values[group.provider] = dates.indices.map { step -> Double? in
                if step == dates.count - 1 { return free }
                let wave = 9 * sin(Double(step) / 8 + Double(index) * 1.7) + 5 * cos(Double(step) / 17)
                return min(100, max(0, free + wave))
            }
            tokens[group.provider] = [29, 34, 30, 43, 35, 29, 28, 12].map { $0 * (index == 0 ? 940_000_000 : 60_000_000) }
        }
        return Course(dates: dates, values: values, usage: .init(hours: days, tokens: tokens, prepared: true))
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
