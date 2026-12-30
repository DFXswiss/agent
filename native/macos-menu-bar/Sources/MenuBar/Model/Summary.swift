import Foundation

enum ReadError: Error { case badResponse, timeout, processFailed, unpaired }

extension Optional where Wrapped == Double {
    /// A percentage the hub may send, or nothing.
    var asPercent: Double? { flatMap { (0...100).contains($0) ? $0 : nil } }
}

struct FreeCurve: Sendable {
    let dates: [Date]
    let values: [Double]

    func reach(_ mark: Double) -> Date? {
        zip(dates, values).first { $0.1 >= mark - 0.05 }?.0
    }
}

/// What the hub says of a total beside its share. An older hub sends less.
struct TotalCounts: Sendable {
    /// The subscriptions "usable" is counted of.
    var counted: Int?
    /// How many ask the person to act.
    var asking = 0
}

/// The subscriptions of one provider, as the hub groups them.
struct ProviderGroup: Sendable {
    let provider: String
    let total: Int
    let usable: Int
    let accounts: Int
    let free: Double?
    let subscriptions: [Double?]
    let curve: FreeCurve?
    var counts = TotalCounts()
}

/// The subscriptions of DFX Workspace in one answer of `GET /v1/me/subscriptions/summary`.
struct Summary: Sendable {
    /// The urgencies the hub can pause, the first one first. An urgent task never pauses.
    static let pausable = ["low", "normal", "high"]

    let free: Double?
    let total: Int
    let usable: Int
    let subscriptions: [Double?]
    let groups: [ProviderGroup]
    let thresholds: [String: Double]?
    /// The lowest free share of the organizations that hold a task now, over all of their quotas.
    let organizationFree: Double?
    var counts = TotalCounts()
    /// How many tasks the hub holds now.
    var held = 0
    /// That lowest share is the one of the general quota, which the preview is about.
    var generalDecides = true

    func group(_ provider: String?) -> ProviderGroup? { groups.first { $0.provider == provider } }

    /// The figure the thresholds are compared with. The hub sends no state "paused", only figures and thresholds.
    var compared: Double? { organizationFree ?? free }

    var paused: [String] {
        guard let thresholds, let compared else { return [] }
        return Self.pausable.filter { urgency in thresholds[urgency].asPercent.map { compared < $0 } ?? false }
    }

    var urgencyKnown: Bool {
        // A held task stays held for a while after its share has recovered.
        !paused.isEmpty || held == 0 && Self.pausable.allSatisfy { thresholds?[$0].asPercent != nil }
    }

    /// The preview over every provider. The hub sends one line per provider and no line of the total.
    var combined: FreeCurve? {
        var dates: [Date] = []
        var sums: [Double] = []
        var weight = 0.0
        for group in groups where group.accounts > 0 {
            guard let curve = group.curve, curve.dates.count == curve.values.count else { return nil }
            if weight == 0 {
                dates = curve.dates
                sums = Array(repeating: 0, count: dates.count)
            }
            guard dates == curve.dates else { return nil }
            let accounts = Double(group.accounts)
            for index in sums.indices { sums[index] += accounts * curve.values[index] }
            weight += accounts
        }
        guard weight > 0, !dates.isEmpty else { return nil }
        return FreeCurve(dates: dates, values: sums.map { $0 / weight })
    }

    var lowRunsAgain: Date? {
        guard generalDecides else { return nil }
        if let organizationFree, let free, abs(organizationFree - free) >= 0.5 { return nil }
        guard paused.contains("low"), let mark = thresholds?["low"] else { return nil }
        return combined?.reach(mark)
    }
}

struct SummaryResponse: Decodable {
    let ok: Bool
    let answer: Answer

    struct Answer: Decodable {
        let order: Order?
        let general: General?
        let urgencyHolds: Holds?
    }
    struct Order: Decodable { let id: String }
    struct General: Decodable {
        let sections: [Section]
        let preview: Preview?
    }
    struct Section: Decodable, Counted {
        let category: String
        let total: Int?
        let usable: Int?
        let counted: Int?
        let asking: Int?
        let headline: Headline?
        let subscriptions: [Subscription]?
        let groups: [Group]?
    }
    struct Headline: Decodable {
        let accounts: Int?
        let freePercent: Double?
    }
    struct Group: Decodable, Counted {
        let provider: String
        let total: Int?
        let usable: Int
        let counted: Int?
        let asking: Int?
        let headline: Headline?
        let subscriptions: [Subscription]?
    }
    struct Subscription: Decodable { let freePercent: Double? }
    struct Preview: Decodable {
        let x: [String]
        let lines: [Line]
    }
    struct Line: Decodable {
        let category: String
        let provider: String?
        let values: [Double?]?
    }
    struct Holds: Decodable {
        let orgs: [Org]?
        let thresholds: [String: Double]?
    }
    /// An organization that holds tasks now.
    struct Org: Decodable {
        let held: Int
        let general: Double?
        /// The lowest share of its quotas. The hub judges each task by the quota it draws on, so every one counts.
        let lowest: Double?

        private struct Field: CodingKey {
            let stringValue: String
            var intValue: Int? { nil }
            init(stringValue: String) { self.stringValue = stringValue }
            init?(intValue: Int) { nil }
        }

        init(from decoder: Decoder) throws {
            let fields = try decoder.container(keyedBy: Field.self)
            let count = Field(stringValue: "held")
            held = try fields.decodeIfPresent(Int.self, forKey: count) ?? 0
            general = try fields.decodeIfPresent(Double.self, forKey: Field(stringValue: "general"))
            // The other fields are the ID of the organization, which is no number, and one share per quota.
            lowest = fields.allKeys.filter { $0.stringValue != count.stringValue }
                .compactMap { try? fields.decode(Double.self, forKey: $0) }.min()
        }
    }

    static func decode(_ data: Data) throws -> Self {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(Self.self, from: data)
        guard response.ok else { throw ReadError.badResponse }
        return response
    }

    func summary() throws -> Summary {
        guard let general = answer.general,
              let workspace = general.sections.first(where: { $0.category == "workspace" }) else {
            throw ReadError.badResponse
        }
        let dates = general.preview?.x.compactMap(HubTime.parse) ?? []
        let groups = (workspace.groups ?? []).map { group -> ProviderGroup in
            let line = general.preview?.lines.first { $0.category == "workspace" && $0.provider == group.provider }
            var curve: FreeCurve?
            // A line with a point the hub has no figure for cannot say what becomes free when.
            let values = line?.values?.compactMap { $0 }
            if let values, dates.count == general.preview?.x.count, line?.values?.count == dates.count,
               values.count == dates.count {
                curve = FreeCurve(dates: dates, values: values)
            }
            return ProviderGroup(provider: group.provider, total: group.total ?? 0, usable: group.usable,
                                 accounts: group.headline?.accounts ?? 0, free: group.headline?.freePercent,
                                 subscriptions: group.subscriptions?.map(\.freePercent) ?? [], curve: curve,
                                 counts: group.counts)
        }
        let orgs = answer.urgencyHolds?.orgs ?? []
        let lowest = orgs.compactMap(\.lowest).min()
        return Summary(free: workspace.headline?.freePercent, total: workspace.total ?? 0,
                       usable: workspace.usable ?? 0,
                       subscriptions: workspace.subscriptions?.map(\.freePercent) ?? [], groups: groups,
                       thresholds: answer.urgencyHolds?.thresholds,
                       organizationFree: lowest, counts: workspace.counts, held: orgs.reduce(0) { $0 + $1.held },
                       generalDecides: lowest == orgs.compactMap(\.general).min())
    }
}

/// The counts a section and a group of the answer share.
protocol Counted {
    var counted: Int? { get }
    var asking: Int? { get }
}

extension Counted {
    var counts: TotalCounts { TotalCounts(counted: counted, asking: asking ?? 0) }
}
