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
    private(set) var released = false

    func wait() async {
        if !released { await withCheckedContinuation { pending.append($0) } }
    }

    func release() {
        released = true
        pending.forEach { $0.resume() }
        pending.removeAll()
    }
}

/// The answers of the hub and of the tool to a list of tasks. All values are JSON primitives.
enum TaskFixture {
    static let organizations = ["org", "list"]

    static func taskID(_ number: Int) -> String { String(format: "00000000-0000-0000-0000-%012d", number) }
    static func groupID(_ number: Int) -> String { String(format: "10000000-0000-0000-0000-%012d", number) }

    static func json(_ fields: [String: Any]) -> Data { try! JSONSerialization.data(withJSONObject: fields) }

    static func orgs(_ numbers: [Int]) -> Data {
        json(["orgs": numbers.map { ["org_id": groupID($0), "name": "Example \($0)"] }])
    }

    /// A page of the hub, which knows no title.
    static func page(_ numbers: [Int], total: Int, next: String? = nil) -> Data {
        json(["ok": true, "answer": ["tasks": numbers.map { ["task_id": taskID($0), "org_id": groupID(1)] },
                                      "next_before": next.map { $0 as Any } ?? NSNull(), "total": total]])
    }

    /// The tool's list of the same tasks, with the titles it opened.
    static func titles(_ titles: [Int: String?]) -> Data {
        json(["tasks": titles.sorted { $0.key < $1.key }.map { number, title in
            ["task_id": taskID(number), "org_id": groupID(1), "title": title.map { $0 as Any } ?? NSNull()]
        }])
    }

    static func title(_ title: String?) -> Data { json(["title": title.map { $0 as Any } ?? NSNull()]) }

    static func pageCommand(_ organization: Int, _ filter: String) -> [String] {
        ["api", "GET", "/v1/orgs/\(groupID(organization))/tasks?\(filter)"]
    }

    static func showCommand(_ number: Int) -> [String] { ["task", "show", "--task", taskID(number), "--limit", "1"] }

    static func shown(_ numbers: [Int]) -> CommandScript.Replies {
        Dictionary(uniqueKeysWithValues: numbers.map { (showCommand($0), .success(title("Title \($0)"))) })
    }
}
