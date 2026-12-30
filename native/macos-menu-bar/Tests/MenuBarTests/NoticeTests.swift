import XCTest
@testable import MenuBar

final class NoticeTests: XCTestCase {
    private let first = TaskRow(taskId: "a", orgId: "org", title: "First [text](x)")
    private let second = TaskRow(taskId: "b", orgId: nil, title: "Second")
    private let third = TaskRow(taskId: "c", orgId: "org", title: "Third")

    override func setUp() { read(as: .en) }

    private func read(_ known: NoticeState?, _ questions: [TaskRow]?, _ paused: [String]?, lowest: Double? = nil,
                      settings: NoticeSettings = NoticeSettings()) -> (NoticeState, Notice?) {
        Notice.decide(known: known, questions: questions, urgency: paused.map { .init(paused: $0, lowest: lowest) },
                      settings: settings)
    }

    func testFirstSuccessfulReadOfEachPartIsSilent() {
        let (empty, firstFailure) = read(nil, nil, nil)
        XCTAssertNil(firstFailure)
        let (questions, baseline) = read(empty, [first], nil)
        XCTAssertNil(baseline)
        XCTAssertEqual(questions.questionIDs, ["a"])
        XCTAssertNil(questions.paused)
        let (known, initial) = read(questions, nil, ["low", "normal"])
        XCTAssertNil(initial)
        XCTAssertEqual(known.questionIDs, questions.questionIDs)
        XCTAssertEqual(known.paused, ["low", "normal"])
        XCTAssertNil(read(known, [first], ["low", "normal"]).1)
    }

    func testOneQuestionOpensItsTaskAndMayReturnAfterDisappearing() {
        let (known, _) = read(nil, [], [])
        let (asked, notice) = read(known, [first, first], nil)
        XCTAssertEqual(notice, Notice(title: "Question for you", body: "A task waits for your answer.",
                                      target: .task(id: "a", organization: "org")))
        let (failed, again) = read(asked, nil, nil)
        XCTAssertEqual(failed, asked)
        XCTAssertNil(again)
        XCTAssertNil(read(failed, [first], []).1)
        let (gone, removal) = read(asked, [], [])
        XCTAssertNil(removal)
        XCTAssertEqual(read(gone, [first], []).1, notice)
        XCTAssertEqual(read(gone, [second], []).1?.target, .page(.tasks))
    }

    func testQuestionsLeadOneNoticeAndEveryPauseIsRemembered() throws {
        let (known, _) = read(nil, [], [])
        let (paused, message) = read(known, [first, second, third], ["low", "normal"], lowest: 2)
        XCTAssertEqual(message, Notice(title: "New questions for you", body: """
            Urgency Low is paused. 2% is free.
            Urgency Normal is paused. 2% is free.
            """, target: .page(.tasks)))
        let restored = try JSONDecoder().decode(NoticeState.self, from: JSONEncoder().encode(paused))
        XCTAssertEqual(restored, paused)
        XCTAssertNil(read(restored, [third, first, second], ["low", "normal"], lowest: 1).1)
        let (clear, recovery) = read(restored, [], [], lowest: 12)
        XCTAssertEqual(recovery, Notice(title: "Every urgency runs again", body: "12% is free again.",
                                        target: .page(.subscriptions)))
        XCTAssertEqual(clear.paused, [])
        XCTAssertNil(read(clear, [], [], lowest: 13).1)
        XCTAssertEqual(read(restored, [first], []).1?.body, "", "without a figure of the hub none is named")
        XCTAssertEqual(read(NoticeState(questionIDs: [], paused: ["low"]), [first], []).1?.body,
                       "A task waits for your answer.\nEvery urgency runs again.")
    }

    func testPartialRecoveryRearmsOnlyTheRecoveredUrgency() {
        let (known, _) = read(nil, [], [])
        let (low, warning) = read(known, nil, ["low"])
        XCTAssertEqual(warning?.title, "Urgency Low is paused")
        XCTAssertEqual(warning?.target, .page(.subscriptions))
        let (all, next) = read(low, nil, ["low", "normal", "high"])
        XCTAssertEqual(next?.title, "Urgency Normal is paused")
        XCTAssertEqual(next?.body, "Urgency High is paused.")
        let (partial, silent) = read(all, nil, ["low", "normal"])
        XCTAssertNil(silent)
        XCTAssertEqual(read(partial, nil, ["low", "normal", "high"]).1?.title, "Urgency High is paused")
        XCTAssertEqual(read(all, nil, []).1?.title, "Every urgency runs again")
    }

    func testFailurePreservesEachPartWhileTheOtherPartCanNotify() {
        let (known, _) = read(nil, [], [])
        let (paused, warning) = read(known, nil, ["low"])
        XCTAssertNotNil(warning)
        XCTAssertEqual(paused.questionIDs, known.questionIDs)
        let (asked, question) = read(paused, [first], nil)
        XCTAssertEqual(question?.body, "A task waits for your answer.")
        XCTAssertEqual(asked.paused, paused.paused)
        let (_, combined) = read(asked, [first, third], [], lowest: 16)
        XCTAssertEqual(combined?.target, .task(id: "c", organization: "org"))
        XCTAssertEqual(combined?.body, "A task waits for your answer.\nEvery urgency runs again. 16% is free again.")
    }

    func testSwitchedOffNoticesStillAdvanceTheBaseline() {
        let off = NoticeSettings(questions: false, paused: false, resumed: false)
        let (known, _) = read(nil, [], [])
        let (paused, muted) = read(known, [first], ["low"], settings: off)
        XCTAssertNil(muted)
        XCTAssertNil(read(paused, [first], ["low"]).1)
        let (running, quiet) = read(paused, [], [], settings: off)
        XCTAssertNil(quiet)
        XCTAssertNil(read(running, [], []).1)
        XCTAssertEqual(read(running, [first], ["low"], settings: NoticeSettings(questions: false)).1?.target,
                       .page(.subscriptions))
        XCTAssertEqual(read(running, [first], ["low"], settings: NoticeSettings(paused: false, resumed: false)).1?.body,
                       "A task waits for your answer.")
        XCTAssertEqual(read(paused, [first], [], settings: NoticeSettings(paused: false)).1?.title,
                       "Every urgency runs again")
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

/// Every read brings one more question, and the second one a pause.
private actor NoticeFeed: AgentReading {
    private var reading = 0
    private var count = 0

    func fetchSummary() -> Summary {
        reading += 1
        let urgency = reading == 1 ? Overview.Urgency() : .init(paused: ["low", "normal"], lowest: 4)
        return Summary(free: 50, overview: .sample(urgency: urgency))
    }

    func fetchCounts() -> TaskCounts { TaskCounts(mine: ["answer": 1], all: [:]) }

    func fetchQuestions() -> Questions {
        count += 1
        return Questions(rows: (1...count).map(row))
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
            Urgency Low is paused. 4% is free.
            Urgency Normal is paused. 4% is free.
            """)
        XCTAssertEqual(center.notices.first?.target,
                       .task(id: TaskFixture.taskID(2), organization: TaskFixture.groupID(1)))
        let urgency = store.summary.value?.overview?.urgency
        store.stop()
        let saved = try XCTUnwrap(defaults.data(forKey: Notifier.stateKey))
        XCTAssertFalse(String(decoding: saved, as: UTF8.self).contains("Question"))

        let restarted = Notifier(defaults: defaults, center: center)
        restarted.refresh(pairing: "agent", urgency: urgency, questions: [row(1), row(2)], settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 1)
        restarted.refresh(pairing: "agent", urgency: nil, questions: [row(1), row(2), row(3)],
                          settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 2)
        XCTAssertEqual(center.notices.last?.target,
                       .task(id: TaskFixture.taskID(3), organization: TaskFixture.groupID(1)))

        // Paired anew while the app did not run: the questions of the other person are no news.
        let other = Notifier(defaults: defaults, center: center)
        other.refresh(pairing: "other", urgency: nil, questions: [row(4)], settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 2)
        other.refresh(pairing: "other", urgency: nil, questions: [row(4), row(5)], settings: NoticeSettings())
        XCTAssertEqual(center.notices.count, 3)
    }

    /// The version before kept a threshold per paused urgency.
    func testAStateOfAnEarlierVersionIsForgotten() {
        let defaults = isolatedDefaults()
        let center = CenterSpy()
        defaults.set(Data(#"{"pairing":"agent","questionIDs":[],"paused":{"low":12}}"#.utf8), forKey: Notifier.stateKey)
        Notifier(defaults: defaults, center: center)
            .refresh(pairing: "agent", urgency: .init(), questions: [row(1)], settings: NoticeSettings())
        XCTAssertTrue(center.notices.isEmpty)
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
            .refresh(pairing: "agent", urgency: store.summary.value?.overview?.urgency,
                     questions: store.questions.value?.rows, settings: NoticeSettings())
        XCTAssertTrue(center.notices.isEmpty)
    }
}
