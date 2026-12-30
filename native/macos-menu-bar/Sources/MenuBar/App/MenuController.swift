import AppKit
import Combine
import SwiftUI

/// What is open: the small overview or the window, never both.
enum Surface: Equatable {
    case closed, overview, window

    mutating func toggle() { self = self == .overview ? .closed : .overview }
    mutating func closeWindow() { if self == .window { self = .closed } }
}

private final class OverviewPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    var escape: (() -> Void)?
    override func cancelOperation(_ sender: Any?) { escape?() }
}

/// The status item, its menu and the overview under it.
@MainActor
final class MenuController: NSObject {
    private let store: MenuBarStore
    private let item: NSStatusItem
    private let menu: NSMenu
    private let openWindow: (WindowPage, TaskSituation) -> Void
    private let closeWindow: () -> Void
    private(set) var surface: Surface = .closed
    private var host: StatusHost?
    private var panel: OverviewPanel?
    private var content: NSHostingView<OverviewView>?
    private var monitors: [Any] = []
    private var screenObserver: NSObjectProtocol?
    private var observation: AnyCancellable?
    private var shown: StatusModel?
    private var updateQueued = false

    init(store: MenuBarStore, item: NSStatusItem, menu: NSMenu,
         openWindow: @escaping (WindowPage, TaskSituation) -> Void = { _, _ in },
         closeWindow: @escaping () -> Void = {}) {
        self.store = store
        self.item = item
        self.menu = menu
        self.openWindow = openWindow
        self.closeWindow = closeWindow
        super.init()
        observation = store.objectWillChange.sink { [weak self] _ in
            guard let self, !self.updateQueued else { return }
            self.updateQueued = true
            DispatchQueue.main.async { [weak self] in
                self?.updateQueued = false
                self?.update()
            }
        }
        if let button = item.button {
            button.target = self
            button.action = #selector(clicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        update()
    }

    /// Opens what the environment of the demo mode names.
    func launch() {
        guard let target = AppEnvironment.value("OPEN") else { return }
        DispatchQueue.main.async { [weak self] in
            if target == "overview" { self?.toggle() } else if let page = WindowPage(rawValue: target) { self?.show(page) }
        }
    }

    private func update() {
        let model = store.status
        if let button = item.button, shown != model {
            button.setAccessibilityLabel(model.label)
            let view = StatusView(model: model)
            let hosting = host ?? StatusHost(rootView: view)
            hosting.rootView = view
            hosting.setAccessibilityElement(false)
            hosting.invalidateIntrinsicContentSize()
            let size = hosting.fittingSize
            item.length = ceil(size.width)
            hosting.frame = NSRect(x: 0, y: (button.bounds.height - size.height) / 2,
                                   width: ceil(size.width), height: size.height)
            hosting.autoresizingMask = [.minYMargin, .maxYMargin]
            if host == nil { button.addSubview(hosting) }
            host = hosting
            shown = model
        }
        if surface == .overview { present() }
    }

    @objc private func clicked(_ button: NSStatusBarButton) {
        if let event = NSApp.currentEvent,
           event.type == .rightMouseUp || event.modifierFlags.contains(.control) {
            dismiss()
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: button.isFlipped ? button.bounds.height : 0), in: button)
        } else {
            toggle()
        }
    }

    func toggle() {
        if surface == .overview { dismiss(); return }
        if surface == .window { closeWindow() }
        surface = .overview
        store.opened()
        present()
        installMonitors()
    }

    func show(_ page: WindowPage, _ situation: TaskSituation = .answer) {
        dismiss()
        surface = .window
        store.opened()
        openWindow(page, situation)
    }

    func windowClosed() { surface.closeWindow() }

    func dismiss() {
        guard surface == .overview else { return }
        surface = .closed
        if let screenObserver { NotificationCenter.default.removeObserver(screenObserver) }
        screenObserver = nil
        monitors.forEach(NSEvent.removeMonitor)
        monitors = []
        panel?.orderOut(nil)
        item.button?.highlight(false)
        panel = nil
        content = nil
    }

    private func installMonitors() {
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in MainActor.assumeIsolated { self?.dismiss() } }
        let clicks: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        let local = NSEvent.addLocalMonitorForEvents(matching: clicks.union(.keyDown)) { [weak self] event in
            guard let self else { return event }
            if event.type == .keyDown {
                if event.keyCode == 53 { self.dismiss(); return nil }
            } else if !self.belongs(event.window) {
                self.dismiss()
            }
            return event
        }
        let global = NSEvent.addGlobalMonitorForEvents(matching: clicks) { [weak self] _ in self?.dismiss() }
        monitors = [local, global].compactMap { $0 }
    }

    /// The overview itself, the explanation that opened from it, or the status item.
    private func belongs(_ window: NSWindow?) -> Bool {
        guard let window else { return false }
        return window === panel || window.parent === panel || window === item.button?.window
    }

    private func present() {
        guard let anchor = item.button?.window, let screen = anchor.screen ?? NSScreen.main else { return }
        let solid = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        let view = OverviewView(model: OverviewModel(store: store), solid: solid,
                                open: { [weak self] in self?.show($0, $1) },
                                retry: { [weak self] in self?.store.retryQuestions() })
        let host = content ?? NSHostingView(rootView: view)
        host.rootView = view
        host.sizingOptions = [.intrinsicContentSize]
        host.invalidateIntrinsicContentSize()
        let size = host.fittingSize
        let bounds = screen.visibleFrame
        let left = min(max(bounds.minX + 8, anchor.frame.midX - size.width / 2), bounds.maxX - size.width - 8)
        let bottom = max(bounds.minY, anchor.frame.minY - 8 - size.height)
        let frame = CGRect(origin: CGPoint(x: left.rounded(), y: bottom.rounded()), size: size)
        let resized = panel?.frame.size != size
        let panel = panel ?? createPanel(host, frame: frame)
        self.panel = panel
        content = host
        (panel.contentView as? NSVisualEffectView)?.state = solid ? .inactive : .active
        panel.setFrame(frame, display: true)
        if resized { panel.invalidateShadow() }
        if !panel.isVisible { panel.makeKeyAndOrderFront(nil) }
        item.button?.highlight(true)
    }

    private func createPanel(_ host: NSView, frame: CGRect) -> OverviewPanel {
        let panel = OverviewPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel],
                                  backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .popUpMenu
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.appearance = NSAppearance(named: .aqua)
        panel.escape = { [weak self] in self?.dismiss() }
        let glass = NSVisualEffectView(frame: CGRect(origin: .zero, size: frame.size))
        glass.material = .popover
        glass.blendingMode = .behindWindow
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 16
        glass.layer?.masksToBounds = true
        host.frame = glass.bounds
        host.autoresizingMask = [.width, .height]
        glass.addSubview(host)
        panel.contentView = glass
        return panel
    }
}
