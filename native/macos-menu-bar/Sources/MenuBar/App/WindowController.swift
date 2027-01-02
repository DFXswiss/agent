import AppKit
import SwiftUI

private final class MainWindow: NSWindow {
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           event.charactersIgnoringModifiers == "w" {
            performClose(nil)
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    override func cancelOperation(_ sender: Any?) { performClose(sender) }
}

/// The one window of the app. Closing it keeps its frame and the store.
@MainActor
final class WindowController: NSObject, NSWindowDelegate {
    static let initialSize = CGSize(width: 1040, height: 640)
    static let minimumSize = CGSize(width: 760, height: 520)
    private let store: MenuBarStore
    private let frameName: String
    private(set) var window: NSWindow?
    private(set) var state: WindowState?
    var closed: (() -> Void)?

    init(store: MenuBarStore, frameName: String = "MainWindow") {
        self.store = store
        self.frameName = frameName
        super.init()
    }

    func open(_ page: WindowPage, _ situation: TaskSituation = .answer) {
        let window = window ?? createWindow()
        self.window = window
        if let state {
            if page == .tasks { state.filters = TaskFilters(situation: situation) }
            state.navigate(page)
        } else {
            let model = WindowState(store: store, page: page, situation: situation)
            state = model
            let host = NSHostingView(rootView: WindowView(state: model))
            host.sizingOptions = []
            // As the content view itself, the host would replace the smallest size of the window at its layout.
            let content = NSView(frame: host.frame)
            host.autoresizingMask = [.width, .height]
            content.addSubview(host)
            window.contentView = content
            host.frame = content.bounds
            model.load()
        }
        if window.isMiniaturized { window.deminiaturize(nil) }
        NSApplication.shared.activate()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(window.contentView?.subviews.first)
    }

    private func createWindow() -> NSWindow {
        let window = MainWindow(contentRect: CGRect(origin: .zero, size: Self.initialSize),
                                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                backing: .buffered, defer: false)
        window.title = AppInfo.name
        window.appearance = NSAppearance(named: .aqua)
        window.isReleasedWhenClosed = false
        window.minSize = Self.minimumSize
        window.setFrame(CGRect(origin: .zero, size: Self.initialSize), display: false)
        if !window.setFrameUsingName(frameName) { window.center() }
        window.setFrameAutosaveName(frameName)
        window.delegate = self
        return window
    }

    func close() { window?.close() }

    func windowWillClose(_ notification: Notification) {
        window?.saveFrame(usingName: frameName)
        store.hideTasks()
        store.hidePeople()
        state = nil
        window?.contentView = nil
        closed?()
    }

    func windowDidMiniaturize(_ notification: Notification) {
        store.hideTasks()
        store.hidePeople()
    }
    func windowDidDeminiaturize(_ notification: Notification) { state?.load() }
}
