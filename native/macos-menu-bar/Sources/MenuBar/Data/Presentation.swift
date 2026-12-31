import Foundation

/// The status item in the menu bar.
struct StatusModel: Equatable {
    let free: Double?
    let offline: Bool
    let text: String
    let badge: String?
    let label: String

    init(free: Double?, questions: Int?, offline: Bool) {
        self.free = free.asPercent
        self.offline = offline
        text = self.free.map { t(.free, ["p": Format.percent($0)]) } ?? "DFX"
        badge = TaskCounts.badge(questions)
        let waiting = questions.map { "\(t(.waiting)): \(Format.count($0))" }
        label = [AppInfo.name, self.free == nil ? nil : text, waiting].compactMap { $0 }.joined(separator: ", ")
    }
}

enum AppInfo {
    static let name = "DFX Agent"
}

/// The small overview under the status item.
struct OverviewModel {
    struct Provider {
        let id: String
        let name: String
        let free: Double?
        let text: String
    }

    struct Question {
        let id: String?
        let title: String
        let age: String
        let url: URL?
    }

    struct Row {
        let situation: TaskSituation
        let count: String
    }

    enum Urgencies { case unknown, running, paused }

    let unpaired: Bool
    let offline: Bool
    let readAt: String
    let free: String
    /// The figure with its full name, for VoiceOver.
    let freeLabel: String
    let urgencies: Urgencies
    let status: String
    let runsAgain: String?
    let providers: [Provider]
    let count: String
    let questions: [Question]
    let showAll: String?
    let rows: [Row]
    let listStatus: String?
    let retry: Bool

    @MainActor init(store: MenuBarStore, now: Date = Date()) {
        let summary = store.summary.value
        let counts = store.counts.value
        unpaired = store.unpaired
        offline = store.offline
        readAt = store.unpaired ? t(.unpaired) : Format.asOf(store.readAt, offline: store.offline, now: now)
        free = store.status.free == nil ? Format.none : store.status.text
        freeLabel = HeadModel.label(free)

        if let urgency = summary?.overview?.urgency, !store.summary.failed {
            urgencies = urgency.paused.isEmpty ? .running : .paused
            status = urgency.paused.isEmpty ? t(.urgencyNonePaused)
                : "\(t(.urgencyTitle)): \(urgency.paused.map(urgencyName).joined(separator: ", "))"
            runsAgain = urgency.lowRunsAgain.flatMap { $0 > now ? $0 : nil }.map {
                t(.urgencyRunsAgain, ["urgency": urgencyName("low"), "time": Format.dayClock($0, now: now)])
            }
        } else {
            urgencies = .unknown
            status = "\(t(.urgencyTitle)): \(t(.urgencyUnknown))"
            runsAgain = nil
        }
        // Calm pages show at most ten entries of a list.
        providers = (summary?.groups ?? []).prefix(10).map {
            Provider(id: $0.provider, name: Kinds.shared.name($0.provider), free: $0.free.asPercent,
                     text: $0.free.asPercent.map { t(.free, ["p": Format.percent($0)]) } ?? Format.none)
        }
        count = counts?.questions.map(TaskCounts.capped) ?? Format.none
        questions = (store.questions.value?.first ?? []).map {
            Question(id: $0.taskId, title: $0.displayTitle, age: Format.age($0.activity, now: now), url: $0.url)
        }
        showAll = counts?.questions.flatMap { $0 > Questions.named ? t(.showAll, ["count": Format.count($0)]) : nil }
        rows = [TaskSituation.stuck, .person, .pending, .working].map {
            Row(situation: $0, count: Format.count(counts?.count(.mine, $0)))
        }
        retry = store.questions.failed || (store.counts.failed && counts == nil)
        if retry {
            listStatus = t(.tasksFailed)
        } else if store.questions.value == nil {
            listStatus = t(.loading)
        } else {
            listStatus = questions.isEmpty ? t(.emptyAnswer) : nil
        }
    }
}

extension MenuBarStore {
    var status: StatusModel {
        StatusModel(free: unpaired ? nil : summary.value?.free, questions: unpaired ? nil : counts.value?.questions,
                    offline: offline)
    }
}
