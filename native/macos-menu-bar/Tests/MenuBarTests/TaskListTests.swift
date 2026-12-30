import XCTest
@testable import MenuBar

private actor DelayedLists: AgentReading {
    var calls: [String] = []
    var questions = 4
    let listTotal: Int
    init(total: Int = 900) { listTotal = total }
    var first: CheckedContinuation<Void, Never>?
    var late: CheckedContinuation<Void, Never>?

    func change() { questions += 1 }
    func release() { first?.resume(); first = nil }
    func finishSearch() { late?.resume(); late = nil }

    func fetchSummary() throws -> Summary { try SummaryResponse.decode(summaryAnswer).summary() }

    func fetchCounts() -> TaskCounts {
        TaskCounts(mine: ["answer": questions, "person": 2, "working": 40], all: ["working": 900])
    }

    func fetchList(scope: TaskScope, situation: TaskSituation, search: String) async -> TaskList {
        calls.append(search)
        if calls.count == 1 { await withCheckedContinuation { first = $0 } }
        if search == "old" { await withCheckedContinuation { late = $0 } }
        let row = TaskRow(taskId: String(calls.count), orgId: nil, title: search)
        return TaskList(rows: [row], total: listTotal)
    }
}

@MainActor
final class TaskListTests: XCTestCase {
    private func waitUntil(_ ready: () async -> Bool) async throws {
        for _ in 0..<150 {
            if await ready() { return }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTFail("List job did not reach the expected state")
    }

    func testBaseReloadRepeatsRemoteQueryAndKeepsPreviousRowUntilReplacement() async throws {
        let client = DelayedLists()
        let store = MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true })
        defer { store.stop() }
        store.load(.questions)
        try await waitUntil { await client.first != nil }
        await client.release()
        try await waitUntil { store.lists[.questions]?.loading == false }
        store.search(.questions, text: "abc")
        try await waitUntil { store.searches[.questions]?.loading == false }
        store.load(.questions, force: true)
        try await waitUntil { store.lists[.questions]?.loading == false }
        XCTAssertEqual(store.searches[.questions]?.rows.first?.taskId, "2")
        try await waitUntil { store.searches[.questions]?.loading == false }
        XCTAssertEqual(store.searches[.questions]?.rows.first?.taskId, "4")
        let calls = await client.calls
        XCTAssertEqual(calls, ["", "abc", "", "abc"])
    }

    func testInitialListAdoptsMatchingCounterAndReloadsOnMismatch() async throws {
        for total in [4, 5] {
            let client = DelayedLists(total: total)
            let store = MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true })
            defer { store.stop() }
            store.load(.questions)
            await store.refreshAll()
            try await waitUntil { await client.first != nil }
            await client.release()
            try await waitUntil { store.lists[.questions]?.loading == false }
            let calls = await client.calls
            XCTAssertEqual(calls.count, total == 4 ? 1 : 2)
            XCTAssertEqual(store.lists[.questions]?.counter, 4)
        }
    }

    func testListExpiryAndCounterChanges() async {
        let now = Date()
        let list = TaskList(fetchedAt: now, counter: 4)
        XCTAssertFalse(list.needsLoad(count: 4, at: now.addingTimeInterval(120)))
        XCTAssertTrue(list.needsLoad(count: 4, at: now.addingTimeInterval(121)))
        XCTAssertTrue(list.needsLoad(count: 5, at: now))
        XCTAssertTrue(list.needsLoad(count: nil, at: now))
        XCTAssertFalse(TaskList(loading: true).needsLoad(count: 4, at: now))
    }

    func testEveryRefreshReadsTheQuestionsAlsoWithTheSameCount() async throws {
        let client = DelayedLists(total: 4)
        let store = MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true })
        defer { store.stop() }
        await store.refreshAll()
        try await waitUntil { await client.first != nil }
        await client.release()
        try await waitUntil { store.lists[.questions]?.loading == false }
        XCTAssertEqual(store.lists[.questions]?.rows.first?.taskId, "1")
        await store.refreshAll()
        try await waitUntil { store.lists[.questions]?.loading == false }
        XCTAssertEqual(store.lists[.questions]?.rows.first?.taskId, "2")
        XCTAssertEqual(store.lists[.questions]?.counter, 4)
    }

    func testChangedCounterQueuesOneReloadAndOldSearchCannotWin() async throws {
        let client = DelayedLists()
        let store = MenuBarStore(defaults: isolatedDefaults(), client: client, locate: { true })
        defer { store.stop() }
        await store.refreshAll()
        for _ in 0..<100 {
            if await !client.calls.isEmpty { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        await store.refreshAll()
        await client.change()
        await store.refreshAll()
        await store.refreshAll()
        let initial = await client.calls
        XCTAssertEqual(initial, [""])
        await client.release()
        for _ in 0..<100 {
            if store.lists[.questions]?.loading != true { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        let calls = await client.calls
        XCTAssertEqual(calls, ["", ""])
        XCTAssertEqual(store.lists[.questions]?.counter, 5)
        store.search(.questions, text: "old")
        for _ in 0..<125 {
            if await client.calls.contains("old") { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        store.search(.questions, text: "ab")
        store.search(.questions, text: "new")
        await client.finishSearch()
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertTrue(store.searches[.questions]?.rows.isEmpty == true)
        for _ in 0..<125 {
            if store.searches[.questions]?.loading != true { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        let final = await client.calls
        XCTAssertEqual(final, ["", "", "old", "new"])
        XCTAssertEqual(store.searches[.questions]?.rows.first?.title, "new")
        store.search(.questions, text: "x")
        XCTAssertNil(store.searches[.questions])
    }

    func testUrgencyThenOldestAndTwentyRowPages() async throws {
        let data = Data(#"""
        {"counts":{"total":4},"tasks":[
          {"task_id":"a","urgency":"high","last_activity_at":"2026-01-03T00:00:00Z"},
          {"task_id":"b","urgency":"urgent","last_activity_at":"2026-01-04T00:00:00Z"},
          {"task_id":"c","urgency":"high","last_activity_at":"2026-01-02T00:00:00.001Z"},
          {"task_id":"d","urgency":"low","last_activity_at":"2026-01-01T00:00:00Z"}]}
        """#.utf8)
        let rows = try TaskOverview.decode(data).list.rows
        let activity = try XCTUnwrap(rows.first?.activity)
        XCTAssertEqual(activity.timeIntervalSince1970, 1767398400, accuracy: 0.001)
        XCTAssertEqual(rows[2].activity?.timeIntervalSince1970 ?? 0, 1767312000.001, accuracy: 0.0001)
        XCTAssertEqual(TaskOrder.urgency.sorted(rows).compactMap(\.taskId), ["b", "c", "a", "d"])
        XCTAssertEqual(TaskOrder.oldest.sorted(rows).compactMap(\.taskId), ["d", "c", "a", "b"])
        XCTAssertEqual(TaskOrder.newest.sorted(rows).compactMap(\.taskId), ["b", "a", "c", "d"])
        var page = TaskPage()
        let many = Array(repeating: rows, count: 11).flatMap { $0 }
        XCTAssertEqual(page.shown(many).count, 20)
        page.more()
        XCTAssertEqual(page.shown(many).count, 40)
        page.more()
        XCTAssertEqual(page.shown(many).count, 44)
        page.reset()
        XCTAssertEqual(page.shown(many).count, 20)
    }
}
