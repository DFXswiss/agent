import Charts
import SwiftUI

private extension View {
    func chartCard(fill: Bool = false) -> some View {
        font(.system(size: 14)).monospacedDigit().foregroundStyle(Ink.text).windowCard(fill: fill)
    }
}

/// A label of a vertical axis. Its width is the same in both charts, so their hours stand under each other.
private struct AxisLabel: View {
    let text: String

    var body: some View {
        Text(verbatim: text).lineLimit(1).minimumScaleFactor(0.7).frame(width: 40, alignment: .trailing)
    }
}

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

private struct CardTitle: View {
    let title: String
    let about: String
    var figure: String?

    var body: some View {
        HStack(spacing: 4) {
            Text(verbatim: title)
            InfoButton(topic: title, text: about)
            Spacer()
            if let figure { Text(verbatim: figure) }
        }.fontWeight(.semibold)
    }
}

struct CourseCard: View {
    let outlook: Outlook
    var prepared = true
    @Binding var expanded: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            CardTitle(title: t(.historyTitle), about: t(.outlookAbout))
            if let missing = outlook.missing {
                Text(verbatim: missing).foregroundStyle(Ink.sub)
            } else {
                CoursePlot(outlook: outlook)
                sentences
                DisclosureGroup(isExpanded: $expanded) { table } label: { Text(verbatim: t(.table)) }
                    .font(.system(size: 12)).tint(Ink.blue)
            }
        }.chartCard()
    }

    private var sentences: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let verdict = outlook.verdict {
                (Text(verbatim: verdict).bold() + Text(verbatim: outlook.warning.map { " " + $0 } ?? ""))
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach([outlook.note, prepared ? nil : t(.historyUnprepared)].compactMap { $0 }, id: \.self) { note in
                Text(verbatim: note).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var table: some View {
        Grid(alignment: .leading, horizontalSpacing: 20, verticalSpacing: 8) {
            ForEach(Array(outlook.tableRows.enumerated()), id: \.offset) { index, row in
                if index > 0 { Divider() }
                GridRow {
                    ForEach(row.indices, id: \.self) { column in Text(verbatim: row[column]) }
                }.foregroundStyle(index == 0 ? Ink.sub : Ink.text)
            }
        }.padding(.top, 8)
    }
}

private struct CoursePlot: View {
    let outlook: Outlook
    @ViewLocal private var hover: Date?

    private var tip: (date: Date, text: String)? {
        guard let hover else { return nil }
        func distance(_ date: Date) -> TimeInterval { abs(date.timeIntervalSince(hover)) }
        if hover > outlook.now {
            guard let point = outlook.ranges.min(by: { distance($0.date) < distance($1.date) }) else { return nil }
            return (point.date, t(.outlookProbably, ["range": point.text]))
        }
        guard let point = outlook.visible.min(by: { distance($0.date) < distance($1.date) }),
              distance(point.date) <= 3600 else { return nil }
        return (point.date, t(.free, ["p": Format.percent(point.free)]))
    }

    var body: some View {
        GeometryReader { geometry in chart(width: geometry.size.width) }.frame(height: 240)
    }

    // The names of the marks stay on no axis; they only tell the marks of the chart apart.
    private func chart(width: CGFloat) -> some View {
        Chart {
            ForEach(outlook.visible, id: \.date) { point in
                LineMark(x: .value("time", point.date), y: .value("free", point.free),
                         series: .value("segment", point.segment))
                    .foregroundStyle(Ink.series)
                    .lineStyle(StrokeStyle(lineWidth: 2))
            }
            ForEach(outlook.ranges, id: \.date) { point in
                AreaMark(x: .value("time", point.date), yStart: .value("from", point.lower),
                         yEnd: .value("to", point.upper))
                    .foregroundStyle(Ink.series.opacity(0.16))
            }
            if let low = outlook.low {
                RuleMark(y: .value("threshold", low))
                    .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Ink.sub)
            }
            RuleMark(x: .value("time", outlook.now)).foregroundStyle(Ink.chartNow)
                .lineStyle(StrokeStyle(lineWidth: 1))
                .annotation(position: .top) {
                    Text(verbatim: t(.now)).font(.caption).foregroundStyle(Ink.sub)
                }
            if let current = outlook.current {
                PointMark(x: .value("time", outlook.now), y: .value("free", current))
                    .symbolSize(22).foregroundStyle(Ink.series)
            }
            if let tip { RuleMark(x: .value("time", tip.date)).foregroundStyle(Ink.sub) }
        }
        .chartXScale(domain: outlook.start...outlook.end)
        .chartYScale(domain: 0.0...100.0)
        .chartYAxis {
            AxisMarks(position: .leading, values: [0.0, 50, 100]) { value in
                AxisGridLine().foregroundStyle(Ink.chartGrid)
                if let number = value.as(Double.self) {
                    AxisValueLabel { AxisLabel(text: Format.percent(number)) }
                }
            }
            if let low = outlook.low, low > 0, low < 100, low != 50 {
                AxisMarks(position: .leading, values: [low]) { _ in
                    AxisValueLabel { AxisLabel(text: Format.percent(low)) }
                }
            }
        }
        .chartXAxis {
            AxisMarks(values: outlook.dateLabels(width: width)) { value in
                if let date = value.as(Date.self) {
                    AxisValueLabel { Text(verbatim: Format.day(date)) }
                }
            }
        }
        .chartOverlay { proxy in
            GeometryReader { geometry in
                if let anchor = proxy.plotFrame { pointer(proxy, plot: geometry[anchor]) }
            }
        }
        .accessibilityLabel(Text(verbatim: t(.historyTitle)))
        .accessibilityValue(Text(verbatim: outlook.verdict ?? outlook.headline ?? ""))
    }

    @ViewBuilder private func pointer(_ proxy: ChartProxy, plot: CGRect) -> some View {
        ChartPointer(proxy: proxy, plot: plot, time: $hover)
        if let tip, let x = proxy.position(forX: tip.date) {
            ChartTip(time: Format.dayClock(tip.date, now: outlook.now), lines: [tip.text])
                .position(x: plot.minX + x + (x > plot.width / 2 ? -112 : 112), y: 36)
        }
    }
}

struct UsageCard: View {
    let model: SubscriptionsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            CardTitle(title: t(.usageTitle), about: t(.usageAbout), figure: model.average)
            if !model.hours.isEmpty {
                HoursPlot(model: model)
                if model.shown.count > 1 { legend }
            }
            Text(verbatim: model.usageText).foregroundStyle(Ink.sub)
                .fixedSize(horizontal: false, vertical: true)
        }.chartCard()
    }

    private var legend: some View {
        HStack(spacing: 16) {
            ForEach(model.shown, id: \.self) { provider in
                HStack(spacing: 6) {
                    RoundedRectangle(cornerRadius: 2).fill(HoursPlot.color(provider, of: model.providers))
                        .frame(width: 10, height: 10)
                    Text(verbatim: Kinds.shared.name(provider)).font(.system(size: 12)).foregroundStyle(Ink.sub)
                }
            }
        }
    }
}

/// The tokens of every hour, a part per provider, on the time axis of the course above it.
private struct HoursPlot: View {
    let model: SubscriptionsModel
    @ViewLocal private var hover: Date?

    static func color(_ provider: String, of providers: [String]) -> Color {
        Ink.parts[(providers.firstIndex(of: provider) ?? 0) % Ink.parts.count]
    }

    var body: some View {
        GeometryReader { geometry in chart(width: geometry.size.width) }.frame(height: 160)
    }

    private func chart(width: CGFloat) -> some View {
        Chart {
            ForEach(Array(model.hours.enumerated()), id: \.offset) { _, part in
                BarMark(x: .value("time", part.hour, unit: .hour), y: .value("tokens", part.tokens))
                    .foregroundStyle(Self.color(part.provider, of: model.providers))
            }
            RuleMark(x: .value("time", model.outlook.now)).foregroundStyle(Ink.chartNow)
                .lineStyle(StrokeStyle(lineWidth: 1))
        }
        .chartXScale(domain: model.outlook.start...model.outlook.end)
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { value in
                AxisGridLine().foregroundStyle(Ink.chartGrid)
                if let number = value.as(Double.self) {
                    AxisValueLabel { AxisLabel(text: Format.compact(number)) }
                }
            }
        }
        .chartXAxis {
            AxisMarks(values: model.outlook.dateLabels(width: width)) { value in
                if let date = value.as(Date.self) {
                    AxisValueLabel { Text(verbatim: Format.day(date)) }
                }
            }
        }
        .chartOverlay { proxy in
            GeometryReader { geometry in
                if let anchor = proxy.plotFrame { pointer(proxy, plot: geometry[anchor]) }
            }
        }
        .accessibilityLabel(Text(verbatim: t(.usageTitle)))
        .accessibilityValue(Text(verbatim: model.usageText))
    }

    @ViewBuilder private func pointer(_ proxy: ChartProxy, plot: CGRect) -> some View {
        ChartPointer(proxy: proxy, plot: plot, time: $hover)
        if let hover, let use = model.use(at: hover), let x = proxy.position(forX: use.hour) {
            ChartTip(time: Format.dayClock(use.hour, now: model.outlook.now), lines: use.lines)
                .position(x: plot.minX + x + (x > plot.width / 2 ? -112 : 112), y: 40)
        }
    }
}

struct HistogramCard: View {
    let histogram: Histogram
    let usable: String?
    var fill = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            CardTitle(title: t(.histogramTitle), about: t(.histogramAbout)).padding(.bottom, 16)
            // Beside a higher card the bars grow with it, so the card has no empty half.
            GeometryReader { area in columns(height: area.size.height - 24) }
                .frame(minHeight: 112, maxHeight: fill ? .infinity : 112)
            Divider()
            HStack(alignment: .top, spacing: 4) {
                Text(verbatim: t(.free, ["p": Format.percent(0)])).fixedSize()
                Spacer(minLength: 0)
                if let usable { Text(verbatim: usable).multilineTextAlignment(.center) }
                Spacer(minLength: 0)
                Text(verbatim: t(.free, ["p": Format.percent(100)])).fixedSize()
            }.font(.system(size: 12)).foregroundStyle(Ink.sub).padding(.top, 8)
        }.chartCard(fill: fill)
    }

    private func columns(height: CGFloat) -> some View {
        let peak = CGFloat(max(1, histogram.columns.max() ?? 0))
        return HStack(alignment: .bottom, spacing: 2) {
            ForEach(histogram.columns.indices, id: \.self) { index in
                column(index, height: max(2, height * CGFloat(histogram.columns[index]) / peak))
            }
        }
    }

    private func column(_ index: Int, height: CGFloat) -> some View {
        let count = histogram.columns[index]
        return VStack(spacing: 2) {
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
