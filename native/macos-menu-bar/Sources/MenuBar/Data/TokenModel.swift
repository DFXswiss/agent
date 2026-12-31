import Foundation

/// The card "Token use per hour", for one provider or all of them. The sums and the days are those of the hub, also when
/// this Mac stands in another time zone.
struct TokenModel {
    struct DayLabel: Equatable {
        let day: Date
        /// The time the date stands centred under.
        let center: Date
        /// The date itself: on a wide chart the centre of the first hours of today lies in yesterday.
        let text: String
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
    /// Why there is no chart, that the figures are old ones, that the hub still adds the hours up, or that its days are
    /// not those of this Mac.
    let note: String?
    let now: Date
    let days: Overview.Tokens?

    init(_ reading: Reading<TokenUse>, summary: Reading<Summary>, provider: String?, at clock: Date = Date()) {
        let use = reading.value
        now = reading.fetchedAt ?? clock
        days = summary.value?.overview?.tokens
        providers = summary.value?.groups.map(\.provider) ?? []
        shown = provider.map { [$0] } ?? providers
        var notes: [String] = []
        if let days {
            hours = use?.perHour(providers: shown, from: days.first, now: min(now, days.day(1).addingTimeInterval(-1))) ?? []
            if use == nil, !reading.failed { notes.append(t(.loading)) }
            if reading.failed { notes.append(t(.usageMissing)) }
            // The hours are old ones, or the today of the sums is over.
            let old = use != nil && reading.failed ? now : (clock >= days.day(1) ? summary.fetchedAt : nil)
            if let old { notes.append(Format.asOf(old, offline: false, now: clock) + ".") }
            if use?.prepared == false || !days.prepared { notes.append(t(.usageUnprepared)) }
            if days.zone.secondsFromGMT(for: now) != Reader.zone.secondsFromGMT(for: now) {
                notes.append(t(.usageZone, ["zone": days.zone.identifier]))
            }
        } else {
            hours = []
            if summary.value != nil || summary.failed { notes.append(t(.usageHoursUnknown)) }
        }
        if let sum = days?.sum(provider) {
            line = t(.usageLine, ["today": Format.compact(sum.today), "average": Format.compact(sum.average)])
        } else {
            line = t(summary.value == nil && !summary.failed ? .loading : .usageUnknown)
        }
        note = notes.isEmpty ? nil : notes.joined(separator: " ")
    }

    /// The chart begins at a midnight of the hub and shows seven days, its today as the last one.
    var start: Date { days?.first ?? now }
    /// The chart ends with the hour of now, so nothing at its right is empty.
    var end: Date {
        guard let days else { return now }
        let hour = days.today.addingTimeInterval((floor(now.timeIntervalSince(days.today) / 3600) + 1) * 3600)
        return max(days.today.addingTimeInterval(3600), min(hour, days.day(1)))
    }

    /// The dates below a chart of this width: every one, or only every second or third one when they would run into each
    /// other. The date of today ends with the chart; early in the day, when it would touch the one before, it is left out.
    func dateLabels(width: Double) -> [DayLabel] {
        guard let days, width > Self.axisWidth else { return [] }
        let needed = Self.labelWidth / (width - Self.axisWidth) * end.timeIntervalSince(start)
        var labels = (1 - Overview.Tokens.days...0).map { offset -> DayLabel in
            let day = days.day(offset)
            let middle = day.addingTimeInterval(min(end, days.day(offset + 1)).timeIntervalSince(day) / 2)
            return DayLabel(day: day, center: min(middle, end.addingTimeInterval(-needed / 2)),
                            text: Format.day(day, in: days.zone))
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

    /// What the chart says for the hour a time lies in: when it began, and a line per provider.
    func use(at date: Date) -> (hour: Date, time: String, lines: [String])? {
        let parts = TokenUse.parts(hours, at: date)
        guard let hour = parts.first?.hour else { return nil }
        return (hour, Format.dayClock(hour, now: now, in: days?.zone ?? Reader.zone), parts.map { part in
            "\(Kinds.shared.name(part.provider)): \(t(.tokens, ["tokens": Format.compact(Double(part.tokens))]))"
        })
    }
}
