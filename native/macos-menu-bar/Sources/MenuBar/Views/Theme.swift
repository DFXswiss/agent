import SwiftUI

extension Color {
    init(hex: UInt32, opacity: Double = 1) {
        self.init(.sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255, opacity: opacity)
    }
}

/// The colours of the web client's light theme by their token names (`web/theme/tokens.ts`).
enum Ink {
    static let text = Color(hex: 0x0B1426)
    static let sub = Color(hex: 0x566174)
    static let surface = Color.white
    static let background = Color(hex: 0xF6F8FC)
    static let sunken = Color(hex: 0xEEF3FA)
    static let line = Color(hex: 0xDDE5F0)
    static let blue = Color(hex: 0x1E6EF7)
    static let accentText = Color(hex: 0x0B57CF)
    static let series = Color(hex: 0x1D4ED8)
    /// The series of a chart with a part per provider, in the order of the hub.
    static let parts = [series, Color(hex: 0xB45309), Color(hex: 0x047857), Color(hex: 0x7C3AED)]
    static let chartGrid = Color(hex: 0x000000, opacity: 0.07)
    static let urgent = Color(hex: 0xDC2626)
    static let success = Color(hex: 0x15803D)
    static let warning = Color(hex: 0xD97706)
    static let tip = Color(hex: 0x0B1426)
    static let goodText = Color(hex: 0x166534)
    static let badText = Color(hex: 0x991B1B)

    // The approved design of the page "My subscriptions" adds these.
    /// The upper end of a bar and the first colour of the ring.
    static let barTop = Color(hex: 0x4B8DFB)
    static let arcEnd = Color(hex: 0x175FDB)
    /// The arc to the share after a release.
    static let reach = Color(hex: 0xA9C9FD)
    static let dot = Color(hex: 0xA9B8CC)
    static let tileTrack = Color(hex: 0xE3EAF4)
}

/// A share of 0 to 100 as a bar.
struct ShareBar: View {
    let share: Double
    var track = Ink.sunken

    var body: some View {
        GeometryReader { proxy in
            let part = CGFloat(min(100, max(0, share))) / 100
            Capsule().fill(track)
            // As on the web, a share above zero never looks like none.
            Capsule().fill(LinearGradient(colors: [Ink.barTop, Ink.blue], startPoint: .top, endPoint: .bottom))
                .frame(width: share > 0 ? max(2, proxy.size.width * part) : 0)
        }
        .frame(height: 8)
        .clipShape(Capsule())
    }
}

extension View {
    func raisedSurface() -> some View {
        shadow(color: Ink.text.opacity(0.06), radius: 0.5, y: 1)
            .shadow(color: Ink.text.opacity(0.06), radius: 4, y: 3)
    }

    func pageTitle() -> some View {
        font(.system(size: 24, weight: .semibold)).tracking(-0.24).frame(height: 32)
    }

    /// The title of a card of the page "My subscriptions".
    func cardTitle() -> some View {
        font(.system(size: 15, weight: .semibold))
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }

    /// A card of the window.
    func windowCard() -> some View { card(padding: 16, fill: false) }

    /// A card of the page "My subscriptions"; with `fill` it takes the height it is given.
    func pageCard(fill: Bool = false) -> some View { card(padding: 24, fill: fill) }

    private func card(padding: CGFloat, fill: Bool) -> some View {
        self.padding(padding)
            .frame(maxWidth: .infinity, maxHeight: fill ? .infinity : nil, alignment: .topLeading)
            .background(Ink.surface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Ink.line))
            .raisedSurface()
    }
}

struct CountBadge: View {
    let text: String
    let offline: Bool
    var size: CGFloat = 20

    var body: some View {
        Text(verbatim: text).font(.system(size: size == 20 ? 12 : 11, weight: .semibold)).monospacedDigit()
            .foregroundStyle(.white).padding(.horizontal, size == 20 ? 6 : 4)
            .frame(minWidth: size, minHeight: size)
            .background(offline ? Ink.sub : Ink.urgent, in: Capsule())
    }
}

/// The logo of the platform, the shapes of `web/src/assets/dfx-logo.svg`.
struct Logo: View {
    let size: CGFloat

    var body: some View {
        Canvas { context, canvas in
            let scale = size / 208.3
            context.translateBy(x: canvas.width / 2, y: canvas.height / 2)
            context.scaleBy(x: scale, y: scale)
            context.translateBy(x: -113.8, y: -85)
            var path = Path()
            path.move(to: CGPoint(x: 61.5, y: 0))
            path.addLine(to: CGPoint(x: 124.2, y: 0))
            path.addCurve(to: CGPoint(x: 208.3, y: 84),
                          control1: CGPoint(x: 170.6, y: 0), control2: CGPoint(x: 208.3, y: 36.5))
            path.addCurve(to: CGPoint(x: 122.3, y: 170),
                          control1: CGPoint(x: 208.3, y: 131.5), control2: CGPoint(x: 169.8, y: 170))
            path.addLine(to: CGPoint(x: 61.5, y: 170))
            path.addLine(to: CGPoint(x: 61.5, y: 135.5))
            path.addLine(to: CGPoint(x: 114, y: 135.5))
            path.addCurve(to: CGPoint(x: 164.5, y: 85),
                          control1: CGPoint(x: 141.8, y: 135.5), control2: CGPoint(x: 164.5, y: 112.8))
            path.addCurve(to: CGPoint(x: 114, y: 34.5),
                          control1: CGPoint(x: 164.5, y: 57.2), control2: CGPoint(x: 141.8, y: 34.5))
            path.addLine(to: CGPoint(x: 61.5, y: 34.5))
            path.closeSubpath()
            context.fill(path, with: .color(Ink.text))
            let accent = Color(hex: 0xF5516C)
            context.fill(Path(ellipseIn: CGRect(x: 43.4, y: 40.6, width: 85.6, height: 85.6)),
                         with: .linearGradient(Gradient(stops: [
                            .init(color: accent, location: 0.04),
                            .init(color: Color(hex: 0x853B57), location: 0.31),
                            .init(color: Color(hex: 0x2D2B47), location: 0.61),
                         ]), startPoint: CGPoint(x: 122, y: 65), endPoint: CGPoint(x: 46, y: 104)))
            context.fill(Path(ellipseIn: CGRect(x: 0, y: 37.9, width: 94.2, height: 94.2)),
                         with: .linearGradient(Gradient(stops: [
                            .init(color: accent, location: 0.2),
                            .init(color: Color(hex: 0x6B3753), location: 1),
                         ]), startPoint: CGPoint(x: 76, y: 51), endPoint: CGPoint(x: 15, y: 123)))
        }
        .frame(width: size * 1.1, height: size)
        .accessibilityHidden(true)
    }
}
