import Foundation

/// The course of net free and where it probably goes in the next 48 hours.
///
/// The app computes this band itself: the hub has no such figure. That deviates from the rule that a client computes
/// no figure and is named as an open decision of the repository owner in ADR-4509.
struct Outlook {
    struct Point {
        let date: Date
        let free: Double
        let segment: Int
    }

    struct RangePoint {
        let date: Date
        let lower, upper: Double

        var text: String {
            t(.outlookRange, ["from": Format.wholePercent(lower), "to": Format.wholePercent(upper)])
        }
    }

    let now: Date
    let current: Double?
    let low: Double?
    let offline: Bool
    let measured: [Point]
    let ranges: [RangePoint]
    let historyDays: Int
    let missing: String?

    init(course: Course?, provider: String?, summary: Summary?, now: Date, offline: Bool = false,
         failed: Bool = false) {
        self.now = now
        self.offline = offline
        let groups = summary?.groups ?? []
        current = (provider == nil ? summary?.free : summary?.group(provider)?.free).asPercent
        low = provider == nil ? summary?.thresholds?["low"].asPercent : nil
        missing = course == nil ? t(failed ? .historyFailed : .loadingSubscriptions) : nil

        // Only historical observations form pairs. The latest summary anchors the band and the chart.
        var points: [Point] = []
        var segment = 0
        if let course {
            let values = course.readings(provider: provider, groups: groups)
            for (date, value) in zip(course.dates, values) where date <= now {
                guard let value else {
                    segment += 1
                    continue
                }
                if let last = points.last, date.timeIntervalSince(last.date) > Course.step {
                    segment = last.segment + 1
                }
                points.append(Point(date: date, free: value, segment: segment))
            }
        }
        var span: TimeInterval = 0
        if let first = points.first, let last = points.last { span = last.date.timeIntervalSince(first.date) }
        historyDays = min(28, Int((span + Course.step) / 86400))
        if let current, !offline, span >= 7 * 86400 {
            ranges = Self.band(points, now: now, free: current)
        } else {
            ranges = []
        }
        if let current {
            if points.last?.date == now { points.removeLast() }
            if let last = points.last, now.timeIntervalSince(last.date) > Course.step { segment += 1 }
            points.append(Point(date: now, free: current, segment: segment))
        }
        measured = points
    }

    static func quantile(_ sorted: [Double], _ probability: Double) -> Double {
        let index = Double(sorted.count - 1) * probability
        let lower = Int(index)
        let fraction = index - Double(lower)
        return sorted[lower] + fraction * (sorted[Int(index.rounded(.up))] - sorted[lower])
    }

    private static func band(_ points: [Point], now: Date, free: Double) -> [RangePoint] {
        let readings = Dictionary(points.map { ($0.date, $0.free) }, uniquingKeysWith: { _, latest in latest })
        var result = [RangePoint(date: now, lower: free, upper: free)]
        for hour in stride(from: 6, through: 48, by: 6) {
            let delta = Double(hour) * 3600
            let changes = points.compactMap { point in
                readings[point.date.addingTimeInterval(delta)].map { $0 - point.free }
            }.sorted()
            guard !changes.isEmpty, hour != 48 || changes.count >= 48 else { return [] }
            let lower = max(0, free + min(0, quantile(changes, 0.1)))
            let upper = min(100, free + max(0, quantile(changes, 0.9)))
            result.append(RangePoint(date: now.addingTimeInterval(delta), lower: lower, upper: upper))
        }
        return result
    }

    var tomorrow: RangePoint? { ranges.first { $0.date == now.addingTimeInterval(86400) } }
    var start: Date { now.addingTimeInterval(-7 * 86400) }
    var end: Date { now.addingTimeInterval(48 * 3600) }
    var visible: [Point] { measured.filter { $0.date >= start } }
    var headline: String? {
        current.map { offline ? t(.freeLast, ["p": Format.percent($0)]) : t(.free, ["p": Format.percent($0)]) }
    }

    var verdict: String? {
        if let missing { return missing }
        guard !offline else { return nil }
        guard let tomorrow else { return t(.outlookMissing) }
        return t(.outlookTomorrow, ["range": tomorrow.text])
    }

    var warning: String? {
        guard let low, let current, !ranges.isEmpty else { return nil }
        let urgency = ["urgency": urgencyName("low")]
        if current < low { return t(.outlookPaused, urgency) }
        return t(ranges.contains { $0.lower < low } ? .outlookMayPause : .outlookUnlikely, urgency)
    }

    var note: String? {
        ranges.isEmpty ? nil : t(.outlookNote, ["days": Format.count(historyDays)])
    }

    var midnights: [Date] {
        let calendar = Reader.calendar
        let today = calendar.startOfDay(for: now)
        return (-7...3).compactMap { calendar.date(byAdding: .day, value: $0, to: today) }
            .filter { $0 > start && $0 < end }
    }

    /// The midnights whose date fits into a chart of this width. A label begins at its midnight and is at most 60 points
    /// wide; the labels of the percentages take at most 44 points of the width.
    func dateLabels(width: Double) -> [Date] {
        let pointsPerSecond = (width - 44) / end.timeIntervalSince(start)
        return midnights.filter { end.timeIntervalSince($0) * pointsPerSecond >= 60 }
    }

    var tableRows: [[String]] {
        let calendar = Reader.calendar
        let byDay = Dictionary(grouping: visible) { calendar.startOfDay(for: $0.date) }
        var rows = [[t(.tableDay), t(.tableLowest), t(.tableHighest)]]
        let today = calendar.startOfDay(for: now)
        for offset in -6...0 {
            guard let day = calendar.date(byAdding: .day, value: offset, to: today) else { continue }
            let values = byDay[day, default: []].map(\.free)
            rows.append([Format.day(day), Format.percent(values.min()), Format.percent(values.max())])
        }
        if let tomorrow {
            rows.append([t(.tableTomorrow), Format.wholePercent(tomorrow.lower), Format.wholePercent(tomorrow.upper)])
        }
        return rows
    }
}
