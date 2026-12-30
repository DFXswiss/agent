import Foundation

/// The running windows `GET /v1/me/subscriptions/usage` counts, the default of the web client first.
enum UsagePeriod: String, CaseIterable, Sendable {
    case fiveHour = "five_hour"
    case week
}

/// Who used how many tokens in one period. The shares and the order are those of the hub.
struct PeopleUsage: Sendable {
    struct Person: Equatable, Sendable {
        let id: String
        let tokens: Int
        /// The part of the tokens of everybody, 0 to 1.
        let share: Double
        let sessions: Int
    }

    let people: [Person]
    let total: Int

    static func decode(_ data: Data) throws -> Self {
        struct Response: Decodable {
            struct Answer: Decodable {
                let people: [Lenient<Row>]
                let peopleTotal: Total
            }
            struct Total: Decodable { let people: Int }
            struct Row: Decodable {
                let userId: String
                let tokens: Int
                let tokenShare: Double
                let sessions: Int
            }
            let ok: Bool
            let answer: Answer
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let response = try? decoder.decode(Response.self, from: data), response.ok else {
            throw ReadError.badResponse
        }
        // A malformed or repeated row is left out, as in the web client.
        var seen: Set<String> = []
        let people = response.answer.people.compactMap(\.value).compactMap { row -> Person? in
            guard Platform.valid(row.userId), row.tokens >= 0, row.sessions >= 0, (0...1).contains(row.tokenShare),
                  seen.insert(row.userId).inserted else { return nil }
            return Person(id: row.userId, tokens: row.tokens, share: row.tokenShare, sessions: row.sessions)
        }
        return Self(people: people, total: response.answer.peopleTotal.people)
    }
}

/// An element of a list that is nothing when it does not decode, so one bad row does not lose the others.
struct Lenient<Value: Decodable>: Decodable {
    let value: Value?

    init(from decoder: Decoder) throws { value = try? Value(from: decoder) }
}

/// The names of the people, in memory only.
struct PeopleNames: Sendable {
    /// The person this Mac is paired for.
    var me: String?
    var members: [String: String] = [:]
    /// The agents of that person. The tool names nobody else's.
    var agents: Set<String> = []

    func knows(_ id: String) -> Bool { id == me || members[id] != nil || agents.contains(id) }

    /// The name as the web client writes it, never the ID.
    func name(_ id: String) -> String {
        if id == me { return t(.you) }
        if let name = members[id] { return name }
        guard agents.contains(id) else { return t(.personUnknown) }
        return me.flatMap { members[$0] }.map { t(.agentOf, ["name": $0]) } ?? t(.agentUnknown)
    }

    /// Adds the members of an organization. The first organization that names a person counts.
    mutating func add(_ list: MemberList) {
        for member in list.members {
            if member.isMe == true { me = member.userId }
            guard let name = member.name, !name.isEmpty, members[member.userId] == nil else { continue }
            members[member.userId] = name
        }
    }
}

/// The answer of `agent-platform org list`.
struct OrganizationList: Decodable, Sendable {
    struct Organization: Decodable, Sendable {
        let orgId: String
        var name: String?
    }
    let orgs: [Organization]
}

/// The answer of `agent-platform member list`.
struct MemberList: Decodable, Sendable {
    struct Member: Decodable, Sendable {
        let userId: String
        let name: String?
        let isMe: Bool?
    }
    let members: [Member]
}

/// The use of one period with the names of its people.
struct People: Sendable {
    let usage: PeopleUsage
    let names: PeopleNames
}

/// The last answer for one period and why the newest attempt failed.
struct PeopleReading: Sendable {
    var value: People?
    var fetchedAt: Date?
    var error: ReadError?
}
