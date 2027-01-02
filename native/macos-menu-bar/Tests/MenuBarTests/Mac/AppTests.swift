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
        XCTAssertEqual(windows.state?.filters.query, TaskQuery(situation: .stuck))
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
        XCTAssertEqual(window.title, "DFX Agent")
        assertSize(of: window, WindowController.initialSize)
        XCTAssertTrue(window.isVisible)
        controller.open(.tasks, .stuck)
        XCTAssertTrue(controller.window === window)
        XCTAssertEqual(controller.state?.filters.situation, .stuck)
        window.setFrame(CGRect(origin: window.frame.origin, size: CGSize(width: 840, height: 565)), display: false)
        // A small screen makes the window smaller when it comes to the front. That happens here once without the app,
        // so the size before closing is the one to find again on every screen.
        window.orderOut(nil)
        window.makeKeyAndOrderFront(nil)
        assertSize(of: window, CGSize(width: 840, height: 565))
        let kept = window.frame.size
        window.performClose(nil)
        XCTAssertEqual(closed, 1)
        XCTAssertFalse(window.isVisible)
        XCTAssertEqual(store.counts.value?.questions, 120)
        controller.open(.settings)
        XCTAssertTrue(controller.window === window)
        assertSize(of: window, CGSize(width: 840, height: 565))
        XCTAssertEqual(window.frame.size, kept)
        XCTAssertEqual(controller.state?.page, .settings)
    }

    /// The window has the size asked for. Where the screen has no room for it, macOS makes the window smaller, but never
    /// smaller than the app allows. The layout comes first: it is what could replace the smallest size.
    private func assertSize(of window: NSWindow, _ asked: CGSize, line: UInt = #line) {
        window.layoutIfNeeded()
        let smallest = WindowController.minimumSize
        let size = window.frame.size
        let screen = (window.screen ?? NSScreen.main)?.visibleFrame.size ?? .zero
        let found = "window \(size), screen \(screen)"
        XCTAssertEqual(window.minSize, smallest, found, line: line)
        XCTAssertEqual(window.contentView?.subviews.first?.frame, window.contentView?.bounds, found, line: line)
        if screen.width >= asked.width, screen.height >= asked.height {
            XCTAssertEqual(size, asked, found, line: line)
        } else {
            XCTAssertTrue((smallest.width...asked.width).contains(size.width), found, line: line)
            XCTAssertTrue((smallest.height...asked.height).contains(size.height), found, line: line)
        }
    }

    func testMainMenuGivesTheSearchFieldItsKeyCommands() {
        let commands = AppDelegate.mainMenu().items.compactMap(\.submenu).flatMap(\.items)
        XCTAssertEqual(commands.map(\.keyEquivalent), ["q", "x", "c", "v", "a"])
        XCTAssertEqual(commands.first?.title, "Quit DFX Agent")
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
                    state.load()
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

    /// Several people, more than ten, one person, no release and nobody, a failed use, and no answer at all.
    func testHeadCardAndPeopleKeepTheirWidthInEveryStateAndLanguage() throws {
        func height(_ card: some View, width: CGFloat, _ name: String) throws -> Int {
            let renderer = ImageRenderer(content: card.fixedSize(horizontal: false, vertical: true))
            renderer.proposedSize = ProposedViewSize(width: width, height: nil)
            renderer.scale = 1
            let image = try XCTUnwrap(renderer.cgImage, name)
            XCTAssertLessThanOrEqual(image.width, Int(width), name)
            return image.height
        }
        for language in Reader.Language.allCases {
            read(as: language)
            // The narrowest and the default column of the window.
            for width in [WindowController.minimumSize.width - 185, WindowController.initialSize.width - 233] {
                var heights: [DemoState: Int] = [:]
                for name in [DemoState.live, .big, .low, .quiet, .offline] {
                    let store = sample(name)
                    let model = HeadModel(store.summary, now: store.summary.fetchedAt ?? Date())
                    let head = try height(HeadContent(model: model), width: width, "\(language) \(name)")
                    // The ring stands beside the releases, or above them when the width is not enough for both.
                    if width < 700 {
                        XCTAssertGreaterThan(head, 380, "\(language) \(name)")
                    } else {
                        XCTAssertLessThan(head, 340, "\(language) \(name)")
                    }
                    let people = PeopleModel(store.people, period: .fiveHour)
                    let card = PeopleCard(model: people, period: .constant(.fiveHour), reload: {})
                    heights[name] = try height(card, width: min(width, 440), "\(language) \(name) people")
                }
                XCTAssertGreaterThan(try XCTUnwrap(heights[.live]), try XCTUnwrap(heights[.low]))
                XCTAssertGreaterThan(try XCTUnwrap(heights[.big]), try XCTUnwrap(heights[.live]))
                let empty = HeadContent(model: HeadModel(Reading(), now: Date()))
                XCTAssertGreaterThan(try height(empty, width: width, "\(language) empty"), 240)
            }
        }
    }

    /// Releases of other days, one, two or no release, and one, three or ten providers.
    func testHeadCardKeepsItsHeightWithOtherDaysAndFewerReleases() throws {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        func height(days: Double, releases: Int, providers: Int) throws -> Int {
            let steps = (0..<releases).map {
                Overview.Release(date: now.addingTimeInterval(Double($0 + 1) * (days * 86400 + 4860)), gain: 1,
                                 free: 41 + Double($0))
            }
            let groups = (0..<providers).map { ProviderGroup("provider-\($0)", free: 40) }
            let summary = Summary(free: 40, groups: groups, overview: .sample(at: now, releases: steps))
            let reading = Reading(value: summary, fetchedAt: now)
            let card = HeadContent(model: HeadModel(reading, now: now)).fixedSize(horizontal: false, vertical: true)
            let renderer = ImageRenderer(content: card)
            renderer.proposedSize = ProposedViewSize(width: 807, height: nil)
            renderer.scale = 1
            let image = try XCTUnwrap(renderer.cgImage)
            XCTAssertLessThanOrEqual(image.width, 807)
            return image.height
        }
        for language in Reader.Language.allCases {
            read(as: language)
            let today = try height(days: 0, releases: 5, providers: 2)
            for releases in [1, 2, 5] {
                XCTAssertEqual(try height(days: 1, releases: releases, providers: 2), today, "\(language) \(releases)")
            }
            XCTAssertLessThanOrEqual(try height(days: 1, releases: 0, providers: 2), today)
            XCTAssertGreaterThan(try height(days: 0, releases: 5, providers: 3), today)
            XCTAssertGreaterThan(try height(days: 0, releases: 5, providers: 10), today)
        }
    }

    /// The ring at a point of its circle: the share there is 0 to 100, from the top and clockwise.
    private func colour(of ring: HeadRing, at share: Double) throws -> (red: CGFloat, blue: CGFloat) {
        let renderer = ImageRenderer(content: ring.background(.white))
        renderer.scale = 1
        let image = NSBitmapImageRep(cgImage: try XCTUnwrap(renderer.cgImage))
        let angle = (share * 3.6 - 90) * .pi / 180
        let colour = try XCTUnwrap(image.colorAt(x: Int(108 + 83 * cos(angle)), y: Int(108 + 83 * sin(angle)))?
            .usingColorSpace(.sRGB))
        return (colour.redComponent, colour.blueComponent)
    }

    func testTheRingShowsNowInBlueAndTheReleaseInLightBlue() throws {
        read(as: .en)
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let releases = [60.0, 80].enumerated().map { place, free in
            Overview.Release(date: now.addingTimeInterval(Double(place + 1) * 600), gain: 20, free: free)
        }
        let summary = Summary(free: 40, groups: [ProviderGroup("one", free: 40)],
                              overview: .sample(at: now, releases: releases))
        let model = HeadModel(Reading(value: summary, fetchedAt: now), now: now)
        func ring(filled: Bool = true, focus: Int? = nil) -> HeadRing {
            HeadRing(model: model, pose: HeadPose(model, filled: filled, focus: focus),
                     cause: Motion.Cause(filled: filled, figure: model.figure, focus: focus), still: true)
        }
        XCTAssertLessThan(try colour(of: ring(), at: 20).red, 0.4, "free now")
        // The colour space of the renderer moves the light blue a little; blue and the empty ring stay far from it.
        XCTAssertEqual(try colour(of: ring(), at: 70).red, 169.0 / 255, accuracy: 0.1, "after the last release")
        XCTAssertGreaterThan(try colour(of: ring(), at: 90).red, 0.9, "used")
        XCTAssertEqual(try colour(of: ring(focus: 0), at: 52).red, 169.0 / 255, accuracy: 0.1)
        XCTAssertGreaterThan(try colour(of: ring(focus: 0), at: 70).red, 0.9, "the first release ends before it")
        XCTAssertGreaterThan(try colour(of: ring(filled: false), at: 20).red, 0.9, "empty at the start")
    }

    /// The dates are there, and none leaves the chart at its right end.
    func testTheDatesStandBelowTheChartAndEndWithIt() throws {
        let now = try XCTUnwrap(HubTime.parse("2026-12-30T12:30:00Z"))
        let hours = (0..<158).map { now.addingTimeInterval(-1800 - Double($0) * 3600) }.reversed() as [Date]
        let use = TokenUse(hours: hours, tokens: ["one": hours.map { _ in 1_000_000 }])
        for language in Reader.Language.allCases {
            read(as: language)
            let summary = Summary(free: 40, groups: [ProviderGroup("one", free: 40)], overview: .sample(at: now))
            let model = TokenModel(Reading(value: use, fetchedAt: now), summary: Reading(value: summary, fetchedAt: now),
                                   provider: nil, at: now)
            // The chart in the default and in the smallest window. The space at its right shows what leaves it.
            for width in [759, 527] {
                let plot = HoursPlot(model: model).frame(width: CGFloat(width)).padding(.trailing, 60).background(.white)
                let renderer = ImageRenderer(content: plot)
                renderer.scale = 2
                let image = NSBitmapImageRep(cgImage: try XCTUnwrap(renderer.cgImage))
                // The lowest 12 points hold nothing but the dates: the bars and the 0 of the other axis end above them.
                let rows = (image.pixelsHigh - 24)..<image.pixelsHigh
                func dark(_ columns: Range<Int>) -> Bool {
                    columns.contains { x in
                        rows.contains { y in (image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB)?.redComponent ?? 1) < 0.7 }
                    }
                }
                XCTAssertTrue(dark(Int(TokenModel.axisWidth) * 2..<width * 2), "\(language) \(width): no date")
                XCTAssertFalse(dark(width * 2..<image.pixelsWide), "\(language) \(width): a date leaves the chart")
            }
        }
    }

    func testCardsRenderWithoutValuesAndWithManySubscriptions() throws {
        read(as: .en)
        for name in [DemoState.live, .big, .unpaired] {
            let store = sample(name)
            let first = store.summary.value?.groups.first?.provider
            let model = TokenModel(store.tokenUse, summary: store.summary, provider: name == .big ? first : nil)
            let histogram = HistogramModel(store.summary)
            for card in [AnyView(TokenCard(model: model, provider: .constant(name == .big ? first : nil))),
                         AnyView(HistogramCard(histogram: histogram))] {
                for width in [288.0, 527, 807] {
                    let renderer = ImageRenderer(content: card.frame(width: width))
                    renderer.scale = 1
                    let image = try XCTUnwrap(renderer.cgImage)
                    XCTAssertEqual(image.width, Int(width))
                    XCTAssertGreaterThan(image.height, 40)
                }
            }
        }
    }
}
