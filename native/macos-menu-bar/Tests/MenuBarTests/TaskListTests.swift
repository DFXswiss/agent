import XCTest
@testable import MenuBar

/// Answers every list with one row that names how often it was asked, and holds the answers a test holds back.
private actor Lists: AgentReading {
    struct Call: Equatable {
        let query: TaskQuery
        let limit: Int
    }

    private(set) var calls: [Call] = []
    private(set) var pages = 0
    private var gate: Gate?
    private var error: ReadError?
    private var length = 1

    func hold(_ gate: Gate?) { self.gate = gate }
    func fail(_ error: ReadError?) { self.error = error }
    func lengthen(_ length: Int) { self.length = length }

    func fetchSummary() -> Summary { Summary(free: 40) }
    func fetchCounts() -> TaskCounts { TaskCounts(mine: ["answer": 1], all: [:]) }

    func fetchTasks(_ query: TaskQuery, limit: Int) async throws -> [TaskSection] {
        calls.append(Call(query: query, limit: limit))
        let number = calls.count
        await gate?.wait()
        if let error { throw error }
        let rows = (0..<length).map { TaskRow(taskId: "\(number)-\($0)", orgId: nil) }
        return [TaskSection(organization: "a", name: "First", rows: rows, total: 50, next: "next"),
                TaskSection(organization: "b", name: "Second")]
    }

    func fetchMore(_ query: TaskQuery, of section: TaskSection) async throws -> TaskSection {
        pages += 1
        if let error { throw error }
        var section = section
        section.rows.append(TaskRow(taskId: "more", orgId: nil))
        section.next = nil
        return section
    }
}

@MainActor
final class TaskListTests: XCTestCase {
    private var date = HubTime.parse("2026-12-30T12:00:00Z")!

    override func setUp() async throws { read(as: .en) }

    private func make(_ lists: Lists) -> (MenuBarStore, WindowState) {
        let store = MenuBarStore(defaults: isolatedDefaults(), client: lists, locate: { true },
                                 now: { [unowned self] in date })
        return (store, WindowState(store: store, page: .tasks))
    }

    private func ids(_ store: MenuBarStore) -> [String?]? { store.tasks.value?.first?.rows.map(\.taskId) }

    func testEveryShowingReadsTheListAndTheOneBeforeIsGone() async {
        let lists = Lists()
        let (store, state) = make(lists)
        defer { store.stop() }
        state.load()
        await store.tasksJob?.value
        XCTAssertEqual(ids(store), ["1-0"])
        state.navigate(.settings)
        XCTAssertNil(store.tasks.value, "a page that is gone leaves nothing behind")
        await store.refreshAll()
        var calls = await lists.calls.count
        XCTAssertEqual(calls, 1, "no page, no read")
        state.navigate(.tasks)
        XCTAssertEqual(state.tasks.message, "Loading…")
        await store.tasksJob?.value
        XCTAssertEqual(ids(store), ["2-0"])
        state.load()
        XCTAssertEqual(ids(store), ["2-0"], "the same list stays until its new answer")
        await store.tasksJob?.value
        XCTAssertEqual(ids(store), ["3-0"])
        await store.refreshAll()
        await store.tasksJob?.value
        calls = await lists.calls.count
        XCTAssertEqual(calls, 4)
    }

    func testAnotherQuestionToTheHubShowsNoRowsOfTheOneBefore() async {
        let lists = Lists()
        let (store, state) = make(lists)
        defer { store.stop() }
        state.load()
        await store.tasksJob?.value
        for change in [{ $0.urgency = "high" }, { $0.situation = .stuck }, { $0.scope = .all }] as [(inout TaskFilters) -> Void] {
            change(&state.filters)
            XCTAssertNil(store.tasks.value)
            await store.tasksJob?.value
            XCTAssertEqual(ids(store)?.count, 1)
        }
        let queries = await lists.calls.map(\.query)
        XCTAssertEqual(queries, [TaskQuery(), TaskQuery(urgency: "high"), TaskQuery(situation: .stuck, urgency: "high"),
                                 TaskQuery(scope: .all, situation: .stuck, urgency: "high")])
    }

    func testOnlyTheLastTextIsSearchedAndALateAnswerStaysHidden() async {
        let lists = Lists()
        let (store, state) = make(lists)
        defer { store.stop() }
        state.load()
        await store.tasksJob?.value
        state.filters.text = "x"
        XCTAssertNotNil(store.tasks.value, "one letter is no search")
        let gate = Gate()
        await lists.hold(gate)
        state.load()
        let late = store.tasksJob
        while await lists.calls.count < 2 { await Task.yield() }
        for text in ["ol", " old", "new "] { state.filters.text = text }
        XCTAssertEqual(state.tasks.message, "Loading…")
        await lists.hold(nil)
        await gate.release()
        await late?.value
        XCTAssertNil(store.tasks.value)
        await store.tasksJob?.value
        let queries = await lists.calls.map(\.query.search)
        XCTAssertEqual(queries, ["", "", "new"])
        XCTAssertEqual(ids(store), ["3-0"])
    }

    func testMoreAddsOnePageAndARefreshReadsAsFarAsTheListIsShown() async {
        let lists = Lists()
        await lists.lengthen(30)
        let (store, state) = make(lists)
        defer { store.stop() }
        // The first agent a check names drops the list, so it is known before.
        await store.refreshAll()
        state.load()
        await store.tasksJob?.value
        store.moreTasks("b")
        XCTAssertNil(store.tasksJob, "this list has no next page")
        store.moreTasks("a")
        store.moreTasks("a")
        await store.tasksJob?.value
        XCTAssertEqual(ids(store)?.count, 31)
        store.moreTasks("a")
        XCTAssertNil(store.tasksJob)
        let pages = await lists.pages
        XCTAssertEqual(pages, 1)
        await store.refreshAll()
        await store.tasksJob?.value
        let limits = await lists.calls.map(\.limit)
        XCTAssertEqual(limits, [20, 31])
    }

    func testAFailedReadMarksTheLastRowsWithTheirTime() async {
        let lists = Lists()
        let (store, state) = make(lists)
        defer { store.stop() }
        await lists.fail(.timeout)
        state.load()
        await store.tasksJob?.value
        XCTAssertEqual(state.tasks.message, "The tasks could not be loaded.")
        XCTAssertTrue(state.tasks.retry)
        await lists.fail(nil)
        state.showTasks()
        await store.tasksJob?.value
        XCTAssertNil(state.tasks.message)
        await lists.fail(.timeout)
        date = date.addingTimeInterval(600)
        store.moreTasks("a")
        await store.tasksJob?.value
        XCTAssertEqual(ids(store), ["2-0"])
        XCTAssertTrue(state.tasks.message?.hasPrefix("The tasks could not be loaded. As of ") == true)
        XCTAssertTrue(state.tasks.retry)
        XCTAssertFalse(store.offline)
    }

    // MARK: What the page shows

    private func model(_ sections: [TaskSection], filters: TaskFilters = TaskFilters()) -> TasksModel {
        TasksModel(Reading(value: sections, fetchedAt: date), filters: filters, counts: nil, now: date)
    }

    func testTheRowsKeepTheOrderAndTheTotalOfTheHub() {
        let rows = [("a", "low", "2026-12-28"), ("b", "urgent", "2026-12-30"), ("c", "high", "2026-12-29")].map {
            TaskRow(taskId: $0.0, orgId: nil, urgency: $0.1, lastActivityAt: $0.2 + "T00:00:00Z")
        }
        let organization = TaskFixture.groupID(1)
        let one = model([TaskSection(organization: organization, name: "Only", rows: rows, total: 57, next: "next")])
        XCTAssertEqual(one.sections.map { $0.rows.map(\.id) }, [["a", "b", "c"]])
        XCTAssertEqual(one.sections[0].total, "Tasks: 57")
        XCTAssertNil(one.sections[0].heading, "one organization needs no name")
        XCTAssertTrue(one.sections[0].more)
        XCTAssertEqual(one.sections[0].url?.absoluteString,
                       "https://agent.dfx.swiss/o/\(organization)/situation?show=answer")

        let several = model([TaskSection(organization: "a", name: "First", rows: [rows[0]], total: 1000),
                             TaskSection(organization: "b", rows: [rows[1]], total: 1001),
                             TaskSection(organization: "c", name: "Empty", total: 0)])
        XCTAssertEqual(several.sections.map(\.heading), ["First", "Organization without a readable name"])
        XCTAssertEqual(several.sections.map(\.total), ["Tasks: 1,000", "Tasks: more than 1,000"])
        XCTAssertEqual(several.sections.map(\.more), [false, false])
    }

    func testASearchNamesNoTotalAndSaysWhenItEnds() {
        let row = TaskRow(taskId: "a", orgId: nil)
        func total(_ count: Int) -> String? {
            model([TaskSection(organization: "a", rows: Array(repeating: row, count: count))]).sections.first?.total
        }
        XCTAssertNil(total(199))
        XCTAssertEqual(total(200), "The search shows the first 200 matches.")
    }

    func testAnEmptyListNamesItsSituationAndAFilterSaysThatNothingMatches() {
        XCTAssertEqual(TaskSituation.allCases.map { model([], filters: TaskFilters(situation: $0)).message },
                       ["No question or approval waits.", "No task waits for a person.", "No agent is running.",
                        "No task waits to go on by itself.", "Every computer with a task says whether it works.",
                        "Nothing is stuck."])
        for filters in [TaskFilters(text: "ab"), TaskFilters(urgency: "low")] {
            XCTAssertEqual(model([TaskSection(organization: "a", total: 0)], filters: filters).message,
                           "No task matches the filters.")
        }
        XCTAssertEqual(TasksModel(Reading(), filters: TaskFilters(), counts: nil).message, "Loading…")
    }

    func testRowNamesItsUrgencyAndFailure() throws {
        let row = TaskRow(taskId: "a", orgId: nil, title: "", urgency: "high", state: "failed")
        let model = TasksModel.Row(row, now: date)
        XCTAssertEqual(model.details, "High, Failed")
        XCTAssertEqual(model.title, "Task without a readable title")
        XCTAssertEqual(model.age, "—")
        XCTAssertNil(model.url)
        XCTAssertEqual(TasksModel.Row(TaskRow(taskId: "a", orgId: nil, urgency: "normal"), now: date).details, "")
        let activity = try XCTUnwrap(TaskRow(taskId: "a", orgId: nil, lastActivityAt: "2026-01-02T00:00:00.001Z").activity)
        XCTAssertEqual(activity.timeIntervalSince1970, 1_767_312_000.001, accuracy: 0.0001)
    }
}
