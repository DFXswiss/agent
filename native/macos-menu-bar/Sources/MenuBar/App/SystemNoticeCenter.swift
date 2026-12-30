import AppKit
import UserNotifications

/// The notifications of macOS. A click opens the task on the platform or a page of the window.
@MainActor
final class SystemNoticeCenter: NSObject, NoticeCenter, UNUserNotificationCenterDelegate {
    private let show: (WindowPage) -> Void

    init(show: @escaping (WindowPage) -> Void) {
        self.show = show
        super.init()
        UNUserNotificationCenter.current().delegate = self
    }

    func requestPermission() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    func post(_ notice: Notice) {
        let content = UNMutableNotificationContent()
        content.title = notice.title
        content.body = notice.body
        content.sound = .default
        content.userInfo = NoticeDestination.info(notice.target)
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request) { _ in }
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification,
        withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completion([.banner, .list, .sound])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
        withCompletionHandler completion: @escaping () -> Void
    ) {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { completion(); return }
        let target = NoticeDestination(response.notification.request.content.userInfo)
        Task { @MainActor in
            switch target {
            case .task(let url): NSWorkspace.shared.open(url)
            case .page(let page): self.show(page)
            }
            completion()
        }
    }
}
