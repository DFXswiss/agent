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
    /// The provider of the card of the tokens, nothing for all of them.
    @Published var provider: String?
    /// The period of the card "Who used how much".
    @Published var usagePeriod = UsagePeriod.fiveHour {
        didSet { if usagePeriod != oldValue { showPeople() } }
    }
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
        if target != .subscriptions { store.hidePeople() }
        load()
    }

    func showPeople(force: Bool = false) {
        guard page == .subscriptions, !store.unpaired else { return }
        store.showPeople(usagePeriod, force: force)
    }

    func load(force: Bool = false) {
        guard !store.unpaired else { return }
        showPeople()
        if page == .subscriptions { store.requestTokenUse() }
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

    var readAt: String {
        store.unpaired ? t(.unpaired) : Format.asOf(store.readAt, offline: store.offline, now: Date())
    }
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

/// What the page of the subscriptions shows. The provider switch belongs to the card of the tokens alone.
struct SubscriptionsModel {
    let tokens: TokenModel
    /// The subscriptions of every provider.
    let histogram: Histogram
    let people: PeopleModel

    @MainActor init(_ state: WindowState) {
        let store = state.store
        let summary = store.summary.value
        tokens = TokenModel(store.tokenUse, provider: state.provider, providers: summary?.groups.map(\.provider) ?? [])
        histogram = Histogram(summary?.subscriptions ?? [])
        people = PeopleModel(store.people[state.usagePeriod], period: state.usagePeriod)
    }
}
