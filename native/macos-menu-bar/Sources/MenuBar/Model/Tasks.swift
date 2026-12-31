import Foundation

enum WindowPage: String, CaseIterable, Sendable { case subscriptions, tasks, settings }
enum TaskScope: String, CaseIterable, Sendable { case mine, all }
/// `pending` waits and goes on by itself, `unknown` runs on a device that does not answer: neither is shown as running
/// (ADR-4759).
enum TaskSituation: String, CaseIterable, Sendable { case answer, person, working, pending, unknown, stuck }

enum Platform {
    private static let origin = "https://agent.dfx.swiss"

    /// An ID of the hub: 36 lower-case hexadecimal characters and dashes. Nothing else reaches an address or a command.
    static func valid(_ id: String) -> Bool {
        id.utf8.count == 36 && id.utf8.allSatisfy { byte in
            (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte)
                || (UInt8(ascii: "a")...UInt8(ascii: "f")).contains(byte) || byte == UInt8(ascii: "-")
        }
    }

    static func task(_ id: String?, organization: String?) -> URL? {
        guard let id, let organization, valid(id), valid(organization) else { return nil }
        return URL(string: "\(origin)/o/\(organization)/t/\(id)")
    }

    static func list(_ situation: TaskSituation, organization: String?) -> URL? {
        guard let organization, valid(organization) else { return nil }
        return URL(string: "\(origin)/o/\(organization)/situation?show=\(situation.rawValue)")
    }

    /// The page with every person of a period. The default period stands in no address of the web client.
    static func people(_ period: UsagePeriod) -> URL? {
        URL(string: "\(origin)/subscriptions/usage/people" + (period == .fiveHour ? "" : "?period=\(period.rawValue)"))
    }
}

struct TaskRow: Decodable, Sendable {
    let taskId: String?
    let orgId: String?
    var title: String?
    var urgency: String?
    var state: String?
    var lastActivityAt: String?

    var activity: Date? { lastActivityAt.flatMap(HubTime.parse) }
    var url: URL? { Platform.task(taskId, organization: orgId) }

    var displayTitle: String {
        var text = title ?? ""
        for prefix in ["# ", "Task: "] where text.hasPrefix(prefix) { text.removeFirst(prefix.count) }
        return text.isEmpty ? t(.untitled) : text
    }
}

/// The counters of `GET /v1/me/tasks/counts`, of the person's own tasks and of every readable one.
struct TaskCounts: Sendable {
    let mine: [String: Int]
    let all: [String: Int]

    func count(_ scope: TaskScope, _ situation: TaskSituation) -> Int? {
        (scope == .mine ? mine : all)[situation.rawValue]
    }
    var questions: Int? { count(.mine, .answer) }

    static func badge(_ count: Int?) -> String? {
        count.flatMap { $0 > 0 ? capped($0) : nil }
    }
    static func capped(_ count: Int) -> String { count > 99 ? "99+" : String(count) }

    /// The figures by situation, or nothing while the hub is still counting.
    static func decode(_ data: Data) throws -> [String: Int]? {
        struct Response: Decodable {
            struct Counts: Decodable {
                let bySituation: [String: Int?]?
                let counting: Counting?
            }
            // Its content is a reason; that it is there says the figures follow.
            struct Counting: Decodable {
                init(from decoder: Decoder) throws {}
            }
            let ok: Bool
            let answer: Counts
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(Response.self, from: data)
        guard response.ok else { throw ReadError.badResponse }
        if response.answer.counting != nil { return nil }
        return response.answer.bySituation?.compactMapValues { $0 } ?? [:]
    }
}

/// What a list of tasks is asked for. The hub filters and orders it; only a title is searched on this Mac, by
/// `agent-platform`, because titles are sealed for the hub.
struct TaskQuery: Hashable, Sendable {
    /// How many tasks of an organization one page holds.
    static let page = 20
    /// The most rows one answer holds, of the hub and of a search.
    static let largest = 200
    static let urgencies = ["urgent", "high", "normal", "low"]

    var scope: TaskScope = .mine
    var situation: TaskSituation = .answer
    /// Nothing for any urgency.
    var urgency = ""
    /// Part of a title, or nothing.
    var search = ""

    /// The filters as the hub names them.
    var filter: String {
        "situation=\(situation.rawValue)" + (scope == .mine ? "&mine=1" : "") + (urgency.isEmpty ? "" : "&urgency=\(urgency)")
    }
}

/// The tasks of one organization, in the order of the hub: the latest activity first.
struct TaskSection: Sendable {
    let organization: String
    /// The name of the organization, when its list could be opened.
    var name: String?
    var rows: [TaskRow] = []
    /// How many tasks the filters leave, counted by the hub up to one more than `counted`. A search has no such figure.
    var total: Int?
    /// Where the next page begins, or nothing at the end.
    var next: String?

    static let counted = 1000
}

/// The questions that wait for the person.
struct Questions: Sendable {
    /// How many the small overview names.
    static let named = 3

    /// Every one the hub listed, without a title.
    var rows: [TaskRow] = []
    /// The first ones, with their titles.
    var first: [TaskRow] = []
}
