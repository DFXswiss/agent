import Foundation

/// The card "Who used how much" for one period.
struct PeopleModel {
    struct Row {
        let id: String
        let name: String
        /// 0 to 100, for the bar.
        let share: Double
        let percent, tokens, sessions, barLabel: String
    }

    let rows: [Row]
    let message: String?
    let retry: Bool
    let showAll: String?
    let url: URL?

    init(_ reading: PeopleReading, period: UsagePeriod, now: Date = Date()) {
        let people = reading.value
        // Calm pages show at most ten entries of a list.
        rows = (people?.usage.people ?? []).prefix(10).map { person in
            let name = people?.names.name(person.id) ?? t(.personUnknown)
            return Row(id: person.id, name: name, share: person.share * 100,
                       percent: Format.percent(person.share * 100), tokens: Format.compact(Double(person.tokens)),
                       sessions: person.sessions == 1 ? t(.sessionsOne)
                                                      : t(.sessionsMany, ["count": Format.count(person.sessions)]),
                       barLabel: t(.peopleBar, ["name": name]))
        }
        retry = reading.error != nil
        if let error = reading.error {
            let old = reading.fetchedAt.map { " \(Format.asOf($0, offline: false, now: now))." } ?? ""
            message = t(.peopleFailed, ["reason": error.reason]) + old
        } else if let people {
            message = people.usage.people.isEmpty ? t(.peopleEmpty) : nil
        } else {
            message = t(.peopleLoading)
        }
        let total = people?.usage.total ?? 0
        showAll = total > rows.count && !rows.isEmpty ? t(.showAll, ["count": Format.count(total)]) : nil
        url = Platform.people(period)
    }
}

extension ReadError {
    /// The reason in words. It never holds an answer, an argument or a name.
    var reason: String {
        switch self {
        case .timeout: return t(.reasonTimeout)
        case .processFailed: return t(.reasonFailed)
        case .badResponse: return t(.reasonResponse)
        case .unpaired: return t(.unpaired)
        }
    }
}

extension UsagePeriod {
    var label: String {
        switch self {
        case .fiveHour: return t(.periodFiveHour)
        case .week: return t(.periodWeek)
        }
    }
}
