import Foundation

/// What the last notices were about. It is kept in the settings of the app and holds IDs and thresholds, no titles.
struct NoticeState: Codable, Equatable {
    /// The agent these were read with.
    var pairing: String?
    // Each part establishes its own baseline with its first successful read.
    var questionIDs: Set<String>?
    var paused: [String: Double]?
}

struct NoticeSettings: Equatable {
    var questions = true
    var paused = true
    var resumed = true
}

struct Notice: Equatable {
    enum Target: Equatable {
        case task(id: String, organization: String)
        case page(WindowPage)
    }

    let title: String
    let body: String
    let target: Target

    static func decide(known: NoticeState?, questions: [TaskRow]?, free: Double?, thresholds: [String: Double],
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
        if let free = free.asPercent {
            events += urgencies(&next, free: free, thresholds: thresholds, settings: settings)
        }
        guard let first = events.first else { return (next, nil) }
        let extra = events.dropFirst().map { "\($0.title). \($0.body)" }
        let body = ([first.body] + extra).filter { !$0.isEmpty }.joined(separator: "\n")
        return (next, Notice(title: first.title, body: body, target: first.target))
    }

    private static func question(_ rows: [TaskRow], added: Set<String>) -> Notice? {
        guard added.count == 1, let row = rows.first(where: { $0.taskId.map(added.contains) ?? false }),
              let id = row.taskId else {
            return added.isEmpty ? nil : Notice(title: t(.noticeQuestions, ["n": Format.count(added.count)]),
                                                body: "", target: .page(.tasks))
        }
        let target = row.orgId.map { Target.task(id: id, organization: $0) } ?? .page(.tasks)
        // macOS keeps a notification outside the app and shows it on a locked screen, so it names no title.
        return Notice(title: t(.noticeQuestion), body: t(.noticeAnswer), target: target)
    }

    private static func urgencies(_ next: inout NoticeState, free: Double, thresholds: [String: Double],
                                  settings: NoticeSettings) -> [Notice] {
        let marks = Summary.pausable.compactMap { urgency in thresholds[urgency].asPercent.map { (urgency, $0) } }
        guard !marks.isEmpty else { return [] }
        let previous = next.paused
        // A missing threshold cannot establish that an urgency that was paused runs again.
        var paused = previous ?? [:]
        for (urgency, mark) in marks { paused[urgency] = free < mark ? mark : nil }
        next.paused = paused
        guard let previous else { return [] }

        var events: [Notice] = []
        if settings.paused {
            for (urgency, mark) in marks where free < mark && previous[urgency] == nil {
                events.append(Notice(title: t(.noticePaused, ["urgency": urgencyName(urgency)]),
                                     body: t(.noticeBelow, ["p": Format.percent(mark)]), target: .page(.subscriptions)))
            }
        }
        if settings.resumed, !previous.isEmpty, paused.isEmpty {
            events.append(Notice(title: t(.noticeResumed), body: t(.noticeFree, ["p": Format.percent(free)]),
                                 target: .page(.subscriptions)))
        }
        return events
    }
}
