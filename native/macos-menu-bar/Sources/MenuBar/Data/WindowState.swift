import Foundation

/// The choices on the page of the tasks.
struct TaskFilters: Equatable {
    var scope: TaskScope = .mine
    var situation: TaskSituation = .answer
    var text = ""
    var urgency = ""

    /// What the list is asked for. One letter is no search yet.
    var query: TaskQuery {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return TaskQuery(scope: scope, situation: situation, urgency: urgency, search: text.count < 2 ? "" : text)
    }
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
        didSet { if filters.query != oldValue.query { showTasks(delay: filters.text != oldValue.text) } }
    }

    init(store: MenuBarStore, page: WindowPage = .subscriptions, scope: TaskScope = .mine,
         situation: TaskSituation = .answer) {
        self.store = store
        self.page = page
        provider = nil
        filters = TaskFilters(scope: scope, situation: situation)
    }

    func navigate(_ target: WindowPage) {
        page = target
        if target != .tasks { store.hideTasks() }
        if target != .subscriptions { store.hidePeople() }
        load()
    }

    /// Reads what the page shows, every time it is shown.
    func load() {
        showPeople()
        if page == .subscriptions, !store.unpaired { store.requestTokenUse() }
        showTasks()
    }

    func showPeople() {
        guard page == .subscriptions, !store.unpaired else { return }
        store.showPeople(usagePeriod)
    }

    func showTasks(delay: Bool = false) {
        guard page == .tasks, !store.unpaired else { return }
        store.showTasks(filters.query, delay: delay)
    }

    var tasks: TasksModel { TasksModel(store.tasks, filters: filters, counts: store.counts.value) }

    var readAt: String {
        store.unpaired ? t(.unpaired) : Format.asOf(store.readAt, offline: store.offline, now: Date())
    }
    var connection: String { store.unpaired || store.offline || store.readAt == nil ? readAt : t(.connected) }
}

/// The page of the tasks: a list per organization, each as the hub filtered, ordered and counted it.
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

    struct Section {
        let id: String
        /// The name of the organization, when the person has several.
        let heading: String?
        /// How many tasks the filters leave, as the hub counts them.
        let total: String?
        let url: URL?
        let rows: [Row]
        let more: Bool
    }

    let segments: [String]
    let sections: [Section]
    let message: String?
    let retry: Bool

    init(_ reading: Reading<[TaskSection]>, filters: TaskFilters, counts: TaskCounts?, now: Date = Date()) {
        segments = TaskSituation.allCases.map { "\($0.label) \(Format.count(counts?.count(filters.scope, $0)))" }
        let lists = reading.value ?? []
        sections = lists.filter { !$0.rows.isEmpty }.map { list in
            Section(id: list.organization, heading: lists.count > 1 ? list.name ?? t(.organizationUnknown) : nil,
                    total: Self.total(list), url: Platform.list(filters.situation, organization: list.organization),
                    rows: list.rows.map { Row($0, now: now) }, more: list.next != nil)
        }
        retry = reading.failed
        if reading.failed {
            let old = reading.fetchedAt.map { " \(Format.asOf($0, offline: false, now: now))." } ?? ""
            message = t(.tasksFailed) + old
        } else if reading.value == nil {
            message = t(.loading)
        } else if sections.isEmpty {
            message = filters.query.search.isEmpty && filters.urgency.isEmpty ? filters.situation.empty : t(.noMatch)
        } else {
            message = nil
        }
    }

    private static func total(_ list: TaskSection) -> String? {
        guard let total = list.total else {
            return list.rows.count < TaskQuery.largest ? nil : t(.searchLimit, ["n": Format.count(TaskQuery.largest)])
        }
        return total > TaskSection.counted ? t(.totalMore, ["n": Format.count(TaskSection.counted)])
                                           : t(.total, ["n": Format.count(total)])
    }
}

/// What the page of the subscriptions shows. The provider switch belongs to the card of the tokens alone.
struct SubscriptionsModel {
    let tokens: TokenModel
    let histogram: HistogramModel
    let people: PeopleModel

    @MainActor init(_ state: WindowState) {
        let store = state.store
        tokens = TokenModel(store.tokenUse, summary: store.summary, provider: state.provider)
        histogram = HistogramModel(store.summary)
        people = PeopleModel(store.people, period: state.usagePeriod)
    }
}

/// The card "Subscriptions by free share": the counts of the hub, over every provider.
struct HistogramModel: Equatable {
    /// One count per tenth of the scale, or nothing while there are none.
    let columns: [Int]?
    let message: String?

    init(_ reading: Reading<Summary>) {
        columns = reading.value?.overview?.tenths
        message = columns != nil ? nil
                                 : t(reading.value == nil && !reading.failed ? .loadingSubscriptions : .histogramUnknown)
    }
}
