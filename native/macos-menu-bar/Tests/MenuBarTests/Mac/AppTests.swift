import AppKit
import SwiftUI
import XCTest
@testable import MenuBar

@MainActor
final class AppTests: XCTestCase {
    override func setUp() async throws { read(as: .en) }

    private func sample(_ state: DemoState = .big) -> MenuBarStore {
        MenuBarStore(defaults: isolatedDefaults(), locate: { false }, demo: state)
    }

    private func statusItem() -> NSStatusItem {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        addTeardownBlock { @MainActor in NSStatusBar.system.removeStatusItem(item) }
        return item
    }

    func testOnlyOneSurfaceIsOpenEvenWhenTheWindowClosesLate() {
        var surface = Surface.closed
        surface.toggle()
        XCTAssertEqual(surface, .overview)
        surface.closeWindow()
        XCTAssertEqual(surface, .overview)
        surface.toggle()
        XCTAssertEqual(surface, .closed)
        surface = .window
        surface.closeWindow()
        XCTAssertEqual(surface, .closed)
    }

    func testScreenChangeDismissesTheOverviewAndLeavesTheWindow() {
        let menu = MenuController(store: sample(), item: statusItem(), menu: NSMenu())
        menu.toggle()
        XCTAssertEqual(menu.surface, .overview)
        NotificationCenter.default.post(name: NSApplication.didChangeScreenParametersNotification, object: NSApp)
        XCTAssertEqual(menu.surface, .closed)
        menu.show(.settings)
        NotificationCenter.default.post(name: NSApplication.didChangeScreenParametersNotification, object: NSApp)
        XCTAssertEqual(menu.surface, .window)
    }

    func testOverviewAndWindowReplaceEachOther() throws {
        let store = sample()
        let windows = WindowController(store: store, frameName: UUID().uuidString)
        let menu = MenuController(store: store, item: statusItem(), menu: NSMenu(),
                                  openWindow: { windows.open($0, $1) }, closeWindow: { windows.close() })
        windows.closed = { [weak menu] in menu?.windowClosed() }
        defer { windows.close() }
        menu.toggle()
        menu.show(.tasks, .stuck)
        let window = try XCTUnwrap(windows.window)
        XCTAssertTrue(window.isVisible)
        XCTAssertEqual(menu.surface, .window)
        XCTAssertEqual(windows.state?.filters.key, TaskListKey(scope: .mine, situation: .stuck))
        menu.toggle()
        XCTAssertFalse(window.isVisible)
        XCTAssertEqual(menu.surface, .overview)
        menu.dismiss()
        XCTAssertEqual(menu.surface, .closed)
    }

    func testClosingAndOpeningKeepTheWindowItsFrameAndTheStore() throws {
        let store = sample()
        let name = "MenuBarTests-" + UUID().uuidString
        let controller = WindowController(store: store, frameName: name)
        defer {
            controller.close()
            NSWindow.removeFrame(usingName: name)
        }
        var closed = 0
        controller.closed = { closed += 1 }
        controller.open(.tasks)
        let window = try XCTUnwrap(controller.window)
        XCTAssertEqual(window.title, "DFX Agent Menu")
        XCTAssertEqual(window.frame.size, WindowController.initialSize)
        XCTAssertEqual(window.minSize, WindowController.minimumSize)
        XCTAssertTrue(window.isVisible)
        controller.open(.tasks, .stuck)
        XCTAssertTrue(controller.window === window)
        XCTAssertEqual(controller.state?.filters.situation, .stuck)
        window.setFrame(CGRect(origin: window.frame.origin, size: CGSize(width: 840, height: 565)), display: false)
        window.performClose(nil)
        XCTAssertEqual(closed, 1)
        XCTAssertFalse(window.isVisible)
        XCTAssertEqual(store.counts.value?.questions, 120)
        controller.open(.settings)
        XCTAssertTrue(controller.window === window)
        XCTAssertEqual(window.frame.size, CGSize(width: 840, height: 565))
        XCTAssertEqual(controller.state?.page, .settings)
    }

    func testMainMenuGivesTheSearchFieldItsKeyCommands() {
        let commands = AppDelegate.mainMenu().items.compactMap(\.submenu).flatMap(\.items)
        XCTAssertEqual(commands.map(\.keyEquivalent), ["q", "x", "c", "v", "a"])
        XCTAssertEqual(commands.first?.title, "Quit DFX Agent Menu")
    }
}

@MainActor
final class ViewTests: XCTestCase {
    private func sample(_ state: DemoState) -> MenuBarStore {
        MenuBarStore(defaults: isolatedDefaults(), locate: { false }, demo: state)
    }

    func testOverviewKeepsItsWidthAndABoundedHeightInEveryDemoState() throws {
        for language in Reader.Language.allCases {
            read(as: language)
            for state in DemoState.allCases {
                let view = OverviewView(model: OverviewModel(store: sample(state)))
                let image = try XCTUnwrap(ImageRenderer(content: view).cgImage)
                XCTAssertEqual(image.width, 360)
                XCTAssertLessThan(image.height, 720, "\(language) \(state)")  // fits the smallest Mac screen
            }
        }
    }

    func testStatusFitsAFullFigureAndACappedCount() throws {
        read(as: .de)
        let model = StatusModel(free: 100, questions: 120, offline: false)
        let view = StatusView(model: model)
        let bitmap = try XCTUnwrap(ImageRenderer(content: view).cgImage)
        let text = (model.text as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 13, weight: .medium)])
        let badge = ("99+" as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: 11, weight: .semibold)])
        XCTAssertGreaterThanOrEqual(CGFloat(bitmap.width), floor(16 + 13 + 16 + text.width + badge.width + 8))
        XCTAssertGreaterThanOrEqual(StatusHost(rootView: view).fittingSize.width, CGFloat(bitmap.width) - 1)
    }

    func testPagesFitBothWindowSizesInEveryDemoStateAndLanguage() throws {
        for language in Reader.Language.allCases {
            read(as: language)
            for name in DemoState.allCases {
                let store = sample(name)
                for page in WindowPage.allCases {
                    let state = WindowState(store: store, page: page, scope: .all, situation: .working)
                    if page == .tasks { state.filters.text = String(repeating: "Example ", count: 15) }
                    for size in [WindowController.initialSize, WindowController.minimumSize] {
                        let view = WindowView(state: state)
                        let renderer = ImageRenderer(content: view)
                        renderer.proposedSize = ProposedViewSize(size)
                        renderer.scale = 1
                        let image = try XCTUnwrap(renderer.cgImage, "\(name) \(page) \(size)")
                        XCTAssertEqual(image.width, Int(size.width))
                        XCTAssertEqual(image.height, Int(size.height))
                        let width = size.width - (size.width < 860 ? 185 : 233)
                        let body = ImageRenderer(content: view.page.fixedSize(horizontal: false, vertical: true))
                        body.proposedSize = ProposedViewSize(width: width, height: nil)
                        let rendered = try XCTUnwrap(body.cgImage)
                        XCTAssertLessThanOrEqual(rendered.width, Int(width), "\(language) \(name) \(page) \(size)")
                        XCTAssertGreaterThan(rendered.height, 25)
                    }
                }
            }
        }
    }

    func testCardsRenderWithoutValuesAndWithManySubscriptions() throws {
        read(as: .en)
        let now = Date(timeIntervalSince1970: 0)
        let store = MenuBarStore(defaults: isolatedDefaults(), locate: { false }, demo: .live, now: { now })
        let model = SubscriptionsModel(store: store, provider: nil)
        for count in [0, 1, 600] {
            let outlook = Outlook(course: count == 0 ? nil : store.course.value, provider: nil,
                                  summary: store.summary.value, now: now)
            let histogram = Histogram((0..<count).map { Double($0 % 101) })
            for card in [AnyView(CourseCard(outlook: outlook, expanded: .constant(count == 1))),
                         AnyView(UsageCard(model: model)),
                         AnyView(HistogramCard(histogram: histogram, usable: model.usable))] {
                let renderer = ImageRenderer(content: card.frame(width: 700))
                renderer.scale = 1
                let image = try XCTUnwrap(renderer.cgImage)
                XCTAssertEqual(image.width, 700)
                XCTAssertGreaterThan(image.height, 40)
            }
        }
    }
}
