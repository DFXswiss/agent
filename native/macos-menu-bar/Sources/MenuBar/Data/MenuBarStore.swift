import Foundation

/// The environment variables of the demo mode, for pictures and tests without a hub.
enum AppEnvironment {
    static func value(_ key: String) -> String? { ProcessInfo.processInfo.environment["DFX_AGENT_MENU_" + key] }
    static var demo: Bool { value("DEMO") == "1" }
}

/// The last answer of one read and whether the newest attempt failed.
struct Reading<Value> {
    var value: Value?
    var fetchedAt: Date?
    var failed = false

    mutating func update(_ result: Result<Value, Error>, now: Date) {
        switch result {
        case .success(let value):
            self.value = value
            fetchedAt = now
            failed = false
        case .failure:
            failed = true
        }
    }
}

/// The state of the app: what the hub answered to the last read, in memory only, and when it is read again.
///
/// No read is answered from an earlier one. After a failed read the last values stay, marked as such, as in the web
/// client; what a page showed goes with the page.
@MainActor
final class MenuBarStore: ObservableObject {
    static let pollingKey = "pollingMinutes"
    static let noticeKey = "notices"
    static let pollingChoices = [5, 10, 30]

    @Published private(set) var summary = Reading<Summary>()
    @Published private(set) var counts = Reading<TaskCounts>()
    @Published private(set) var questions = Reading<Questions>()
    /// The tokens per hour, read only while their page is shown.
    @Published private(set) var tokenUse = Reading<TokenUse>()
    /// Who used how much in the period on the screen, read only while its page is shown.
    @Published private(set) var people = PeopleReading()
    /// The tasks on the screen, read only while their page is shown.
    @Published private(set) var tasks = Reading<[TaskSection]>()
    @Published private(set) var notices: NoticeSettings
    @Published private(set) var pollingMinutes: Int
    @Published private(set) var unpaired: Bool
    /// `agent-platform` is installed.
    @Published private(set) var available: Bool

    var offline: Bool { summary.failed || counts.failed }
    var readAt: Date? { [summary.fetchedAt, counts.fetchedAt].compactMap { $0 }.min() }
    private(set) var tokenJob: Task<Void, Never>?
    private(set) var peopleJob: Task<Void, Never>?
    private(set) var tasksJob: Task<Void, Never>?
    private(set) var failures = 0

    private let defaults: UserDefaults
    private let client: any AgentReading
    private let locate: () -> Bool
    private let demo: DemoData?
    private let now: () -> Date
    private var notifier: Notifier?
    private var running = false
    private var refresh: Task<Void, Never>?
    /// The check of that refresh failed, so it only ends its reads.
    private var ending = false
    /// Counts the refreshes, so one that ends late leaves the next one alone.
    private var begun = 0
    /// The question for the pairing, while it is on its way.
    private var check: Check?
    private var timer: Timer?
    private var visiblePeople: UsagePeriod?
    private var visibleTasks: TaskQuery?
    /// Counts how often everything read was dropped, so an answer to a read from before is known as such.
    private var pairing = 0
    /// The agent everything here was read with.
    private var agent: String?

    init(defaults: UserDefaults = .standard, client: any AgentReading = AgentClient(),
         locate: @escaping () -> Bool = { AgentClient.locate() != nil }, demo: DemoState? = nil,
         now: @escaping () -> Date = Date.init, center: (any NoticeCenter)? = nil) {
        self.defaults = defaults
        self.client = client
        self.locate = locate
        self.now = now
        let data = demo.map { DemoData($0, now: now()) }
        self.demo = data
        let switches = defaults.dictionary(forKey: Self.noticeKey) as? [String: Bool] ?? [:]
        notices = NoticeSettings(questions: switches["questions"] ?? true, paused: switches["paused"] ?? true,
                                 resumed: switches["resumed"] ?? true)
        let minutes = defaults.integer(forKey: Self.pollingKey)
        pollingMinutes = Self.pollingChoices.contains(minutes) ? minutes : 10
        let available = demo != nil || locate()
        self.available = available
        unpaired = !available || demo == .unpaired
        if let data, demo != .unpaired {
            summary = Reading(value: data.summary, fetchedAt: data.date, failed: data.offline)
            counts = Reading(value: data.counts, fetchedAt: data.date, failed: data.offline)
            questions = Reading(value: data.questions, fetchedAt: data.date)
            tokenUse = Reading(value: data.tokenUse, fetchedAt: data.date)
            people = data.people(.fiveHour)
        }
        if let center { connectNotifications(center) }
    }

    func connectNotifications(_ center: any NoticeCenter) {
        guard demo == nil, notifier == nil else { return }
        notifier = Notifier(defaults: defaults, center: center)
        if unpaired { notifier?.forget() }
        center.requestPermission()
    }

    // MARK: Settings

    func setNotices(_ settings: NoticeSettings) {
        notices = settings
        defaults.set(["questions": settings.questions, "paused": settings.paused, "resumed": settings.resumed],
                     forKey: Self.noticeKey)
    }

    func setPollingMinutes(_ minutes: Int) {
        guard Self.pollingChoices.contains(minutes), minutes != pollingMinutes else { return }
        pollingMinutes = minutes
        defaults.set(minutes, forKey: Self.pollingKey)
        if running && refresh == nil { schedule() }
    }

    // MARK: Reading

    private func checkAvailability() {
        guard demo == nil, locate() != available else { return }
        available.toggle()
        if available {
            start()
        } else {
            endPairing()
            stop()
        }
    }

    func start() {
        guard available, demo == nil, !running else { return }
        running = true
        Task { if running { await refreshAll() } }
    }

    func stop() {
        running = false
        dropPages()
        timer?.invalidate()
        timer = nil
        check?.cancel()
        refresh?.cancel()
    }

    /// Drops what only an open page shows, with its reads.
    private func dropPages() {
        cancel(&tokenJob)
        cancel(&peopleJob)
        cancel(&tasksJob)
        tokenUse = Reading()
        people = PeopleReading()
        tasks = Reading()
    }

    private func cancel(_ job: inout Task<Void, Never>?) {
        job?.cancel()
        job = nil
    }

    private func endPairing() {
        unpaired = true
        forgetPairing()
    }

    /// Drops everything read with the pairing before: the next one may belong to another person.
    private func forgetPairing() {
        pairing += 1
        agent = nil
        dropPages()
        summary = Reading()
        counts = Reading()
        questions = Reading()
        notifier?.forget()
    }

    /// The overview or the window opened. The check of the pairing is under way when this returns, so the page that
    /// opens now waits for it.
    func opened() {
        guard let job = beginRefresh() else { return }
        Task { await finish(job) }
    }

    /// The Mac woke up. As in `opened` the refresh is under way when this returns, so a stop right after it ends it.
    func woke() {
        guard running, needsRefresh(at: now()) else { return }
        opened()
    }

    func needsRefresh(at now: Date) -> Bool {
        guard let lastSummary = summary.fetchedAt, let lastCounts = counts.fetchedAt else { return true }
        return now.timeIntervalSince(min(lastSummary, lastCounts)) > Double(pollingMinutes * 60)
    }

    /// How long to wait after failures: one minute, doubled each time, at most ten.
    static func delay(failures: Int) -> TimeInterval {
        guard failures > 0 else { return 600 }
        return min(600, 60 * pow(2, Double(min(4, failures - 1))))
    }

    func refreshAll() async {
        guard let job = beginRefresh() else { return }
        await finish(job)
    }

    /// Starts a refresh, unless one runs. `stop` ends it with its check, also before either of them began.
    ///
    /// One that failed or was stopped only ends its reads and shows nothing more. The next one begins all the same, so
    /// a page that opens now waits for its check, but it asks only after the last of these reads ended.
    private func beginRefresh() -> Task<Void, Never>? {
        checkAvailability()
        let previous = refresh
        guard available, demo == nil, previous == nil || ending || previous?.isCancelled == true else { return nil }
        ending = false
        begun += 1
        timer?.invalidate()
        let number = begun
        let check = Task {
            await previous?.value
            return await checkPairing(of: number)
        }
        let job = Task {
            defer { if number == begun { refresh = nil } }
            await previous?.value
            await read(beside: check, of: known)
        }
        self.check = check
        refresh = job
        return job
    }

    /// Counts a refresh that was not stopped, also when the next one began already; that one then sets the timer.
    private func finish(_ job: Task<Void, Never>) async {
        await job.value
        guard running, !job.isCancelled else { return }
        failures = offline ? failures + 1 : 0
        if refresh == nil { schedule() }
    }

    /// Reads the summary and the counts beside the check of the pairing (`answer`), and the open pages after it.
    private func read(beside check: Check, of known: String?) async {
        async let summary: Void = updateSummary(beside: check, of: known)
        async let counts: Void = updateCounts(beside: check, of: known)
        let checked = (try? await check.value.get()) != nil
        if checked, !Task.isCancelled, !unpaired {
            if visiblePeople != nil, peopleJob == nil { requestPeople() }
            if visibleTasks != nil, tasksJob == nil { requestTasks() }
        }
        // Also after a failed check: one of the two may already have said that the pairing ended.
        _ = await (summary, counts)
        guard checked, !Task.isCancelled else { return }
        if !offline, readAt != nil, unpaired { unpaired = false }
        notify()
    }

    /// The agent a check of the pairing named, and which of the pairings counted here it is.
    private struct Checked {
        let agent: String
        let pairing: Int
    }
    private typealias Check = Task<Result<Checked, Error>, Never>

    /// The agent of the last read, also of the one before a restart, which only the notifier remembers.
    private var known: String? { agent ?? notifier?.pairing }

    /// Every refresh asks whose pairing it reads with: the tool can have been paired anew since the last read, without
    /// any error. Without that answer nothing is shown. That the pairing ended or is another one counts also after a
    /// stop, so nothing of the former one stays.
    private func checkPairing(of number: Int) async -> Result<Checked, Error> {
        defer { if number == begun { check = nil } }
        switch await result(client.fetchPairing) {
        case .success(let agent):
            // Also when none was known: what was read until now may belong to another one.
            if known != agent { forgetPairing() }
            self.agent = agent
            return .success(Checked(agent: agent, pairing: pairing))
        case .failure(let error):
            if number == begun { ending = true }
            note(error)
            if !Task.isCancelled {
                summary.update(.failure(error), now: now())
                counts.update(.failure(error), now: now())
                // A chart that opened during the check waited for the summary, which is not read now.
                if visiblePeople != nil, tokenUse.value == nil { tokenUse.update(.failure(error), now: now()) }
            }
            return .failure(error)
        }
    }

    /// Waits for a check that was on its way when a page asked. Without its answer the page is not read: nobody knows
    /// whose it would be.
    private static func wait(for check: Check?) async throws {
        _ = try await check?.value.get()
        try Task.checkCancellation()
    }

    private func notify() {
        guard let notifier, !Task.isCancelled, !unpaired else { return }
        notifier.refresh(pairing: agent, urgency: summary.failed ? nil : summary.value?.overview?.urgency,
                         questions: counts.failed || questions.failed ? nil : questions.value?.rows, settings: notices)
    }

    private func schedule() {
        timer?.invalidate()
        let normal = Double(pollingMinutes * 60)
        let delay = failures == 0 ? normal : min(normal, Self.delay(failures: failures))
        timer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.running else { return }
                await self.refreshAll()
            }
        }
    }

    /// Reads, unless the refresh was stopped before.
    private func result<Value>(_ read: () async throws -> Value) async -> Result<Value, Error> {
        guard !Task.isCancelled else { return .failure(CancellationError()) }
        let asked = pairing
        do {
            let value = try await read()
            return asked == pairing ? .success(value) : .failure(ReadError.unpaired)
        } catch {
            return .failure(error)
        }
    }

    /// What counts of a read beside the check of the pairing, decided here alone; none leaves the last answer as it is.
    ///
    /// | The check | The early answer |
    /// | --- | --- |
    /// | names another agent | is one to the former pairing: ended, and read again at once |
    /// | names the known agent | counts |
    /// | fails | does not count: ended, so the next refresh can start |
    /// | ends with a stopped refresh | does not count, and nothing is read again |
    ///
    /// That the pairing the check named, or without one the known pairing, ended counts always, whoever found it, also
    /// after a stop.
    private func answer<Value: Sendable>(_ read: @escaping @Sendable () async throws -> Value, beside check: Check,
                                         of known: String?) async -> Result<Value, Error>? {
        var asked = pairing
        // Without a known pairing there is nothing to compare the check with, so nothing is read before it.
        let early = known == nil ? nil : Task { await result(read) }
        return await withTaskCancellationHandler {
            let checked = try? await check.value.get()
            // Its answer cannot count any more, so nothing waits for it; what it already said is still heard.
            if checked == nil || checked?.agent != known { early?.cancel() }
            let last: Result<Value, Error>?
            if let checked, checked.agent != known {
                asked = checked.pairing
                last = await result(read)
            } else {
                last = await early?.value
            }
            if asked != pairing { return .failure(ReadError.unpaired) }
            if case .failure(let error)? = last, case ReadError.unpaired = error { return last }
            return checked == nil || Task.isCancelled ? nil : last
        } onCancel: {
            early?.cancel()
        }
    }

    private func note(_ error: Error) {
        if case ReadError.unpaired = error { endPairing() }
    }

    /// Hears from the read of a page that the pairing it asked with ended, also when the read was stopped since. Returns
    /// whether its answer still counts.
    private func hear<Value>(_ result: Result<Value, Error>, of asked: Int) -> Bool {
        let counts = !Task.isCancelled
        if case .failure(let error) = result, asked == pairing { note(error) }
        return counts
    }

    private func updateSummary(beside check: Check, of known: String?) async {
        let read = { @Sendable [client] in try await client.fetchSummary() }
        guard let result = await answer(read, beside: check, of: known) else { return }
        if case .failure(let error) = result { note(error) }
        summary.update(result, now: now())
        // The hub names the days of the chart in this answer.
        if visiblePeople != nil, !unpaired { requestTokenUse() }
    }

    private func updateCounts(beside check: Check, of known: String?) async {
        let read = { @Sendable [client] in try await client.fetchCounts() }
        guard let result = await answer(read, beside: check, of: known) else { return }
        if case .failure(let error) = result { note(error) }
        counts.update(result, now: now())
        guard !counts.failed else { return }
        let questions = await self.result(client.fetchQuestions)
        if case .failure(let error) = questions { note(error) }
        guard !Task.isCancelled else { return }
        self.questions.update(questions, now: now())
    }

    // MARK: The page of the subscriptions

    /// Their page is shown: reads who used how much in this period, and the tokens per hour.
    func showPeople(_ period: UsagePeriod) {
        if let demo {
            people = demo.people(period)
            return
        }
        // The use of another period is no answer to this one.
        if period != visiblePeople { people = PeopleReading() }
        visiblePeople = period
        requestPeople()
    }

    /// Their page is gone: nothing reads them or the tokens until it is shown again.
    func hidePeople() {
        visiblePeople = nil
        guard demo == nil else { return }
        cancel(&peopleJob)
        cancel(&tokenJob)
        people = PeopleReading()
        tokenUse = Reading()
    }

    /// Reads the tokens per hour, unless a read is on its way or the hub named no days. During the check of the pairing
    /// nothing starts: the summary read beside it asks for them again.
    func requestTokenUse() {
        guard available, demo == nil, check == nil, tokenJob == nil,
              let days = summary.value?.overview?.tokens else { return }
        tokenJob = Task { [weak self, client, pairing] in
            let result: Result<TokenUse, Error>
            do {
                try Task.checkCancellation()
                result = .success(try await client.fetchTokenUse(days))
            } catch { result = .failure(error) }
            guard let self, self.hear(result, of: pairing) else { return }
            self.tokenJob = nil
            self.tokenUse.update(result, now: self.now())
        }
    }

    private func requestPeople() {
        guard available, let period = visiblePeople else { return }
        cancel(&peopleJob)
        people.error = nil
        peopleJob = Task { [weak self, client, check, pairing] in
            let result: Result<People, Error>
            do {
                try await Self.wait(for: check)
                result = .success(try await client.fetchPeople(period))
            } catch { result = .failure(error) }
            guard let self, self.hear(result, of: pairing) else { return }
            self.peopleJob = nil
            switch result {
            case .success(let value):
                self.people = PeopleReading(value: value, fetchedAt: self.now())
            case .failure(let error):
                // The rest of the page has its own reads and stays as it is.
                self.people.error = error as? ReadError ?? .processFailed
            }
        }
    }

    // MARK: The page of the tasks

    /// Their page is shown: reads the first page of each organization. `delay` waits until the person typed on.
    func showTasks(_ query: TaskQuery, delay: Bool = false) {
        if let demo {
            visibleTasks = query
            tasks = Reading(value: demo.tasks(query, limit: TaskQuery.page), fetchedAt: demo.date)
            return
        }
        if query != visibleTasks { tasks = Reading() }
        visibleTasks = query
        requestTasks(delay: delay)
    }

    func hideTasks() {
        visibleTasks = nil
        cancel(&tasksJob)
        tasks = Reading()
    }

    /// Reads the list again, as far as it is shown now.
    private func requestTasks(delay: Bool = false) {
        guard available, let query = visibleTasks else { return }
        let shown = tasks.value?.map(\.rows.count).max() ?? 0
        let limit = min(TaskQuery.largest, max(TaskQuery.page, shown))
        readTasks { client in
            if delay { try await Task.sleep(for: .milliseconds(600)) }
            return try await client.fetchTasks(query, limit: limit)
        }
    }

    /// The next page of one organization.
    func moreTasks(_ organization: String) {
        guard let query = visibleTasks, let sections = tasks.value, tasksJob == nil,
              let place = sections.firstIndex(where: { $0.organization == organization }),
              sections[place].next != nil else { return }
        if let demo {
            tasks.value = demo.tasks(query, limit: sections[place].rows.count + TaskQuery.page)
            return
        }
        readTasks { client in
            var sections = sections
            sections[place] = try await client.fetchMore(query, of: sections[place])
            return sections
        }
    }

    private func readTasks(_ read: @escaping @Sendable (any AgentReading) async throws -> [TaskSection]) {
        cancel(&tasksJob)
        tasksJob = Task { [weak self, client, check, pairing] in
            let result: Result<[TaskSection], Error>
            do {
                try await Self.wait(for: check)
                result = .success(try await read(client))
            } catch { result = .failure(error) }
            guard let self, self.hear(result, of: pairing) else { return }
            self.tasksJob = nil
            self.tasks.update(result, now: self.now())
        }
    }
}
