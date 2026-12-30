import Foundation

/// Times of the hub's answers.
enum HubTime {
    private static let whole = Date.ISO8601FormatStyle()
    private static let fractional = Date.ISO8601FormatStyle(includingFractionalSeconds: true)

    static func parse(_ text: String) -> Date? {
        (try? fractional.parse(text)) ?? (try? whole.parse(text))
    }

    /// The time as a value of a query.
    static func query(_ date: Date) -> String {
        date.formatted(fractional).replacingOccurrences(of: ":", with: "%3A")
    }
}

/// Numbers and times in the forms of the web client (`web/src/core/i18n/format.ts`, `core/calm/time.ts`).
enum Format {
    static let none = "—"

    static func count(_ value: Int?) -> String {
        value.map { $0.formatted(.number.locale(Reader.locale)) } ?? none
    }

    /// A figure of the hub with at most one decimal.
    static func percent(_ value: Double?) -> String { percent(value, digits: 0...1) }

    /// A figure with its decimal even when that is zero, so the digits of a column stand under each other.
    static func fixedPercent(_ value: Double) -> String { percent(value, digits: 1...1) }

    /// An estimate of the app, which a decimal would make look exact.
    static func wholePercent(_ value: Double) -> String { percent(value, digits: 0...0) }

    private static func percent(_ value: Double?, digits: ClosedRange<Int>) -> String {
        guard let value = value.asPercent else { return none }
        let number = value.formatted(.number.locale(Reader.locale).precision(.fractionLength(digits)))
        return number + (Reader.language == .de ? "\u{00A0}%" : "%")
    }

    /// Percentage points with one decimal, without their unit.
    static func points(_ value: Double) -> String {
        value.formatted(.number.locale(Reader.locale).precision(.fractionLength(1)))
    }

    /// A large count in short, for example "32.7B" or "32,7 Mrd.".
    static func compact(_ value: Double) -> String {
        value.formatted(.number.locale(Reader.locale).notation(.compactName).precision(.fractionLength(0...1)))
    }

    private static func pattern(_ pattern: String, _ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Reader.locale
        formatter.timeZone = Reader.zone
        formatter.dateFormat = pattern
        return formatter.string(from: date)
    }

    static func time(_ date: Date) -> String { pattern("HH:mm", date) }
    static func weekday(_ date: Date) -> String { pattern("EEE", date) }

    /// The weekday and the date without its year, for an axis and a table.
    static func day(_ date: Date) -> String { pattern(Reader.language == .de ? "EEE dd.MM." : "EEE MM/dd", date) }

    private static func days(from: Date, to: Date) -> Int {
        let calendar = Reader.calendar
        return calendar.dateComponents([.day], from: calendar.startOfDay(for: from),
                                       to: calendar.startOfDay(for: to)).day ?? 0
    }

    /// `14:05` today, "Tomorrow 14:05", "Mon 14:05" within a week, else the date in front.
    static func dayClock(_ date: Date, now: Date) -> String {
        let days = days(from: now, to: date)
        switch days {
        case 0: return time(date)
        case 1: return "\(t(.tomorrow)) \(time(date))"
        case -6...6: return "\(weekday(date)) \(time(date))"
        default: return pattern(Reader.language == .de ? "dd.MM.yyyy HH:mm" : "MM/dd/yyyy HH:mm", date)
        }
    }

    /// `14:05` today, else with the date in front: "Wed 12/30 14:05".
    static func dateClock(_ date: Date, now: Date) -> String {
        days(from: now, to: date) == 0 ? time(date) : "\(day(date)) \(time(date))"
    }

    /// The time left, for example "in 2 hr 14 min", and "now" once it is reached.
    static func until(_ date: Date, now: Date) -> String {
        let left = date.timeIntervalSince(now)
        return left <= 0 ? t(.now) : t(.timeIn, ["duration": span(left)])
    }

    /// Whole minutes, rounded up: the largest unit and, unless it is zero, the one after it.
    static func span(_ seconds: TimeInterval) -> String {
        let total = max(0, Int((seconds / 60).rounded(.up)))
        let amounts = [total / 1440, total % 1440 / 60, total % 60]
        let words = [amounts[0] == 1 ? t(.spanDay) : t(.spanDays, ["n": count(amounts[0])]),
                     t(.spanHours, ["n": count(amounts[1])]), t(.spanMinutes, ["n": count(amounts[2])])]
        let first = amounts[0] > 0 ? 0 : (amounts[1] > 0 ? 1 : 2)
        guard first < 2, amounts[first + 1] > 0 else { return words[first] }
        return "\(words[first]) \(words[first + 1])"
    }

    /// How long ago a time was, for example "12 min ago", "yesterday", "3 days ago".
    static func age(_ date: Date?, now: Date) -> String {
        guard let date else { return none }
        let seconds = now.timeIntervalSince(date)
        func ago(_ key: TextKey, _ value: Int) -> String { t(key, ["n": count(value)]) }
        if seconds < 60 { return t(.now) }
        if seconds < 3600 { return ago(.minutesAgo, Int(seconds / 60)) }
        if seconds < 86400 { return ago(.hoursAgo, Int(seconds / 3600)) }
        let days = max(1, days(from: date, to: now))
        switch days {
        case 1: return t(.yesterday)
        case 2: return ago(.dayBefore, 2)
        case ..<7: return ago(.daysAgo, days)
        case ..<30: return days < 14 ? t(.weekAgo) : ago(.weeksAgo, days / 7)
        case ..<365: return days < 60 ? t(.monthAgo) : ago(.monthsAgo, days / 30)
        default: return days < 730 ? t(.yearAgo) : ago(.yearsAgo, days / 365)
        }
    }

    static func asOf(_ date: Date?, offline: Bool) -> String {
        guard let date else { return t(offline ? .offline : .loading) }
        let reading = "\(t(.asOf)) \(time(date))"
        return offline ? "\(t(.offline)) · \(reading)" : reading
    }
}
