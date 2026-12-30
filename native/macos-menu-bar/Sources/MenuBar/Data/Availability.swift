import Foundation

/// How a bar of a free share is coloured.
enum FreeLevel {
    case ok, warn, low

    /// The meter beside the head figure (`meterFill` of the web client).
    static func head(_ free: Double) -> Self { free <= 0 ? .low : (free <= 20 ? .warn : .ok) }
    /// The bar of a total (`freeLevel` of the web client).
    static func total(_ free: Double) -> Self { free <= 10 ? .low : (free <= 30 ? .warn : .ok) }
}

/// The card "Model availability": what is free right now, what becomes free next and the totals per provider.
/// It always counts every provider and always means now.
struct AvailabilityModel {
    struct ReleaseRow {
        let time, remaining, gain, spokenGain, free: String
    }

    struct Total {
        let id: String
        let name: String
        let total: String
        let usable: String?
        let usedUp: Bool
        let warnings: [String]
        let release: String?
        let share: Double?
        let free: String
    }

    let free: String
    let share: Double?
    /// The figure with its full name, for VoiceOver.
    let label: String
    let usable: String?
    let readAt: String
    let offline: Bool
    let section: Total?
    let providers: [Total]
    let releases: [ReleaseRow]
    /// Why there is no release to show.
    let message: String?

    init(_ reading: Reading<Summary>, now: Date) {
        let summary = reading.value
        share = (summary?.free).asPercent
        free = share.map { t(.free, ["p": Format.percent($0)]) } ?? Format.none
        label = Self.label(free)
        usable = summary.flatMap { summary in
            summary.counts.counted == 0 ? nil : t(.usable, ["n": Format.count(summary.usable),
                                                          "total": Format.count(summary.counts.counted ?? summary.total)])
        }
        readAt = Format.asOf(reading.fetchedAt, offline: reading.failed)
        offline = reading.failed

        // A category with one provider names it in its own line.
        let groups = summary?.groups ?? []
        let single = groups.count == 1 ? groups[0].provider : nil
        let name = [t(.workspace), single.map(Kinds.shared.name)].compactMap { $0 }.joined(separator: " · ")
        section = summary.map { summary in
            Total(id: "workspace", name: name,
                  total: summary.total, usable: summary.usable, counts: summary.counts, free: summary.free, now: now)
        }
        // Calm pages show at most ten entries of a list.
        providers = single != nil ? [] : groups.prefix(10).map { group in
            Total(id: group.provider, name: Kinds.shared.name(group.provider), total: group.total, usable: group.usable,
                  counts: group.counts, free: group.free, now: now)
        }

        releases = summary?.combined.map { curve in
            Release.next(curve, after: now).map { ReleaseRow($0, now: now) }
        } ?? []
        if summary == nil, !reading.failed {
            message = t(.loadingSubscriptions)
        } else if summary?.combined == nil {
            message = t(.releasesUnknown)
        } else {
            message = releases.isEmpty ? t(.releasesNone) : nil
        }
    }

    static func label(_ free: String) -> String { "\(t(.freeHeadline)): \(free)" }
}

extension AvailabilityModel.ReleaseRow {
    init(_ release: Release, now: Date) {
        time = Format.dateClock(release.date, now: now)
        remaining = Format.until(release.date, now: now)
        gain = t(.releaseGain, ["n": Format.points(release.gain)])
        spokenGain = t(.releaseGainSpoken, ["n": Format.points(release.gain)])
        free = t(.free, ["p": Format.fixedPercent(release.free)])
    }
}

extension AvailabilityModel.Total {
    init(id: String, name: String, total: Int, usable: Int, counts: TotalCounts, free: Double?, now: Date) {
        self.id = id
        self.name = name
        self.total = total == 1 ? t(.totalOne) : t(.totalMany, ["n": Format.count(total)])
        let counted = counts.counted ?? total
        self.usable = counted == 0 ? nil : t(.usableNow, ["n": Format.count(usable), "total": Format.count(counted)])
        usedUp = usable == 0
        warnings = [(TextKey.unverifiable, counts.unverifiable), (.asking, counts.asking)]
            .compactMap { key, count in count > 0 ? t(key, ["n": Format.count(count)]) : nil }
        release = counts.nextRelease.map {
            t(.nextRelease, ["at": Format.dateClock($0, now: now), "in": Format.until($0, now: now)])
        }
        share = free.asPercent
        self.free = share.map { t(.freeNet, ["p": Format.percent($0)]) } ?? t(.noData)
    }
}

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

    init(_ reading: PeopleReading?, period: UsagePeriod) {
        let people = reading?.value
        // Calm pages show at most ten entries of a list.
        rows = (people?.usage.people ?? []).prefix(10).map { person in
            let name = people?.names.name(person.id) ?? t(.personUnknown)
            return Row(id: person.id, name: name, share: person.share * 100,
                       percent: Format.percent(person.share * 100),
                       tokens: t(.tokens, ["tokens": Format.compact(Double(person.tokens))]),
                       sessions: person.sessions == 1 ? t(.sessionsOne)
                                                      : t(.sessionsMany, ["count": Format.count(person.sessions)]),
                       barLabel: t(.peopleBar, ["name": name]))
        }
        retry = reading?.error != nil
        if let error = reading?.error {
            message = t(.peopleFailed, ["reason": error.reason])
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
