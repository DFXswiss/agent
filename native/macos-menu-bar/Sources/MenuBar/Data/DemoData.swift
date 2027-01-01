import Foundation

enum DemoState: String, CaseIterable {
    case live, big, low, quiet, offline, unpaired

    /// The state the environment asks for, or nothing outside the demo mode.
    static var environment: DemoState? {
        guard AppEnvironment.demo else { return nil }
        return AppEnvironment.value("STATE").flatMap(DemoState.init) ?? .live
    }
}

/// Invented figures, tasks and people, written down as a hub would send them. They come from no hub and name no
/// person, task or repository.
struct DemoData {
    private static let zone = TimeZone(identifier: "Europe/Zurich") ?? .gmt

    let date: Date
    let offline: Bool
    let summary: Summary
    let tokenUse: TokenUse
    let counts: TaskCounts
    private let state: DemoState

    init(_ state: DemoState, now: Date) {
        self.state = state
        offline = state == .offline
        date = offline ? now.addingTimeInterval(-600) : now
        let overview = Self.overview(state, now: now)
        summary = Self.summary(state, overview: overview)
        tokenUse = Self.tokenUse(summary, days: overview.tokens, at: date)
        counts = state == .big
            ? TaskCounts(mine: ["answer": 120, "person": 300, "working": 40, "pending": 80, "unknown": 5, "stuck": 60],
                         all: ["answer": 900, "person": 2800, "working": 900, "pending": 700, "unknown": 30, "stuck": 400])
            : TaskCounts(mine: ["answer": 4, "person": 6, "working": 1, "pending": 3, "unknown": 0, "stuck": 9],
                         all: ["answer": 32, "person": 100, "working": 18, "pending": 12, "unknown": 1, "stuck": 45])
    }

    /// The first provider in the state asked for; the others are nearly free.
    private static func summary(_ state: DemoState, overview: Overview) -> Summary {
        let big = state == .big
        let free: [DemoState: (all: Double, first: Double, others: Double)] = [
            .big: (33.4, 33, 92), .low: (7.3, 3, 92), .quiet: (100, 100, 100)]
        let share = free[state] ?? (35.9, 33, 92)
        let groups = Kinds.shared.kinds.enumerated().map { index, kind in
            index == 0 ? ProviderGroup(provider: kind.family, total: big ? 596 : 80, usable: big ? 594 : 78, free: share.first)
                       : ProviderGroup(provider: kind.family, total: 4, usable: 4, free: share.others)
        }
        return Summary(free: share.all, total: big ? 600 : 84, usable: big ? 598 : 82, groups: groups,
                       counts: TotalCounts(asking: big ? 2 : 0), overview: overview)
    }

    private static func overview(_ state: DemoState, now: Date) -> Overview {
        let steps: [(hours: Double, gain: Double, free: Double)]
        let tenths: [Int]
        switch state {
        case .big:
            steps = [(0.6, 0.9, 34.3), (1.7, 1.2, 35.5), (2.2, 1.8, 37.3), (3.1, 0.7, 38), (26, 12.3, 50.3)]
            tenths = [92, 92, 92, 92, 91, 90, 45, 0, 1, 3]
        case .low:
            steps = [(0.6, 0.3, 7.6), (1.7, 0.6, 8.2), (2.2, 0.5, 8.7), (3.1, 0.2, 8.9), (26, 0.3, 9.2)]
            tenths = [78, 0, 0, 0, 0, 0, 0, 0, 1, 3]
        case .quiet:
            steps = []
            tenths = [0, 0, 0, 0, 0, 0, 0, 0, 0, 82]
        default:
            steps = [(0.6, 0.8, 36.7), (1.7, 1.2, 37.9), (2.2, 1.7, 39.6), (3.1, 0.7, 40.3), (26, 11.7, 52)]
            tenths = [12, 12, 12, 12, 12, 12, 6, 0, 1, 3]
        }
        let low = state == .low
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let sums = [Overview.Tokens.Sum(provider: nil, today: 18_400_000_000, average: 31_000_000_000)]
            + Kinds.shared.kinds.enumerated().map { index, kind in
                Overview.Tokens.Sum(provider: kind.family, today: index == 0 ? 17_100_000_000 : 1_300_000_000,
                                    average: index == 0 ? 28_800_000_000 : 2_200_000_000)
            }
        return Overview(releases: steps.map {
                            Overview.Release(date: now.addingTimeInterval($0.hours * 3600), gain: $0.gain, free: $0.free)
                        }, tenths: tenths,
                        urgency: Overview.Urgency(paused: low ? ["low"] : [], lowest: low ? 7.3 : nil,
                                                  lowRunsAgain: low ? now.addingTimeInterval(75 * 3600) : nil),
                        tokens: Overview.Tokens(zone: zone, today: calendar.startOfDay(for: now), prepared: true, sums: sums))
    }

    private static func tokenUse(_ summary: Summary, days: Overview.Tokens, at date: Date) -> TokenUse {
        let hours = Array(stride(from: days.first, through: date, by: 3600))
        var tokens: [String: [Int?]] = [:]
        for (index, group) in summary.groups.enumerated() {
            tokens[group.provider] = hours.enumerated().map { number, hour -> Int? in
                let time = Double(days.calendar.component(.hour, from: hour))
                let day = 1 + 0.7 * sin((time - 9) / 24 * 2 * .pi) + 0.2 * sin(Double(number) * 1.3)
                return Int(day * (index == 0 ? 1_200_000_000 : 90_000_000))
            }
        }
        return TokenUse(hours: hours, tokens: tokens)
    }

    /// Several people, one, nobody, or a read that failed. Among many stand the reader, an agent and one without a name.
    func people(_ period: UsagePeriod) -> PeopleReading {
        guard state != .offline else { return PeopleReading(error: .timeout) }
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
        let tokens = period == .fiveHour ? 6.3e9 : 2.1e11
        let people = zip(ids, weights).enumerated().map { index, person in
            PeopleUsage.Person(id: person.0, tokens: Int(tokens * person.1 / sum), share: person.1 / sum,
                               sessions: max(1, 40 - index * 7))
        }
        let usage = PeopleUsage(people: people, total: people.count)
        return PeopleReading(value: People(usage: usage, names: names), fetchedAt: date)
    }

    // MARK: The tasks

    var questions: Questions {
        let rows = rows(TaskQuery())
        return Questions(rows: rows, first: Array(rows.prefix(Questions.named)))
    }

    /// The answer of a hub to this question: filtered, the latest activity first, with its total and a next page.
    func tasks(_ query: TaskQuery, limit: Int) -> [TaskSection] {
        let rows = rows(query)
        let search = !query.search.isEmpty
        return [TaskSection(organization: "example",  // no ID, so nothing here opens the website
                            rows: Array(rows.prefix(search ? TaskQuery.largest : limit)),
                            total: search ? nil : min(rows.count, TaskSection.counted + 1),
                            next: search || rows.count <= limit ? nil : String(limit))]
    }

    private func rows(_ query: TaskQuery) -> [TaskRow] {
        let place = TaskSituation.allCases.firstIndex(of: query.situation) ?? 0
        let first = (query.scope == .mine ? 0 : 50_000) + place * 10_000
        return (0..<(counts.count(query.scope, query.situation) ?? 0)).map { number in
            let age = state == .big ? Double(number * 3700) : Double(number + 1) * 86400
            return TaskRow(taskId: String(format: "00000000-0000-0000-0000-%012d", first + number), orgId: nil,
                           title: t(.demoTask, ["n": String(number + 1)]),
                           urgency: number % 23 == 0 ? "urgent" : (number % 7 == 0 ? "high" : "normal"),
                           state: number % 13 == 2 ? "failed" : "open",
                           lastActivityAt: date.addingTimeInterval(-age).ISO8601Format())
        }.filter { row in
            (query.urgency.isEmpty || row.urgency == query.urgency)
                && (query.search.isEmpty || row.displayTitle.localizedCaseInsensitiveContains(query.search))
        }
    }
}
