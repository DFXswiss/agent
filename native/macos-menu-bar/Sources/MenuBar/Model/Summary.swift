import Foundation

enum ReadError: Error { case badResponse, timeout, processFailed, unpaired }

extension Optional where Wrapped == Double {
    /// A percentage the hub may send, or nothing.
    var asPercent: Double? { flatMap { (0...100).contains($0) ? $0 : nil } }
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
    let free: Double?
    var counts = TotalCounts()
}

/// The subscriptions of DFX Workspace in one answer of `GET /v1/me/subscriptions/summary`. Every figure is the hub's.
struct Summary: Sendable {
    let free: Double?
    let total: Int
    let usable: Int
    let groups: [ProviderGroup]
    var counts = TotalCounts()
    /// Nothing while the hub does not serve it.
    var overview: Overview?
}

struct SummaryResponse: Decodable {
    let ok: Bool
    let answer: Answer

    struct Answer: Decodable {
        let order: Order?
        let general: General?
        let overview: Lenient<Overview>?
    }
    struct Order: Decodable { let id: String }
    struct General: Decodable { let sections: [Section] }
    struct Section: Decodable, Counted {
        let category: String
        let total: Int?
        let usable: Int?
        let counted: Int?
        let asking: Int?
        let headline: Headline?
        let groups: [Group]?
    }
    struct Headline: Decodable { let freePercent: Double? }
    struct Group: Decodable, Counted {
        let provider: String
        let total: Int?
        let usable: Int
        let counted: Int?
        let asking: Int?
        let headline: Headline?
    }

    static func decode(_ data: Data) throws -> Self {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(Self.self, from: data)
        guard response.ok else { throw ReadError.badResponse }
        return response
    }

    func summary() throws -> Summary {
        guard let workspace = answer.general?.sections.first(where: { $0.category == "workspace" }) else {
            throw ReadError.badResponse
        }
        let groups = (workspace.groups ?? []).map { group in
            ProviderGroup(provider: group.provider, total: group.total ?? 0, usable: group.usable,
                          free: group.headline?.freePercent, counts: group.counts)
        }
        return Summary(free: workspace.headline?.freePercent, total: workspace.total ?? 0,
                       usable: workspace.usable ?? 0, groups: groups, counts: workspace.counts,
                       overview: answer.overview?.value)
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
