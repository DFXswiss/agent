import SwiftUI

/// The head card of the page. The clock of the system redraws it once a minute while it is on the screen, so the times
/// left stay right and a release that has passed goes without a new read. That tick moves nothing.
struct HeadCard: View {
    let summary: Reading<Summary>

    var body: some View {
        TimelineView(.everyMinute) { context in
            HeadContent(model: HeadModel(summary, now: context.date))
        }
    }
}

/// Draws the end state until the page is there; then the parts move once from their start to that state.
struct HeadContent: View {
    let model: HeadModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @ViewLocal private var filled = true
    @ViewLocal private var entered = true
    @ViewLocal private var start: Task<Void, Never>? = nil
    @ViewLocal private var hovered: Int? = nil
    @FocusState private var focused: Int?

    private var focus: Int? { hovered ?? focused }
    private var pose: HeadPose { HeadPose(model, filled: filled, focus: focus) }
    private var cause: Motion.Cause { Motion.Cause(filled: filled, figure: model.figure, focus: focus) }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 32) {
                now
                next.frame(minWidth: 440, idealWidth: 440, maxWidth: .infinity)
            }
            VStack(spacing: 24) {
                now
                next
            }
        }
        .monospacedDigit()
        .pageCard()
        .onAppear { begin(from: nil, to: model.share) }
        .onChange(of: model.share) { old, new in begin(from: old, to: new) }
        .onDisappear { start?.cancel() }
    }

    private func begin(from old: Double?, to new: Double?) {
        switch Motion.start(from: old, to: new, reduceMotion: reduceMotion) {
        case .nothing: return
        case .atOnce:
            start?.cancel()
            filled = true
            entered = true
        case .moves:
            start?.cancel()
            var still = Transaction()
            still.disablesAnimations = true
            withTransaction(still) {
                if old == nil { filled = false }
                entered = false
            }
            start = Task { @MainActor in
                try? await Task.sleep(for: .seconds(Motion.wait))
                guard !Task.isCancelled else { return }
                filled = true
                entered = true
            }
        }
    }

    // MARK: What is free now

    private var now: some View {
        VStack(spacing: 4) {
            HeadRing(model: model, pose: pose, cause: cause, still: reduceMotion).padding(.bottom, 4)
            if let usable = model.usable { Text(verbatim: usable).foregroundStyle(Ink.sub) }
            if let asking = model.asking {
                Text(verbatim: asking).fontWeight(.semibold).foregroundStyle(Ink.badText)
            }
        }
        .font(.system(size: 12))
        .multilineTextAlignment(.center)
        .frame(width: 216)
    }

    // MARK: What becomes free next, and the providers

    private var next: some View {
        VStack(alignment: .leading, spacing: 24) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 16) {
                    Text(verbatim: t(.releases)).cardTitle()
                    Spacer(minLength: 0)
                    if model.message == nil {
                        Text(verbatim: t(.releasesCaption)).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    }
                }
                .frame(minHeight: 20)
                if let message = model.message {
                    Text(verbatim: message).foregroundStyle(Ink.sub).padding(.top, 12)
                } else {
                    rail
                }
            }
            tiles
        }
    }

    private var rail: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            ZStack(alignment: .topLeading) {
                line(Ink.line, width: width * CGFloat(pose.rail), in: width)
                line(Ink.blue, width: width * CGFloat(pose.fill), in: width)
                    .animation(moving(Motion.curve, Motion.rail), value: cause)
                HStack(spacing: 0) {
                    ForEach(model.releases.indices, id: \.self) { index in
                        column(index).frame(width: width / 5)
                    }
                }
            }
        }
        .frame(height: ReleaseView.height)
    }

    private func line(_ color: Color, width: CGFloat, in whole: CGFloat) -> some View {
        RoundedRectangle(cornerRadius: 1).fill(color).frame(width: width, height: 2)
            .offset(x: whole / 10, y: ReleaseView.railY - 1)
    }

    private func column(_ index: Int) -> some View {
        ReleaseView(release: model.releases[index], active: focus == index, lit: index < pose.lit, still: reduceMotion)
            .opacity(entered ? 1 : 0)
            .offset(y: entered ? 0 : CGFloat(Motion.distance))
            .animation(moving(Motion.curve, Motion.rise)?.delay(Motion.delay(index)), value: entered)
            .onHover { inside in
                if inside { hovered = index } else if hovered == index { hovered = nil }
            }
            .focusable()
            .focused($focused, equals: index)
            .focusEffectDisabled()
    }

    private var tiles: some View {
        let columns = max(1, min(2, model.tiles.count))
        return Grid(horizontalSpacing: 16, verticalSpacing: 16) {
            ForEach(Array(stride(from: 0, to: model.tiles.count, by: columns)), id: \.self) { first in
                GridRow {
                    ForEach(first..<min(first + columns, model.tiles.count), id: \.self) { index in tile(index) }
                }
            }
        }
    }

    private func tile(_ index: Int) -> some View {
        let provider = model.tiles[index]
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 16) {
                Text(verbatim: provider.name).fontWeight(.semibold).lineLimit(1)
                Spacer(minLength: 0)
                Text(verbatim: provider.free).font(.system(size: 18, weight: .semibold)).tracking(-0.18).fixedSize()
            }
            ShareBar(share: pose.bars[index], track: Ink.tileTrack)
                .animation(moving(Motion.curve, Motion.roll), value: cause)
                .accessibilityHidden(true)
            if let usable = provider.usable {
                Text(verbatim: usable).font(.system(size: 12)).foregroundStyle(Ink.sub)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Ink.background, in: RoundedRectangle(cornerRadius: 10))
        .accessibilityElement(children: .combine)
    }

    private func moving(_ curve: (Double, Double, Double, Double), _ duration: Double) -> Animation? {
        reduceMotion ? nil : .curve(curve, duration)
    }
}

extension Animation {
    static func curve(_ points: (Double, Double, Double, Double), _ duration: Double) -> Animation {
        .timingCurve(points.0, points.1, points.2, points.3, duration: duration)
    }
}

/// The ring with the share that is free now, and the light arc to the share after a release.
struct HeadRing: View {
    let model: HeadModel
    let pose: HeadPose
    let cause: Motion.Cause
    /// "Reduce motion": every state is there at once.
    let still: Bool

    private var spring: Animation? {
        still ? nil : .interpolatingSpring(stiffness: Motion.stiffness, damping: Motion.damping)
    }

    var body: some View {
        ZStack {
            arcs.frame(width: 166, height: 166)
            VStack(spacing: 2) {
                figure
                Text(verbatim: t(.freeNow)).font(.system(size: 13)).foregroundStyle(Ink.sub)
            }
        }
        .frame(width: 216, height: 216)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: model.label))
    }

    private var arcs: some View {
        let stroke = StrokeStyle(lineWidth: 16, lineCap: .round)
        let blue = LinearGradient(colors: [Ink.barTop, Ink.arcEnd], startPoint: .topTrailing, endPoint: .bottomLeading)
        return ZStack {
            Circle().stroke(Ink.sunken, lineWidth: 16)
            if model.share != nil {
                RingArc(share: pose.reach).stroke(Ink.reach, style: stroke).animation(spring, value: cause)
                RingArc(share: pose.arc).stroke(blue, style: stroke).animation(spring, value: cause)
                RingEnd(share: pose.arc).fill(.white).animation(spring, value: cause)
            }
        }
    }

    private var figure: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            ForEach(Array(model.figure.glyphs.enumerated()), id: \.element.place) { index, glyph in
                FigureWheel(glyph: glyph, row: pose.rows[index])
                    .animation(still ? nil : .curve(Motion.curve, Motion.roll), value: cause)
            }
            if model.share != nil {
                Text(verbatim: "%").font(.system(size: 22, weight: .semibold)).padding(.leading, 4)
            }
        }
        .foregroundStyle(model.offline ? Ink.sub : Ink.text)
        .fixedSize()
    }
}

/// One digit of the figure as a wheel, or a mark that stands still.
private struct FigureWheel: View {
    let glyph: Figure.Glyph
    let row: Int

    private func text(_ text: String) -> some View {
        Text(verbatim: text).font(.system(size: 40, weight: .semibold)).tracking(-1.2).monospacedDigit()
            .frame(height: 44)
    }

    var body: some View {
        if glyph.digit == nil {
            text(glyph.text)
        } else {
            VStack(spacing: 0) {
                ForEach(Figure.rows, id: \.self) { number in text(String(number)) }
            }
            .offset(y: -44 * CGFloat(row))
            .frame(height: 44, alignment: .top)
            .clipped()
        }
    }
}

/// An arc from the top of a circle, clockwise. A share is 0 to 100; a spring may pass its ends for a moment.
private struct RingArc: Shape {
    var share: Double
    var animatableData: Double {
        get { share }
        set { share = newValue }
    }

    func path(in rect: CGRect) -> Path {
        Path { path in
            path.addArc(center: CGPoint(x: rect.midX, y: rect.midY), radius: rect.width / 2, startAngle: .degrees(-90),
                        endAngle: .degrees(-90 + min(100, max(0.01, share)) * 3.6), clockwise: false)
        }
    }
}

/// The white dot at the end of the blue arc.
private struct RingEnd: Shape {
    var share: Double
    var animatableData: Double {
        get { share }
        set { share = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let angle = CGFloat((min(100, max(0.01, share)) * 3.6 - 90) * .pi / 180)
        let x = rect.midX + rect.width / 2 * cos(angle)
        let y = rect.midY + rect.width / 2 * sin(angle)
        return Path(ellipseIn: CGRect(x: x - 4, y: y - 4, width: 8, height: 8))
    }
}

/// One release: when, in how long, its dot on the rail and what it adds. The day of another day stands in the space
/// above the time, so every column has the same height.
private struct ReleaseView: View {
    static let height: CGFloat = 108
    static let railY: CGFloat = 66

    let release: HeadModel.ReleaseColumn
    let active: Bool
    let lit: Bool
    let still: Bool

    var body: some View {
        VStack(spacing: 0) {
            Text(verbatim: release.day ?? "").font(.system(size: 12)).foregroundStyle(Ink.sub).frame(height: 16)
            Text(verbatim: release.time).font(.system(size: 15, weight: .semibold)).frame(height: 20)
            Text(verbatim: release.remaining).font(.system(size: 12)).foregroundStyle(Ink.sub).frame(height: 16)
            dot.padding(.vertical, 8)
            Text(verbatim: release.gain).font(.system(size: 15, weight: .semibold)).foregroundStyle(Ink.goodText)
                .frame(height: 20)
        }
        .lineLimit(1)
        .minimumScaleFactor(0.75)
        .padding(.horizontal, 2)
        .padding(.bottom, 8)
        .frame(maxWidth: .infinity)
        .background {
            RoundedRectangle(cornerRadius: 10).fill(active ? Ink.background : .clear)
                .padding(.top, release.day == nil ? 12 : 0)
                .animation(still ? nil : .easeInOut(duration: Motion.background), value: active)
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: release.spoken))
    }

    private var dot: some View {
        Circle().fill(lit ? Ink.blue : .white)
            .overlay(Circle().strokeBorder(lit ? Ink.blue : Ink.dot, lineWidth: 2))
            .animation(still ? nil : .easeInOut(duration: Motion.background), value: lit)
            .frame(width: 12, height: 12)
            .scaleEffect(active ? CGFloat(Motion.dotScale) : 1)
            .animation(still ? nil : .curve(Motion.dotCurve, Motion.dot), value: active)
    }
}
