import Foundation

/// The card "Token use per hour", for one provider or all of them.
struct TokenModel {
    struct DayLabel: Equatable {
        let day: Date
        /// The time the date stands centred under.
        let center: Date
        /// The date itself: on a wide chart the centre of the first hours of today lies in yesterday.
        var text: String { Format.day(day) }
    }

    /// The width of the labels of the vertical axis beside the plot, in points.
    static let axisWidth = 44.0
    /// The width a date needs, in points.
    static let labelWidth = 60.0

    /// Every provider in the order of the hub. Its place is its colour, also when only one is shown.
    let providers: [String]
    let shown: [String]
    let hours: [TokenUse.HourPart]
    /// The tokens of today and the average, or why there are none.
    let line: String
    /// The figures are old ones, or the hub still adds the hours up.
    let note: String?
    let now: Date
    /// The chart begins at a midnight and shows seven days, today as the last one.
    let start: Date
    /// The chart ends with the hour of now, so nothing at its right is empty.
    let end: Date

    init(_ reading: Reading<TokenUse>, provider: String?, providers: [String], at clock: Date = Date()) {
        let use = reading.value
        let now = reading.fetchedAt ?? clock
        let calendar = Reader.calendar
        let today = calendar.startOfDay(for: now)
        self.now = now
        start = calendar.date(byAdding: .day, value: -6, to: today) ?? today
        end = today.addingTimeInterval((floor(now.timeIntervalSince(today) / 3600) + 1) * 3600)
        self.providers = providers
        shown = provider.map { [$0] } ?? providers
        hours = use?.perHour(providers: shown, from: start, now: now) ?? []
        if let days = use?.perDay(provider: provider, now: now), let last = days.last {
            line = t(.usageLine, ["today": Format.compact(Double(last.tokens)),
                                  "average": Format.compact(TokenUse.average(days))])
        } else {
            line = t(use == nil && !reading.failed ? .loading : .usageMissing)
        }
        let old = use != nil && (reading.failed || Format.otherDay(now, now: clock) != nil)
            ? "\(Format.asOf(reading.fetchedAt, offline: false, now: clock))." : nil
        let notes = [use != nil && reading.failed ? t(.usageMissing) : nil, old, use?.prepared == false ? t(.usageUnprepared) : nil].compactMap { $0 }
        note = notes.isEmpty ? nil : notes.joined(separator: " ")
    }

    /// The dates below a chart of this width: every one, or only every second or third one when they would run into each
    /// other. The date of today ends with the chart; early in the day, when it would touch the one before, it is left out.
    func dateLabels(width: Double) -> [DayLabel] {
        let pointsPerSecond = (width - Self.axisWidth) / end.timeIntervalSince(start)
        guard pointsPerSecond > 0 else { return [] }
        let needed = Self.labelWidth / pointsPerSecond
        let calendar = Reader.calendar
        var labels = (0...6).compactMap { offset -> DayLabel? in
            guard let day = calendar.date(byAdding: .day, value: offset, to: start),
                  let next = calendar.date(byAdding: .day, value: 1, to: day) else { return nil }
            let middle = day.addingTimeInterval(min(end, next).timeIntervalSince(day) / 2)
            return DayLabel(day: day, center: min(middle, end.addingTimeInterval(-needed / 2)))
        }
        let last = labels.suffix(2).map(\.center)
        if last.count == 2, last[1].timeIntervalSince(last[0]) < needed { labels.removeLast() }
        let step = Int((needed / 86400).rounded(.up))
        return labels.enumerated().filter { ($0.offset - labels.count + 1).isMultiple(of: step) }.map(\.element)
    }

    /// The label a mark of the axis stands for, by the time the chart names for it.
    static func label(at date: Date, of labels: [DayLabel]) -> DayLabel? {
        labels.min { abs($0.center.timeIntervalSince(date)) < abs($1.center.timeIntervalSince(date)) }
    }

    /// What the chart says for the hour a time lies in, a line per provider.
    func use(at date: Date) -> (hour: Date, lines: [String])? {
        let parts = TokenUse.parts(hours, at: date)
        guard let hour = parts.first?.hour else { return nil }
        return (hour, parts.map { part in
            "\(Kinds.shared.name(part.provider)): \(t(.tokens, ["tokens": Format.compact(Double(part.tokens))]))"
        })
    }
}
