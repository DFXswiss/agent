import XCTest
@testable import MenuBar

final class NoticeTests: XCTestCase {
    private let marks = ["low": 12.0, "normal": 8, "high": 4, "urgent": 99]
    private let first = TaskRow(taskId: "a", orgId: "org", title: "First [text](x)")
    private let second = TaskRow(taskId: "b", orgId: nil, title: "Second")
    private let third = TaskRow(taskId: "c", orgId: "org", title: "Third")

    override func setUp() { read(as: .en) }

    private func read(_ known: NoticeState?, _ questions: [TaskRow]?, _ free: Double?,
                      settings: NoticeSettings = NoticeSettings()) -> (NoticeState, Notice?) {
        Notice.decide(known: known, questions: questions, free: free, thresholds: marks, settings: settings)
    }

    func testFirstSuccessfulReadOfEachPartIsSilent() {
        let (empty, firstFailure) = read(nil, nil, nil)
        XCTAssertNil(firstFailure)
        let (questions, baseline) = read(empty, [first], nil)
        XCTAssertNil(baseline)
        XCTAssertEqual(questions.questionIDs, ["a"])
        XCTAssertNil(questions.paused)
        let (known, initial) = read(questions, nil, 2)
        XCTAssertNil(initial)
        XCTAssertEqual(known.questionIDs, questions.questionIDs)
        XCTAssertEqual(known.paused, ["low": 12, "normal": 8, "high": 4])
        XCTAssertNil(read(known, [first], 2).1)
        XCTAssertNil(read(nil, [first, second], 1).1)
    }

    func testOneQuestionOpensItsTaskAndMayReturnAfterDisappearing() {
        let (known, _) = read(nil, [], 25)
        let (asked, notice) = read(known, [first, first], nil)
        XCTAssertEqual(notice, Notice(title: "Question for you", body: "A task waits for your answer.",
                                      target: .task(id: "a", organization: "org")))
        let (failed, again) = read(asked, nil, nil)
        XCTAssertEqual(failed, asked)
        XCTAssertNil(again)
        XCTAssertNil(read(failed, [first], 25).1)
        let (gone, removal) = read(asked, [], 25)
        XCTAssertNil(removal)
        XCTAssertEqual(read(gone, [first], 25).1, notice)
        XCTAssertEqual(read(gone, [second], 25).1?.target, .page(.tasks))
    }

    func testQuestionsLeadOneNoticeAndEveryCrossingIsRemembered() throws {
        let (known, _) = read(nil, [], 12)
        let (paused, message) = read(known, [first, second, third], 2)
        XCTAssertEqual(message, Notice(title: "3 new questions for you", body: """
            Urgency Low is paused. Less than 12% is free.
            Urgency Normal is paused. Less than 8% is free.
            Urgency High is paused. Less than 4% is free.
            """, target: .page(.tasks)))
        let restored = try JSONDecoder().decode(NoticeState.self, from: JSONEncoder().encode(paused))
        XCTAssertEqual(restored, paused)
        XCTAssertNil(read(restored, [third, first, second], 1).1)
        let (clear, recovery) = read(restored, [], 12)
        XCTAssertEqual(recovery, Notice(title: "Every urgency runs again", body: "12% is free again.",
                                        target: .page(.subscriptions)))
        XCTAssertEqual(clear.paused, [:])
        XCTAssertNil(read(clear, [], 13).1)
    }

    func testPartialRecoveryRearmsOnlyTheRecoveredUrgency() {
        let (known, _) = read(nil, [], 20)
        XCTAssertNil(read(known, [], 12).1)
        let (low, warning) = read(known, nil, 11.99)
        XCTAssertEqual(warning?.title, "Urgency Low is paused")
        XCTAssertEqual(warning?.target, .page(.subscriptions))
        XCTAssertNil(read(low, [], 8).1)
        let (normal, next) = read(low, nil, 7.99)
        XCTAssertEqual(next?.title, "Urgency Normal is paused")
        let (high, last) = read(normal, nil, 3.99)
        XCTAssertEqual(last?.title, "Urgency High is paused")
        let (partial, silent) = read(high, nil, 5)
        XCTAssertNil(silent)
        XCTAssertEqual(partial.paused, ["low": 12, "normal": 8])
        XCTAssertEqual(read(partial, nil, 3).1, last)
        XCTAssertNil(read(high, nil, 2).1)
        XCTAssertEqual(read(high, nil, 12).1?.title, "Every urgency runs again")
    }

    func testFailurePreservesEachPartWhileTheOtherPartCanNotify() {
        let (known, _) = read(nil, [], 20)
        let (paused, warning) = read(known, nil, 11)
        XCTAssertNotNil(warning)
        XCTAssertEqual(paused.questionIDs, known.questionIDs)
        let (asked, question) = read(paused, [first], nil)
        XCTAssertEqual(question?.body, "A task waits for your answer.")
        XCTAssertEqual(asked.paused, paused.paused)
        let (resumed, combined) = read(asked, [first, third], 16)
        XCTAssertEqual(combined?.target, .task(id: "c", organization: "org"))
        XCTAssertEqual(combined?.body, "A task waits for your answer.\nEvery urgency runs again. 16% is free again.")
        XCTAssertNil(read(resumed, nil, 16).1)
    }

    func testSwitchedOffNoticesStillAdvanceTheBaseline() {
        let off = NoticeSettings(questions: false, paused: false, resumed: false)
        let (known, _) = read(nil, [], 20)
        let (paused, muted) = read(known, [first], 1, settings: off)
        XCTAssertNil(muted)
        XCTAssertNil(read(paused, [first], 1).1)
        let (running, quiet) = read(paused, [], 15, settings: off)
        XCTAssertNil(quiet)
        XCTAssertNil(read(running, [], 15).1)
        XCTAssertEqual(read(running, [first], 9, settings: NoticeSettings(questions: false)).1?.target,
                       .page(.subscriptions))
        XCTAssertEqual(read(running, [first], 9, settings: NoticeSettings(paused: false, resumed: false)).1?.body,
                       "A task waits for your answer.")
        XCTAssertEqual(read(paused, [first], 15, settings: NoticeSettings(paused: false)).1?.title,
                       "Every urgency runs again")
    }

    func testMissingThresholdsDoNotAnnounceARecovery() {
        let (paused, _) = read(nil, [], 9)
        let (unknown, notice) = Notice.decide(known: paused, questions: nil, free: 30, thresholds: [:])
        XCTAssertNil(notice)
        XCTAssertEqual(unknown, paused)
        let (partial, event) = Notice.decide(known: paused, questions: nil, free: 30, thresholds: ["normal": 8])
        XCTAssertNil(event)
        XCTAssertEqual(partial.paused, ["low": 12])
        XCTAssertEqual(read(partial, nil, 30).1?.title, "Every urgency runs again")
        let (zero, _) = Notice.decide(known: paused, questions: nil, free: 1,
                                      thresholds: ["low": 0, "normal": 0, "high": 0])
        XCTAssertEqual(zero.paused, [:])
    }

    func testClickOpensOnlyCheckedTargets() {
        let id = "12345678-1234-1234-1234-123456abcdef"
        let task = NoticeDestination.info(.task(id: id, organization: id))
        XCTAssertEqual(NoticeDestination(task),
                       .task(URL(string: "https://agent.dfx.swiss/o/\(id)/t/\(id)")!))
        XCTAssertEqual(NoticeDestination(["task": "../", "organization": id]), .page(.tasks))
        XCTAssertEqual(NoticeDestination(NoticeDestination.info(.page(.subscriptions))), .page(.subscriptions))
        XCTAssertEqual(NoticeDestination(["page": "elsewhere"]), .page(.tasks))
    }
}

@MainActor
final class CenterSpy: NoticeCenter {
    var permissions = 0
    var notices: [Notice] = []
    func requestPermission() { permissions += 1 }
    func post(_ notice: Notice) { notices.append(notice) }
}

private actor NoticeFeed: AgentReading {
    private var reading = 0
    private var count = 0

    func fetchSummary() -> Summary {
        reading += 1
        return Summary(free: reading == 1 ? 50 : 4, thresholds: ["low": 12, "normal": 8, "high": 2])
    }

    func fetchCounts() -> TaskCounts {
        count += 1
        return TaskCounts(mine: ["answer": count], all: [:])
    }

    func fetchList(scope: TaskScope, situation: TaskSituation, search: String) -> TaskList {
        TaskList(rows: (1...count).map(row), total: count)
    }
}

private func row(_ number: Int) -> TaskRow {
    TaskRow(taskId: TaskFixture.taskID(number), orgId: TaskFixture.groupID(1), title: "Question \(number)")
}

@MainActor
final class NotifierTests: XCTestCase {
    override func setUp() async throws { read(as: .en) }

    func testDemoNeverAsksForPermissionOrDelivers() async {
        let center = CenterSpy()
        let store = MenuBarStore(defaults: isolatedDefaults(), locate: { false }, demo: .big, center: center)
        await store.refreshAll()
        XCTAssertEqual(center.permissions, 0)
        XCTAssertTrue(center.notices.isEmpty)
    }

    func testOneNoticePerRefreshAndItsStateSurvivesARestartWithoutTitles() async throws {
        let defaults = isolatedDefaults()
        let center = CenterSpy()
        let store = MenuBarStore(defaults: defaults, client: NoticeFeed(), locate: { true }, center: center)
        XCTAssertEqual(center.permissions, 1)
        await store.refreshAll()
        XCTAssertTrue(center.notices.isEmpty)
        await store.refreshAll()
        XCTAssertEqual(center.notices.map(\.title), ["Question for you"])
        XCTAssertEqual(center.notices.first?.body, """
            A task waits for your answer.
            Urgency Low is paused. Less than 12% is free.
            Urgency Normal is paused. Less than 8% is free.
            """)
        XCTAssertEqual(center.notices.first?.target,
                       .task(id: TaskFixture.taskID(2), organization: TaskFixture.groupID(1)))
        store.stop()
        let saved = try XCTUnwrap(defaults.data(forKey: Notifier.stateKey))
        XCTAssertFalse(String(decoding: saved, as: UTF8.self).contains("Question"))

        let restarted = Notifier(defaults: defaults, center: center)
        restarted.refresh(pairing: "agent", summary: store.summary.value, questions: store.lists[.questions]?.rows,
                          settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 1)
        restarted.refresh(pairing: "agent", summary: nil, questions: [row(1), row(2), row(3)],
                          settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 2)
        XCTAssertEqual(center.notices.last?.target,
                       .task(id: TaskFixture.taskID(3), organization: TaskFixture.groupID(1)))

        // Paired anew while the app did not run: the questions of the other person are no news.
        let other = Notifier(defaults: defaults, center: center)
        other.refresh(pairing: "other", summary: nil, questions: [row(4)], settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 2)
        other.refresh(pairing: "other", summary: nil, questions: [row(4), row(5)], settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 3)
    }

    func testNoRecoveryIsAnnouncedWhileATaskIsStillHeld() {
        let center = CenterSpy()
        let notifier = Notifier(defaults: isolatedDefaults(), center: center)
        func read(_ free: Double, held: Int) {
            var summary = Summary(free: free, thresholds: ["low": 12, "normal": 8, "high": 2])
            summary.held = held
            notifier.refresh(pairing: "agent", summary: summary, questions: nil, settings: NoticeSettings())
        }
        read(9, held: 1)
        read(20, held: 1)
        XCTAssertTrue(center.notices.isEmpty)
        read(20, held: 0)
        XCTAssertEqual(center.notices.map(\.title), ["Every urgency runs again"])
    }

    func testSettingsPersistAndSwitchedOffEventsAreConsumed() async {
        let defaults = isolatedDefaults()
        let center = CenterSpy()
        let store = MenuBarStore(defaults: defaults, client: NoticeFeed(), locate: { true }, center: center)
        defer { store.stop() }
        await store.refreshAll()
        store.setNotices(NoticeSettings(questions: false, paused: false, resumed: false))
        store.setPollingMinutes(30)
        await store.refreshAll()
        XCTAssertTrue(center.notices.isEmpty)
        let restored = MenuBarStore(defaults: defaults, locate: { true })
        XCTAssertEqual(restored.notices, NoticeSettings(questions: false, paused: false, resumed: false))
        XCTAssertEqual(restored.pollingMinutes, 30)
        Notifier(defaults: defaults, center: center)
            .refresh(pairing: "agent", summary: store.summary.value, questions: store.lists[.questions]?.rows,
                     settings: NoticeSettings())
        XCTAssertTrue(center.notices.isEmpty)
    }
}
