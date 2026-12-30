import Foundation

/// Where notifications go: the system, or a double in a test.
@MainActor
protocol NoticeCenter: AnyObject {
    func requestPermission()
    func post(_ notice: Notice)
}

/// Compares each read with what the last notifications were about.
@MainActor
final class Notifier {
    static let stateKey = "noticeState"
    private let defaults: UserDefaults
    private let center: any NoticeCenter
    private var known: NoticeState?

    init(defaults: UserDefaults, center: any NoticeCenter) {
        self.defaults = defaults
        self.center = center
        known = defaults.data(forKey: Self.stateKey).flatMap { try? JSONDecoder().decode(NoticeState.self, from: $0) }
    }

    /// The next read is compared with nothing and stays silent.
    func forget() {
        known = nil
        defaults.removeObject(forKey: Self.stateKey)
    }

    func refresh(pairing: String?, summary: Summary?, questions: [TaskRow]?, settings: NoticeSettings) {
        // Another pairing may be another person's, also when the app did not run in between.
        let before = known?.pairing == pairing ? known : NoticeState(pairing: pairing)
        let free = summary?.urgencyKnown == true ? summary?.compared : nil
        let (next, notice) = Notice.decide(known: before, questions: questions, free: free,
                                           thresholds: summary?.thresholds ?? [:], settings: settings)
        if known != next, let data = try? JSONEncoder().encode(next) {
            defaults.set(data, forKey: Self.stateKey)
            known = next
        }
        if let notice { center.post(notice) }
    }
}

/// What a click on a notification opens. The system hands back plain values, which are checked again.
enum NoticeDestination: Equatable {
    case task(URL)
    case page(WindowPage)

    static func info(_ target: Notice.Target) -> [String: String] {
        switch target {
        case .task(let id, let organization): return ["task": id, "organization": organization]
        case .page(let page): return ["page": page.rawValue]
        }
    }

    init(_ info: [AnyHashable: Any]) {
        if let url = Platform.task(info["task"] as? String, organization: info["organization"] as? String) {
            self = .task(url)
        } else {
            self = .page((info["page"] as? String).flatMap(WindowPage.init) ?? .tasks)
        }
    }
}
