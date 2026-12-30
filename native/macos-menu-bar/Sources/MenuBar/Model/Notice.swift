import Foundation

/// What the last notices were about. It is kept in the settings of the app and holds IDs and urgencies, no titles.
struct NoticeState: Codable, Equatable {
    /// The agent these were read with.
    var pairing: String?
    // Each part establishes its own baseline with its first successful read.
    var questionIDs: Set<String>?
    var paused: Set<String>?
}

struct NoticeSettings: Equatable {
    var questions = true
    var paused = true
    var resumed = true
}

/// A notification about what is new since the last read. Which urgency is paused says the hub.
struct Notice: Equatable {
    enum Target: Equatable {
        case task(id: String, organization: String)
        case page(WindowPage)
    }

    let title: String
    let body: String
    let target: Target

    static func decide(known: NoticeState?, questions: [TaskRow]?, urgency: Overview.Urgency?,
                       settings: NoticeSettings = NoticeSettings()) -> (NoticeState, Notice?) {
        var next = known ?? NoticeState()
        var events: [Notice] = []
        if let questions {
            let ids = Set(questions.compactMap(\.taskId))
            if settings.questions, let previous = next.questionIDs,
               let question = question(questions, added: ids.subtracting(previous)) {
                events.append(question)
            }
            next.questionIDs = ids
        }
        if let urgency {
            if let previous = next.paused { events += urgencies(urgency, before: previous, settings: settings) }
            next.paused = Set(urgency.paused)
        }
        guard let first = events.first else { return (next, nil) }
        let extra = events.dropFirst().map { [$0.title + ".", $0.body].filter { !$0.isEmpty }.joined(separator: " ") }
        let body = ([first.body] + extra).filter { !$0.isEmpty }.joined(separator: "\n")
        return (next, Notice(title: first.title, body: body, target: first.target))
    }

    private static func question(_ rows: [TaskRow], added: Set<String>) -> Notice? {
        guard added.count == 1, let row = rows.first(where: { $0.taskId.map(added.contains) ?? false }),
              let id = row.taskId else {
            return added.isEmpty ? nil : Notice(title: t(.noticeQuestions), body: "", target: .page(.tasks))
        }
        let target = row.orgId.map { Target.task(id: id, organization: $0) } ?? .page(.tasks)
        // macOS keeps a notification outside the app and shows it on a locked screen, so it names no title.
        return Notice(title: t(.noticeQuestion), body: t(.noticeAnswer), target: target)
    }

    private static func urgencies(_ urgency: Overview.Urgency, before: Set<String>,
                                  settings: NoticeSettings) -> [Notice] {
        func body(_ key: TextKey) -> String { urgency.lowest.map { t(key, ["p": Format.percent($0)]) } ?? "" }
        if urgency.paused.isEmpty {
            guard settings.resumed, !before.isEmpty else { return [] }
            return [Notice(title: t(.noticeResumed), body: body(.noticeFree), target: .page(.subscriptions))]
        }
        guard settings.paused else { return [] }
        return urgency.paused.filter { !before.contains($0) }.map {
            Notice(title: t(.noticePaused, ["urgency": urgencyName($0)]), body: body(.noticeLowest),
                   target: .page(.subscriptions))
        }
    }
}
