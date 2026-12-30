import Foundation

/// The reader of the app: the language of the system and the zone of the reader's days.
enum Reader {
    enum Language: String, CaseIterable { case en, de }

    static var language = preferred(Locale.preferredLanguages)
    static var zone = TimeZone.autoupdatingCurrent

    static func preferred(_ languages: [String]) -> Language {
        languages.first.flatMap { Language(rawValue: String($0.prefix(2))) } ?? .en
    }

    static var locale: Locale { Locale(identifier: language.rawValue) }

    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar
    }
}

/// The files `install.py` puts into the app bundle. Without a bundle (`swift run`, `swift test`) they come from the
/// repository.
enum Resources {
    static let package = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()

    static func data(_ name: String, source: URL) -> Data? {
        let bundled = Bundle.main.resourceURL?.appendingPathComponent(name)
        return bundled.flatMap { try? Data(contentsOf: $0) } ?? (try? Data(contentsOf: source))
    }
}

/// Every text a person sees. The raw value is the key in `texts.json`, the one catalog of both languages.
enum TextKey: String, CaseIterable {
    case subscriptions = "page.subscriptions"
    case tasks = "page.tasks"
    case settings = "page.settings"

    case freeHeadline = "free.headline"
    case free = "free.value"
    case freeLast = "free.last"
    case usable = "free.usable"
    case freeNet = "free.net"
    case noData = "free.none"
    case provider = "provider.label"
    case providerAll = "provider.all"

    case availability = "availability.title"
    case workspace = "total.workspace"
    case totalOne = "total.one"
    case totalMany = "total.many"
    case usableNow = "total.usable"
    case unverifiable = "total.unverifiable"
    case asking = "total.asking"
    case nextRelease = "total.release"

    case releases = "releases.title"
    case releaseGain = "releases.gain"
    case releaseGainSpoken = "releases.gain-spoken"
    case releasesCaption = "releases.caption"
    case releasesNone = "releases.none"
    case releasesUnknown = "releases.unknown"

    case urgencyTitle = "urgency.title"
    case urgencyLabel = "urgency.label"
    case urgencyLow = "urgency.low"
    case urgencyNormal = "urgency.normal"
    case urgencyHigh = "urgency.high"
    case urgencyUrgent = "urgency.urgent"
    case urgencyAny = "urgency.any"
    case urgencyUnknown = "urgency.unknown"
    case urgencyNonePaused = "urgency.none-paused"
    case urgencyRunsAgain = "urgency.runs-again"

    case charts = "charts.title"
    case historyTitle = "history.title"
    case historyFailed = "history.failed"
    case historyUnprepared = "history.unprepared"
    case now = "history.now"
    case outlookRange = "outlook.range"
    case outlookTomorrow = "outlook.tomorrow"
    case outlookMissing = "outlook.missing"
    case outlookPaused = "outlook.paused"
    case outlookMayPause = "outlook.may-pause"
    case outlookUnlikely = "outlook.unlikely"
    case outlookNote = "outlook.note"
    case outlookProbably = "outlook.probably"
    case outlookAbout = "outlook.about"
    case table = "table.show"
    case tableDay = "table.day"
    case tableLowest = "table.lowest"
    case tableHighest = "table.highest"
    case tableTomorrow = "table.tomorrow"

    case usageTitle = "usage.title"
    case usageAverage = "usage.average"
    case usageToday = "usage.today"
    case usageMissing = "usage.missing"
    case usageUnprepared = "usage.unprepared"
    case usageAbout = "usage.about"

    case peopleTitle = "people.title"
    case period = "people.period"
    case periodFiveHour = "people.five-hour"
    case periodWeek = "people.week"
    case peopleLoading = "people.loading"
    case peopleFailed = "people.failed"
    case reload = "people.reload"
    case peopleEmpty = "people.empty"
    case tokens = "people.tokens"
    case peopleBar = "people.bar"
    case sessionsOne = "people.sessions-one"
    case sessionsMany = "people.sessions-many"
    case you = "people.you"
    case personUnknown = "people.unknown"
    case agentOf = "people.agent-of"
    case agentUnknown = "people.agent-unknown"
    case reasonTimeout = "reason.timeout"
    case reasonFailed = "reason.failed"
    case reasonResponse = "reason.response"

    case histogramTitle = "histogram.title"
    case histogramRange = "histogram.range"
    case histogramAbout = "histogram.about"

    case waiting = "tasks.waiting"
    case showAll = "tasks.show-all"
    case untitled = "tasks.untitled"
    case situation = "tasks.situation"
    case situationAnswer = "situation.answer"
    case situationPerson = "situation.person"
    case situationWorking = "situation.working"
    case situationStuck = "situation.stuck"
    case emptyAnswer = "empty.answer"
    case emptyPerson = "empty.person"
    case emptyWorking = "empty.working"
    case emptyStuck = "empty.stuck"
    case noMatch = "tasks.no-match"
    case whose = "tasks.whose"
    case whoseMine = "tasks.mine"
    case whoseAll = "tasks.all"
    case search = "tasks.search"
    case searchClear = "tasks.search-clear"
    case order = "order.label"
    case orderUrgency = "order.urgency"
    case orderNewest = "order.newest"
    case orderOldest = "order.oldest"
    case failed = "tasks.failed"
    case more = "tasks.more"
    case shown = "tasks.shown"
    case loaded = "tasks.loaded"
    case openPlatform = "tasks.open-platform"

    case loading = "state.loading"
    case loadingSubscriptions = "state.loading-subscriptions"
    case tasksFailed = "state.tasks-failed"
    case retry = "state.retry"
    case offline = "state.offline"
    case asOf = "state.as-of"
    case unpaired = "state.unpaired"
    case pairing = "state.pairing"
    case pairingCommand = "state.pairing-command"
    case connected = "state.connected"
    case connection = "state.connection"

    case notifications = "notice.title"
    case noticeQuestion = "notice.question"
    case noticeQuestions = "notice.questions"
    case noticePausedSwitch = "notice.paused-switch"
    case noticePaused = "notice.paused"
    case noticeBelow = "notice.below"
    case noticeResumed = "notice.resumed"
    case noticeFree = "notice.free"
    case noticeQuestionHint = "notice.question-hint"
    case noticePausedHint = "notice.paused-hint"
    case noticeResumedHint = "notice.resumed-hint"
    case polling = "polling.label"
    case pollingMinutes = "polling.minutes"
    case pollingHint = "polling.hint"

    case about = "menu.about"
    case openWindow = "menu.open-window"
    case refresh = "menu.refresh"
    case quit = "menu.quit"
    case edit = "menu.edit"
    case cut = "menu.cut"
    case copy = "menu.copy"
    case paste = "menu.paste"
    case selectAll = "menu.select-all"

    case minutesAgo = "time.minutes"
    case hoursAgo = "time.hours"
    case yesterday = "time.yesterday"
    case dayBefore = "time.day-before"
    case daysAgo = "time.days"
    case weekAgo = "time.week"
    case weeksAgo = "time.weeks"
    case monthAgo = "time.month"
    case monthsAgo = "time.months"
    case yearAgo = "time.year"
    case yearsAgo = "time.years"
    case tomorrow = "time.tomorrow"
    case timeIn = "time.in"
    case spanDay = "span.day"
    case spanDays = "span.days"
    case spanHours = "span.hours"
    case spanMinutes = "span.minutes"

    case demoTask = "demo.task"
    case demoPerson = "demo.person"
}

enum Texts {
    static let catalog: [String: [String: String]] = {
        let data = Resources.data("texts.json", source: Resources.package.appendingPathComponent("texts.json"))
        return data.flatMap { try? JSONDecoder().decode([String: [String: String]].self, from: $0) } ?? [:]
    }()
}

/// The text of a key in the language of the reader, with its values filled in.
func t(_ key: TextKey, _ values: [String: String] = [:]) -> String {
    var text = Texts.catalog[key.rawValue]?[Reader.language.rawValue] ?? key.rawValue
    for (name, value) in values { text = text.replacingOccurrences(of: "{\(name)}", with: value) }
    return text
}

func urgencyName(_ urgency: String) -> String {
    let names: [String: TextKey] = ["low": .urgencyLow, "normal": .urgencyNormal, "high": .urgencyHigh,
                                    "urgent": .urgencyUrgent]
    return names[urgency].map { t($0) } ?? urgency
}

extension TaskSituation {
    var label: String {
        switch self {
        case .answer: return t(.situationAnswer)
        case .person: return t(.situationPerson)
        case .working: return t(.situationWorking)
        case .stuck: return t(.situationStuck)
        }
    }

    var empty: String {
        switch self {
        case .answer: return t(.emptyAnswer)
        case .person: return t(.emptyPerson)
        case .working: return t(.emptyWorking)
        case .stuck: return t(.emptyStuck)
        }
    }
}

extension TaskOrder {
    var label: String {
        switch self {
        case .urgency: return t(.orderUrgency)
        case .oldest: return t(.orderOldest)
        case .newest: return t(.orderNewest)
        }
    }
}

extension WindowPage {
    var title: String {
        switch self {
        case .subscriptions: return t(.subscriptions)
        case .tasks: return t(.tasks)
        case .settings: return t(.settings)
        }
    }
}
