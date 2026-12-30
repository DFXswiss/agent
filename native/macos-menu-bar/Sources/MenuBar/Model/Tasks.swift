import Foundation

enum WindowPage: String, CaseIterable, Sendable { case subscriptions, tasks, settings }
enum TaskScope: String, CaseIterable, Sendable { case mine, all }
enum TaskSituation: String, CaseIterable, Sendable { case answer, person, working, stuck }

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
    var titleEventId: String?
    var nameEventId: String?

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

struct TaskListKey: Hashable, Sendable {
    let scope: TaskScope
    let situation: TaskSituation
    static let questions = TaskListKey(scope: .mine, situation: .answer)
    static let all = TaskScope.allCases.flatMap { scope in
        TaskSituation.allCases.map { TaskListKey(scope: scope, situation: $0) }
    }

    var lifetime: TimeInterval { self == .questions ? 3600 : 120 }
}

struct TaskList: Sendable {
    var rows: [TaskRow] = []
    var total: Int?
    var loading = false
    var failed = false
    var fetchedAt: Date?
    var counter: Int?
    var query = ""

    func needsSearch(_ trimmed: String) -> Bool {
        trimmed.count >= 2 && (total ?? 0) > rows.count
    }

    func needsLoad(_ key: TaskListKey, count: Int?, at now: Date) -> Bool {
        guard !loading, let fetchedAt else { return !loading }
        return count != counter || now.timeIntervalSince(fetchedAt) > key.lifetime
    }
}

/// An answer of `agent-platform task overview`: the rows with their opened titles, and the workgroups it read.
struct TaskOverview: Sendable {
    let list: TaskList
    let workgroups: [String]
    let complete: Bool

    static func decode(_ data: Data) throws -> Self {
        struct Response: Decodable {
            struct Counts: Decodable { let total: Int }
            let counts: Counts
            let tasks: [TaskRow]
            let workgroups: [String]?
            let complete: Bool?
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(Response.self, from: data)
        return Self(list: TaskList(rows: response.tasks, total: response.counts.total),
                    workgroups: response.workgroups ?? [], complete: response.complete ?? true)
    }
}

enum TaskOrder: String, CaseIterable, Sendable {
    case urgency, oldest, newest

    static let urgencies = ["urgent", "high", "normal", "low"]

    /// Orders the loaded rows. The hub orders one workgroup at a time, these rows come from several.
    func sorted(_ rows: [TaskRow]) -> [TaskRow] {
        rows.map { row in
            (row, Self.urgencies.firstIndex(of: row.urgency ?? "normal") ?? 2, row.activity ?? Date.distantFuture)
        }.sorted { lhs, rhs in
            if self == .urgency && lhs.1 != rhs.1 { return lhs.1 < rhs.1 }
            return self == .newest ? lhs.2 > rhs.2 : lhs.2 < rhs.2
        }.map { $0.0 }
    }
}

struct TaskPage: Sendable {
    private(set) var limit = 20
    mutating func more() { limit += 20 }
    mutating func reset() { limit = 20 }
    func shown(_ rows: [TaskRow]) -> [TaskRow] { Array(rows.prefix(limit)) }
}
