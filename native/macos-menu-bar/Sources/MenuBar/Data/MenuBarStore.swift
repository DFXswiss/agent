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

/// The state of the app: what the hub answered last, in memory only, and when it is read again.
@MainActor
final class MenuBarStore: ObservableObject {
    static let pollingKey = "pollingMinutes"
    static let noticeKey = "notices"
    static let pollingChoices = [5, 10, 30]
    private static let noLists = Dictionary(uniqueKeysWithValues: TaskListKey.all.map { ($0, TaskList()) })

    @Published private(set) var summary = Reading<Summary>()
    @Published private(set) var counts = Reading<TaskCounts>()
    /// The tokens per hour, read only while their page is shown.
    @Published private(set) var tokenUse = Reading<TokenUse>()
    /// Who used how much, read only while its page is shown.
    @Published private(set) var people: [UsagePeriod: PeopleReading] = [:]
    @Published private(set) var lists = MenuBarStore.noLists
    @Published private(set) var searches: [TaskListKey: TaskList] = [:]
    @Published private(set) var notices: NoticeSettings
    @Published private(set) var pollingMinutes: Int
    @Published private(set) var unpaired: Bool
    /// `agent-platform` is installed.
    @Published private(set) var available: Bool

    var offline: Bool { summary.failed || counts.failed }
    var readAt: Date? { [summary.fetchedAt, counts.fetchedAt].compactMap { $0 }.min() }
    private(set) var tokenJob: Task<Void, Never>?
    private(set) var peopleJob: Task<Void, Never>?
    private(set) var failures = 0

    private let defaults: UserDefaults
    private let client: any AgentReading
    private let locate: () -> Bool
    private let demo: Bool
    private let now: () -> Date
    private var demoRows: [TaskListKey: [TaskRow]] = [:]
    private var notifier: Notifier?
    private var running = false
    private var refresh: Task<Void, Never>?
    private var timer: Timer?
    private var jobs: [TaskListKey: Task<Void, Never>] = [:]
    private var pending: [TaskListKey: String] = [:]
    private var reloadAfterJob: Set<TaskListKey> = []
    private var requestedCounts: [TaskListKey: Int] = [:]
    private var visibleList: TaskListKey?
    private var visiblePeople: UsagePeriod?
    private var requestedPeople: UsagePeriod?
    private var names: PeopleNames?
    /// Counts the pairings that ended, so an answer to an earlier one is known as such.
    private var pairing = 0
    /// The agent everything here was read with.
    private var agent: String?

    init(defaults: UserDefaults = .standard, client: any AgentReading = AgentClient(),
         locate: @escaping () -> Bool = { AgentClient.locate() != nil }, demo: DemoState? = nil,
         now: @escaping () -> Date = Date.init, center: (any NoticeCenter)? = nil) {
        self.defaults = defaults
        self.client = client
        self.locate = locate
        self.demo = demo != nil
        self.now = now
        let switches = defaults.dictionary(forKey: Self.noticeKey) as? [String: Bool] ?? [:]
        notices = NoticeSettings(questions: switches["questions"] ?? true, paused: switches["paused"] ?? true,
                                 resumed: switches["resumed"] ?? true)
        let minutes = defaults.integer(forKey: Self.pollingKey)
        pollingMinutes = Self.pollingChoices.contains(minutes) ? minutes : 10
        let available = demo != nil || locate()
        self.available = available
        unpaired = !available || demo == .unpaired
        if let demo, demo != .unpaired { show(DemoData(demo, now: now())) }
        if let center { connectNotifications(center) }
    }

    private func show(_ data: DemoData) {
        summary = Reading(value: data.summary, fetchedAt: data.date, failed: data.offline)
        counts = Reading(value: data.counts, fetchedAt: data.date, failed: data.offline)
        tokenUse = Reading(value: data.tokenUse, fetchedAt: data.date)
        people = data.people
        demoRows = data.rows
        for (key, rows) in data.rows {
            lists[key] = TaskList(rows: Array(rows.prefix(200)), total: rows.count, fetchedAt: data.date,
                                  counter: rows.count)
        }
    }

    func connectNotifications(_ center: any NoticeCenter) {
        guard !demo, notifier == nil else { return }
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
        guard !demo, locate() != available else { return }
        available.toggle()
        if available {
            start()
        } else {
            endPairing()
            stop()
        }
    }

    func start() {
        guard available, !demo, !running else { return }
        running = true
        Task {
            if let previous = refresh, previous.isCancelled { await previous.value }
            if running { await refreshAll() }
        }
    }

    func stop() {
        running = false
        cancelReads()
        timer?.invalidate()
        timer = nil
        refresh?.cancel()
    }

    private func cancelReads() {
        cancelTokenUse()
        forgetPeople()
        pending.removeAll()
        reloadAfterJob.removeAll()
        searches.removeAll()
        jobs.values.forEach { $0.cancel() }
    }

    private func endPairing() {
        unpaired = true
        forgetPairing()
    }

    /// Drops everything read with the pairing before: the next one may belong to another person.
    private func forgetPairing() {
        pairing += 1
        agent = nil
        cancelReads()
        lists = Self.noLists
        summary = Reading()
        counts = Reading()
        tokenUse = Reading()
        notifier?.forget()
    }

    /// The overview or the window opened.
    func opened() {
        checkAvailability()
        if counts.value != nil { request(.questions) }
        guard readAt.map({ now().timeIntervalSince($0) > 60 }) ?? true else { return }
        Task { await refreshAll() }
    }

    /// The Mac woke up.
    func woke() {
        guard running, needsRefresh(at: now()) else { return }
        Task { await refreshAll() }
    }

    func retryQuestions() {
        if counts.value == nil { Task { await refreshAll() } } else { request(.questions, force: true) }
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
        checkAvailability()
        guard available, !demo, refresh == nil else { return }
        timer?.invalidate()
        let job = Task {
            defer { refresh = nil }
            guard await checkPairing() else { return }
            if let visiblePeople, !unpaired {
                requestPeople(visiblePeople, force: true)
                requestTokenUse()
            }
            async let summary: Void = updateSummary()
            async let counts: Void = updateCounts()
            _ = await (summary, counts)
            if !Task.isCancelled, !offline, readAt != nil, unpaired { unpaired = false }
            await notify()
        }
        refresh = job
        await job.value
        guard running, !job.isCancelled, refresh == nil else { return }
        failures = offline ? failures + 1 : 0
        schedule()
    }

    /// Every refresh first asks whose pairing it reads with: the tool can have been paired anew since the last read,
    /// without any error. Without that answer nothing else is read.
    private func checkPairing() async -> Bool {
        let result = await result(client.fetchPairing)
        guard !Task.isCancelled else { return false }
        switch result {
        case .success(let agent):
            if let known = self.agent, known != agent { forgetPairing() }
            self.agent = agent
            return true
        case .failure(let error):
            note(error)
            summary.update(.failure(error), now: now())
            counts.update(.failure(error), now: now())
            return false
        }
    }

    private func notify() async {
        guard let notifier else { return }
        // Wait for the list the counter asked for, so one refresh gives one notification.
        while lists[.questions]?.loading == true, let list = jobs[.questions], !Task.isCancelled { await list.value }
        guard !Task.isCancelled, !unpaired else { return }
        let questions = lists[.questions]
        let valid = !counts.failed && questions?.failed == false && questions?.fetchedAt != nil
        notifier.refresh(pairing: agent, summary: summary.failed ? nil : summary.value,
                         questions: valid ? questions?.rows : nil, settings: notices)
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

    private func result<Value>(_ read: () async throws -> Value) async -> Result<Value, Error> {
        let asked = pairing
        do {
            let value = try await read()
            return asked == pairing ? .success(value) : .failure(ReadError.unpaired)
        } catch {
            return .failure(error)
        }
    }

    private func note(_ error: Error) {
        if case ReadError.unpaired = error { endPairing() }
    }

    private func updateSummary() async {
        let result = await result(client.fetchSummary)
        guard !Task.isCancelled else { return }
        if case .failure(let error) = result { note(error) }
        summary.update(result, now: now())
    }

    private func updateCounts() async {
        let result = await result(client.fetchCounts)
        guard !Task.isCancelled else { return }
        if case .failure(let error) = result { note(error) }
        counts.update(result, now: now())
        guard !counts.failed else { return }
        // Another question may have taken the place of an answered one, with the same count.
        request(.questions, force: true)
        if let visibleList, visibleList != .questions { request(visibleList) }
    }

    // MARK: The page of the subscriptions

    private func cancelTokenUse() {
        tokenJob?.cancel()
        tokenJob = nil
    }

    /// Reads the tokens per hour unless their last answer is of today and younger than half an hour.
    func requestTokenUse() {
        guard available, !demo, tokenJob == nil else { return }
        if let fetchedAt = tokenUse.fetchedAt, now().timeIntervalSince(fetchedAt) < 1800,
           Reader.calendar.isDate(fetchedAt, inSameDayAs: now()) { return }
        tokenJob = Task { [weak self, client] in
            let result: Result<TokenUse, Error>
            do { result = .success(try await client.fetchTokenUse()) } catch { result = .failure(error) }
            guard !Task.isCancelled, let self else { return }
            if case .failure(let error) = result { self.note(error) }
            self.tokenUse.update(result, now: self.now())
            self.tokenJob = nil
        }
    }

    /// Their page is shown: reads the period unless its answer is younger than a minute.
    func showPeople(_ period: UsagePeriod, force: Bool = false) {
        visiblePeople = period
        requestPeople(period, force: force)
    }

    /// Their page is gone: nothing reads them or the tokens until it is shown again.
    func hidePeople() {
        visiblePeople = nil
        cancelPeople()
        cancelTokenUse()
    }

    private func cancelPeople() {
        peopleJob?.cancel()
        peopleJob = nil
        requestedPeople = nil
    }

    private func forgetPeople() {
        cancelPeople()
        people = [:]
        names = nil
    }

    private func requestPeople(_ period: UsagePeriod, force: Bool) {
        guard available, !demo, requestedPeople != period else { return }
        cancelPeople()
        let last = people[period] ?? PeopleReading()
        if !force, last.error == nil, let fetchedAt = last.fetchedAt, now().timeIntervalSince(fetchedAt) < 60 { return }
        people[period] = PeopleReading(value: last.value, fetchedAt: last.fetchedAt)
        requestedPeople = period
        peopleJob = Task { [weak self, client, known = force ? nil : names] in
            let result: Result<People, Error>
            do { result = .success(try await client.fetchPeople(period, known: known)) } catch { result = .failure(error) }
            guard !Task.isCancelled, let self else { return }
            switch result {
            case .success(let value):
                self.names = value.names
                self.people[period] = PeopleReading(value: value, fetchedAt: self.now())
            case .failure(let error):
                self.note(error)
                // The rest of the page has its own reads and stays as it is.
                self.people[period]?.error = error as? ReadError ?? .processFailed
            }
            self.peopleJob = nil
            self.requestedPeople = nil
        }
    }

    // MARK: Lists

    func load(_ key: TaskListKey, force: Bool = false) {
        if visibleList != key { hideList() }
        visibleList = key
        request(key, force: force)
    }

    func hideList() {
        if let key = visibleList { search(key, text: "") }
        visibleList = nil
    }

    func search(_ key: TaskListKey, text: String) {
        guard available else { return }
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = lists[key] ?? TaskList()
        guard base.needsSearch(query) else {
            if searches.removeValue(forKey: key) != nil {
                pending.removeValue(forKey: key)
                if !base.loading { jobs[key]?.cancel() }
            }
            return
        }
        guard searches[key]?.query != query || searches[key]?.failed == true else { return }
        searches[key] = TaskList(loading: true, query: query)
        if let job = jobs[key] {
            pending[key] = query
            if !base.loading { job.cancel() }
        } else {
            begin(key, query: query)
        }
    }

    private func request(_ key: TaskListKey, force: Bool = false) {
        guard available, !demo else { return }
        let count = counts.value?.count(key.scope, key.situation)
        if let count, let list = lists[key], list.counter == nil, list.total == count, !list.loading, !list.failed {
            lists[key]?.counter = count
        }
        let part = lists[key] ?? TaskList()
        if jobs[key] != nil {
            if part.loading {
                if requestedCounts[key] != count { reloadAfterJob.insert(key) } else { reloadAfterJob.remove(key) }
            } else if force || part.needsLoad(count: count, at: now()) {
                reloadAfterJob.insert(key)
            }
            return
        }
        guard force || part.needsLoad(count: count, at: now()) else { return }
        begin(key, query: "")
    }

    private func begin(_ key: TaskListKey, query: String) {
        let count = counts.value?.count(key.scope, key.situation)
        if query.isEmpty {
            lists[key]?.loading = true
            lists[key]?.failed = false
            requestedCounts[key] = count
        }
        jobs[key] = Task {
            defer { finished(key) }
            do {
                if !query.isEmpty { try await Task.sleep(for: .milliseconds(600)) }
                var part = try await fetch(key, query: query)
                try Task.checkCancellation()
                part.fetchedAt = now()
                part.counter = count
                part.query = query
                if query.isEmpty {
                    replace(key, with: part)
                } else if searches[key]?.query == query, !reloadAfterJob.contains(key) {
                    searches[key] = part
                }
            } catch {
                if query.isEmpty { lists[key]?.loading = false }
                guard !Task.isCancelled else { return }
                note(error)
                if query.isEmpty {
                    lists[key]?.failed = true
                } else if searches[key]?.query == query {
                    searches[key]?.loading = false
                    searches[key]?.failed = true
                }
            }
        }
    }

    private func fetch(_ key: TaskListKey, query: String) async throws -> TaskList {
        guard demo else {
            return try await client.fetchList(scope: key.scope, situation: key.situation, search: query)
        }
        let rows = demoRows[key, default: []].filter { $0.displayTitle.localizedCaseInsensitiveContains(query) }
        return TaskList(rows: Array(rows.prefix(200)), total: rows.count)
    }

    private func replace(_ key: TaskListKey, with list: TaskList) {
        var part = list
        if part.counter == nil, let current = counts.value?.count(key.scope, key.situation), part.total == current {
            part.counter = current
            reloadAfterJob.remove(key)
        }
        lists[key] = part
        guard let text = searches[key]?.query else { return }
        if part.needsSearch(text) {
            searches[key]?.loading = true
            searches[key]?.failed = false
            pending[key] = text
        } else {
            searches[key] = nil
            pending[key] = nil
        }
    }

    private func finished(_ key: TaskListKey) {
        jobs[key] = nil
        requestedCounts[key] = nil
        if reloadAfterJob.remove(key) != nil, available {
            begin(key, query: "")
        } else if let next = pending.removeValue(forKey: key), available {
            begin(key, query: next)
        }
    }
}
