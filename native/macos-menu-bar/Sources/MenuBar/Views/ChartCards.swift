import Charts
import SwiftUI

/// What a chart says of the time under the pointer.
private struct ChartTip: View {
    let time: String
    let lines: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: time)
            ForEach(lines, id: \.self) { line in Text(verbatim: line) }
        }
        .font(.system(size: 12)).padding(8).foregroundStyle(.white)
        .background(Ink.tip, in: RoundedRectangle(cornerRadius: 8))
        .fixedSize()
        .allowsHitTesting(false)
    }
}

/// Follows the pointer over the plot of a chart.
private struct ChartPointer: View {
    let proxy: ChartProxy
    let plot: CGRect
    @Binding var time: Date?

    var body: some View {
        Rectangle().fill(.clear).contentShape(Rectangle())
            .onContinuousHover { phase in
                switch phase {
                case .active(let location):
                    time = plot.contains(location) ? proxy.value(atX: location.x - plot.minX, as: Date.self) : nil
                case .ended: time = nil
                }
            }
    }
}

/// The card "Token use per hour". Its switch changes the bars and the line below the title.
struct TokenCard: View {
    let model: TokenModel
    @Binding var provider: String?

    private var choices: [(value: String?, title: String)] {
        [(nil, t(.providerAll))] + model.providers.map { ($0, Kinds.shared.name($0)) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 16) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: t(.usageTitle)).cardTitle()
                    quiet(model.line)
                }
                Spacer(minLength: 0)
                filter
            }
            if !model.hours.isEmpty {
                HoursPlot(model: model).padding(.top, 16)
                if model.shown.count > 1 { legend.padding(.top, 8) }
            }
            if let note = model.note { quiet(note).padding(.top, 8) }
        }
        .monospacedDigit()
        .pageCard()
    }

    private func quiet(_ text: String) -> some View {
        Text(verbatim: text).font(.system(size: 12)).foregroundStyle(Ink.sub).fixedSize(horizontal: false, vertical: true)
    }

    // A switch has room for three providers; the hub may name more.
    @ViewBuilder private var filter: some View {
        if choices.count <= 4 {
            GlassSegment(label: t(.provider), options: choices, selection: $provider)
                .frame(width: 88 * CGFloat(choices.count))
        } else {
            GlassMenu(label: t(.provider), options: choices, selection: $provider).frame(width: 200)
        }
    }

    private var legend: some View {
        HStack(spacing: 16) {
            ForEach(model.shown, id: \.self) { provider in
                HStack(spacing: 6) {
                    RoundedRectangle(cornerRadius: 3).fill(HoursPlot.color(provider, of: model.providers))
                        .frame(width: 10, height: 10)
                    quiet(Kinds.shared.name(provider))
                }
            }
        }
    }
}

/// The tokens of every hour, a part per provider.
struct HoursPlot: View {
    let model: TokenModel
    @ViewLocal private var hover: Date? = nil

    static func color(_ provider: String, of providers: [String]) -> Color {
        Ink.parts[(providers.firstIndex(of: provider) ?? 0) % Ink.parts.count]
    }

    var body: some View {
        GeometryReader { geometry in chart(width: geometry.size.width) }.frame(height: 176)
    }

    // The names of the marks stay on no axis; they only tell the marks of the chart apart.
    private func chart(width: CGFloat) -> some View {
        let labels = model.dateLabels(width: Double(width))
        return Chart {
            ForEach(Array(model.hours.enumerated()), id: \.offset) { _, part in
                BarMark(x: .value("time", part.hour, unit: .hour), y: .value("tokens", part.tokens), width: .ratio(0.7))
                    .foregroundStyle(Self.color(part.provider, of: model.providers))
            }
        }
        .chartXScale(domain: model.start...model.end)
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { value in
                AxisGridLine().foregroundStyle(Ink.chartGrid)
                if let number = value.as(Double.self) {
                    AxisValueLabel { amount(Format.compact(number)) }
                }
            }
        }
        .chartXAxis {
            AxisMarks(values: labels.map(\.center)) { value in
                if let date = value.as(Date.self), let label = TokenModel.label(at: date, of: labels) {
                    // Whatever the anchor, the label begins at its time: moved back by half its width it stands centred.
                    AxisValueLabel(anchor: .top, collisionResolution: .disabled) {
                        axis(label.text).frame(width: CGFloat(TokenModel.labelWidth))
                            .offset(x: -CGFloat(TokenModel.labelWidth) / 2)
                    }
                }
            }
        }
        .chartOverlay { proxy in
            GeometryReader { geometry in
                if let anchor = proxy.plotFrame { pointer(proxy, plot: geometry[anchor]) }
            }
        }
        .accessibilityLabel(Text(verbatim: t(.usageTitle)))
        .accessibilityValue(Text(verbatim: model.line))
    }

    private func axis(_ text: String) -> some View {
        Text(verbatim: text).font(.system(size: 11)).foregroundStyle(Ink.sub).lineLimit(1)
    }

    private func amount(_ text: String) -> some View {
        axis(text).minimumScaleFactor(0.7).frame(width: CGFloat(TokenModel.axisWidth) - 4, alignment: .trailing)
    }

    @ViewBuilder private func pointer(_ proxy: ChartProxy, plot: CGRect) -> some View {
        ChartPointer(proxy: proxy, plot: plot, time: $hover)
        if let hover, let use = model.use(at: hover), let x = proxy.position(forX: use.hour) {
            ChartTip(time: use.time, lines: use.lines)
                .position(x: plot.minX + x + (x > plot.width / 2 ? -112 : 112), y: 40)
        }
    }
}

/// The card "Subscriptions by free share".
struct HistogramCard: View {
    let histogram: HistogramModel
    var fill = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(verbatim: t(.histogramTitle)).cardTitle()
            if let counts = histogram.columns { chart(counts) }
            if let message = histogram.message {
                Text(verbatim: message).foregroundStyle(Ink.sub).fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 12)
            }
        }
        .monospacedDigit()
        .pageCard(fill: fill)
    }

    @ViewBuilder private func chart(_ counts: [Int]) -> some View {
        // Beside a higher card the bars grow with it, so the card has no empty half.
        GeometryReader { area in columns(counts, height: area.size.height - 20) }
            .frame(minHeight: 128, maxHeight: fill ? .infinity : 128)
            .padding(.top, 16)
        HStack(spacing: 4) {
            Text(verbatim: t(.free, ["p": Format.percent(0)])).fixedSize()
            Spacer(minLength: 0)
            Text(verbatim: t(.free, ["p": Format.percent(100)])).fixedSize()
        }.font(.system(size: 12)).foregroundStyle(Ink.sub).padding(.top, 6)
    }

    private func columns(_ counts: [Int], height: CGFloat) -> some View {
        let peak = CGFloat(max(1, counts.max() ?? 0))
        return HStack(alignment: .bottom, spacing: 4) {
            ForEach(counts.indices, id: \.self) { index in
                column(index, counts[index], height: max(2, height * CGFloat(counts[index]) / peak))
            }
        }
    }

    private func column(_ index: Int, _ count: Int, height: CGFloat) -> some View {
        VStack(spacing: 2) {
            if count > 0 {
                Text(verbatim: Format.count(count)).font(.system(size: 12)).lineLimit(1).minimumScaleFactor(0.7)
                UnevenRoundedRectangle(topLeadingRadius: 4, topTrailingRadius: 4)
                    .fill(Ink.series).frame(height: height)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: t(.histogramRange, [
            "from": Format.wholePercent(Double(index * 10)), "to": Format.wholePercent(Double(index * 10 + 10)),
        ])))
        .accessibilityValue(Text(verbatim: Format.count(count)))
    }
}
