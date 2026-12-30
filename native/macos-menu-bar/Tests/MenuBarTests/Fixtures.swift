import XCTest
@testable import MenuBar

actor CommandScript {
    typealias Replies = [[String]: Result<Data, Error>]

    private(set) var calls: [[String]] = []
    private var replies: Replies = [:]

    func set(_ replies: Replies) {
        self.replies = replies
        calls = []
    }

    func run(_ arguments: [String]) throws -> Data {
        calls.append(arguments)
        guard let reply = replies[arguments] else { throw ReadError.badResponse }
        return try reply.get()
    }
}

actor Gate {
    private var pending: [CheckedContinuation<Void, Never>] = []
    private var released = false

    func wait() async {
        if !released { await withCheckedContinuation { pending.append($0) } }
    }

    func release() {
        released = true
        pending.forEach { $0.resume() }
        pending.removeAll()
    }
}

enum TaskFixture {
    struct Row {
        let id: String
        let title: String?
        let titleEvent: String?
        let nameEvent: String?
        let activity: String

        init(_ number: Int, _ title: String?, titleEvent: String? = "title-1", nameEvent: String? = nil, id: String? = nil) {
            self.id = id ?? TaskFixture.taskID(number)
            self.title = title
            self.titleEvent = titleEvent
            self.nameEvent = nameEvent
            activity = Date(timeIntervalSince1970: Double(number)).ISO8601Format()
        }

        func wire(overview: Bool) -> [String: Any] {
            var fields: [String: Any] = ["task_id": id, "last_activity_at": activity]
            if overview {
                fields["title"] = TaskFixture.nullable(title)
            } else {
                fields["title_event_id"] = TaskFixture.nullable(titleEvent)
                fields["name_event_id"] = TaskFixture.nullable(nameEvent)
            }
            return fields
        }
    }

    static func taskID(_ number: Int) -> String { String(format: "00000000-0000-0000-0000-%012d", number) }
    static func groupID(_ number: Int) -> String { String(format: "10000000-0000-0000-0000-%012d", number) }

    static func json(_ fields: [String: Any]) -> Data {
        // All values here are JSON fixture primitives.
        try! JSONSerialization.data(withJSONObject: fields)
    }

    static func overview(_ rows: [Row], workgroups: [Int] = [1], complete: Bool = true) -> Data {
        json(["counts": ["total": rows.count], "tasks": rows.map { $0.wire(overview: true) },
              "workgroups": workgroups.map(groupID), "complete": complete])
    }

    static func page(_ rows: [Row], next: String? = nil) -> Data {
        json(["ok": true, "answer": ["tasks": rows.map { $0.wire(overview: false) },
                                      "next_before": nullable(next)]])
    }

    static func count(_ total: Int) -> Data { json(["ok": true, "answer": ["total": total]]) }
    static func title(_ title: String?) -> Data { json(["title": nullable(title)]) }

    private static func nullable(_ value: String?) -> Any { value.map { $0 as Any } ?? NSNull() }

    static func pageCommand(_ group: Int, _ scope: TaskScope, _ situation: TaskSituation) -> [String] {
        let path = "/v1/workgroups/\(groupID(group))/tasks?limit=200&order=activity&situation=\(situation.rawValue)"
        return ["api", "GET", path + (scope == .mine ? "&mine=1" : "")]
    }

    static func countCommand(_ scope: TaskScope, _ situation: TaskSituation) -> [String] {
        let path = "/v1/me/tasks/counts?situation=\(situation.rawValue)"
        return ["api", "GET", path + (scope == .mine ? "&mine=1" : "")]
    }

    static func overviewCommand(_ scope: TaskScope, _ situation: TaskSituation) -> [String] {
        ["task", "overview"] + (scope == .mine ? ["--mine"] : []) + ["--overview", situation.rawValue, "--limit", "200"]
    }

    static func showCommand(_ id: String) -> [String] { ["task", "show", "--task", id, "--limit", "1"] }

    static func fast(_ rows: [Row], total: Int? = nil) -> CommandScript.Replies {
        [pageCommand(1, .all, .person): .success(page(rows)),
         countCommand(.all, .person): .success(count(total ?? rows.count))]
    }
}

func warmTitleDirectory(rows: [TaskFixture.Row], scope: TaskScope = .all, situation: TaskSituation = .person,
                       workgroups: [Int] = [1]) async throws -> (CommandScript, AgentClient) {
    let script = CommandScript()
    let client = AgentClient(run: { try await script.run($0) })
    let command = TaskFixture.overviewCommand(scope, situation)
    await script.set([command: .success(TaskFixture.overview(rows, workgroups: workgroups))])
    _ = try await client.fetchList(scope: scope, situation: situation)
    return (script, client)
}
