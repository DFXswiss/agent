import AppKit

/// Starts the app. It has no Dock icon; the status item holds everything.
@MainActor
public enum MenuBarApp {
    private static let delegate = AppDelegate()

    public static func run() {
        let app = NSApplication.shared
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        app.run()
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let store = MenuBarStore(demo: DemoState.environment)
    private var controller: MenuController?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.mainMenu = Self.mainMenu()
        let windows = WindowController(store: store)
        let controller = MenuController(
            store: store, item: NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength), menu: statusMenu(),
            openWindow: { windows.open($0, $1) }, closeWindow: { windows.close() })
        windows.closed = { [weak controller] in controller?.windowClosed() }
        self.controller = controller
        // The system refuses notifications to a program without a bundle (`swift run`).
        if DemoState.environment == nil, Bundle.main.bundleIdentifier != nil {
            store.connectNotifications(SystemNoticeCenter { [weak controller] in controller?.show($0) })
        }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(woke),
                                                          name: NSWorkspace.didWakeNotification, object: nil)
        store.start()
        controller.launch()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func applicationWillTerminate(_ notification: Notification) { store.stop() }

    private func statusMenu() -> NSMenu {
        let menu = NSMenu()
        menu.addItem(withTitle: t(.openWindow), action: #selector(openWindow), keyEquivalent: "").target = self
        menu.addItem(withTitle: t(.refresh), action: #selector(refresh), keyEquivalent: "r").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: t(.quit, ["app": AppInfo.name]), action: #selector(NSApplication.terminate(_:)),
                     keyEquivalent: "q")
        return menu
    }

    /// The menu an app without a Dock icon never shows. It gives the search field its key commands.
    static func mainMenu() -> NSMenu {
        let app = NSMenu(title: AppInfo.name)
        app.addItem(withTitle: t(.quit, ["app": AppInfo.name]), action: #selector(NSApplication.terminate(_:)),
                    keyEquivalent: "q")
        let edit = NSMenu(title: t(.edit))
        edit.addItem(withTitle: t(.cut), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: t(.copy), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: t(.paste), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: t(.selectAll), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let menu = NSMenu()
        for submenu in [app, edit] {
            let entry = NSMenuItem(title: submenu.title, action: nil, keyEquivalent: "")
            entry.submenu = submenu
            menu.addItem(entry)
        }
        return menu
    }

    @objc private func openWindow() { controller?.show(.subscriptions) }
    @objc private func refresh() { Task { await store.refreshAll() } }
    @objc private func woke() { store.woke() }
}
