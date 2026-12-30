import Foundation

struct TaskFilters: Equatable {
    var scope: TaskScope = .mine
    var situation: TaskSituation = .answer
    var text = ""
    var urgency = ""
    var order: TaskOrder = .urgency

    var key: TaskListKey { TaskListKey(scope: scope, situation: situation) }
    var query: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// What the window shows: its page and the choices on it.
@MainActor
final class WindowState: ObservableObject {
    let store: MenuBarStore
    @Published var page: WindowPage
    /// The provider of the figures, nothing for all of them.
    @Published var provider: String?
    @Published var expanded = false
    @Published var filters: TaskFilters {
        didSet {
            guard filters != oldValue else { return }
            taskPage.reset()
            if filters.key != oldValue.key { load() } else if filters.text != oldValue.text { search() }
        }
    }
    @Published var taskPage = TaskPage()

    init(store: MenuBarStore, page: WindowPage = .subscriptions, scope: TaskScope = .mine,
         situation: TaskSituation = .answer) {
        self.store = store
        self.page = page
        provider = nil
        filters = TaskFilters(scope: scope, situation: situation)
    }

    func navigate(_ target: WindowPage) {
        page = target
        if target != .tasks { store.hideList() }
        load()
    }

    func load(force: Bool = false) {
        guard !store.unpaired else { return }
        if page == .subscriptions, store.course.value == nil || store.course.failed { store.requestCourse() }
        guard page == .tasks else { return }
        store.load(filters.key, force: force)
        search()
    }

    func search() {
        guard page == .tasks, !store.unpaired else { return }
        store.search(filters.key, text: filters.text)
    }

    var tasks: TasksModel {
        TasksModel(filters: filters, page: taskPage, base: store.lists[filters.key] ?? TaskList(),
                   result: store.searches[filters.key], counts: store.counts.value)
    }

    var readAt: String { store.unpaired ? t(.unpaired) : Format.asOf(store.readAt, offline: store.offline) }
    var connection: String { store.unpaired || store.offline || store.readAt == nil ? readAt : t(.connected) }
}

/// The page of the tasks: the loaded rows after the filters.
struct TasksModel {
    struct Row {
        let id: String?
        let title, age, details: String
        let url: URL?

        init(_ task: TaskRow, now: Date) {
            id = task.taskId
            title = task.displayTitle
            age = Format.age(task.activity, now: now)
            url = task.url
            let urgency = task.urgency.flatMap { $0 == "normal" ? nil : urgencyName($0) }
            details = [urgency, task.state == "failed" ? t(.failed) : nil].compactMap { $0 }.joined(separator: ", ")
        }
    }

    let segments: [String]
    let rows: [Row]
    let shown: String?
    let loaded: String?
    let listURL: URL?
    let message: String?
    let retry: Bool
    let more: Bool
    /// The hub searches, because not every task is loaded.
    let remote: Bool

    init(filters: TaskFilters, page: TaskPage, base: TaskList, result: TaskList?, counts: TaskCounts?,
         now: Date = Date()) {
        segments = TaskSituation.allCases.map { "\($0.label) \(Format.count(counts?.count(filters.scope, $0)))" }
        let query = filters.query
        remote = base.needsSearch(query)
        let source = remote ? (result?.query == query ? result : nil) ?? TaskList(loading: true) : base
        let local = remote ? "" : query
        let selected = source.rows.filter { row in
            (filters.urgency.isEmpty || (row.urgency ?? "normal") == filters.urgency)
                && (local.isEmpty || row.displayTitle.localizedCaseInsensitiveContains(local))
        }
        let visible = page.shown(filters.order.sorted(selected))
        rows = visible.map { Row($0, now: now) }
        more = visible.count < selected.count
        func of(_ key: TextKey, _ n: Int, _ total: Int) -> String {
            t(key, ["n": Format.count(n), "total": Format.count(total)])
        }
        shown = visible.isEmpty ? nil : of(.shown, visible.count, selected.count)
        if let total = source.total, total > source.rows.count {
            loaded = of(.loaded, source.rows.count, total)
            listURL = Platform.list(filters.situation, organization: (source.rows.first ?? base.rows.first)?.orgId)
        } else {
            loaded = nil
            listURL = nil
        }
        retry = source.failed
        if source.failed {
            message = t(.tasksFailed)
        } else if source.loading || source.fetchedAt == nil && source.total == nil {
            message = t(.loading)
        } else if selected.isEmpty {
            message = query.isEmpty && filters.urgency.isEmpty ? filters.situation.empty : t(.noMatch)
        } else {
            message = nil
        }
    }
}

/// The page of the subscriptions, for one provider or all of them.
struct SubscriptionsModel {
    enum Status { case running, paused, unknown }

    struct Urgency {
        let id: String
        let threshold: String
        let status: Status
    }

    let outlook: Outlook
    let historyPrepared: Bool
    let tokensPerDay: [Course.Day]?
    let usagePrepared: Bool
    let histogram: Histogram
    let usable: String?
    let urgencies: [Urgency]
    let urgencyAbout: String?
    let runsAgain: String?

    @MainActor init(store: MenuBarStore, provider: String?) {
        let summary = store.summary.value
        let course = store.course.value
        let date = store.summary.fetchedAt ?? store.course.fetchedAt ?? Date()
        outlook = Outlook(course: course, provider: provider, summary: summary, now: date,
                          offline: store.summary.failed, failed: store.course.failed)
        historyPrepared = course?.prepared ?? true
        tokensPerDay = course?.tokensPerDay(provider: provider, now: max(date, store.course.fetchedAt ?? date))
        usagePrepared = course?.usage?.prepared ?? true
        let group = summary?.group(provider)
        histogram = Histogram((provider == nil ? summary?.subscriptions : group?.subscriptions) ?? [])
        let figures = provider == nil ? summary.map { ($0.usable, $0.total) } : group.map { ($0.usable, $0.total) }
        usable = figures.map { t(.usable, ["n": Format.count($0.0), "total": Format.count($0.1)]) }

        let known = !store.summary.failed
        let marks = summary?.thresholds ?? [:]
        runsAgain = known ? summary?.runsAgain(now: date) : nil
        urgencies = Summary.pausable.map { id in
            guard let mark = marks[id].asPercent else {
                return Urgency(id: id, threshold: t(.urgencyNoValue), status: .unknown)
            }
            let status = known ? summary?.compared.map { $0 < mark ? Status.paused : .running } : nil
            return Urgency(id: id, threshold: mark == 0 ? t(.urgencyNever) : t(.urgencyBelow, ["p": Format.percent(mark)]),
                           status: status ?? .unknown)
        } + [Urgency(id: "urgent", threshold: t(.urgencyNever), status: known && !marks.isEmpty ? .running : .unknown)]
        let values = marks.filter { Summary.pausable.contains($0.key) }.mapValues { Format.percent($0) }
        urgencyAbout = values.count == Summary.pausable.count ? t(.urgencyAbout, values) : nil
    }

    var average: String? {
        tokensPerDay.map { t(.usageAverage, ["n": Format.compact(Course.average($0))]) }
    }

    var usageText: String {
        guard let today = tokensPerDay?.last else { return t(outlook.missing == nil ? .usageMissing : .loading) }
        let text = t(.usageToday, ["n": Format.compact(Double(today.tokens))])
        return usagePrepared ? text : "\(text) \(t(.usageUnprepared))"
    }
}
