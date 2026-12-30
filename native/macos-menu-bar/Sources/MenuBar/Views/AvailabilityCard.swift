import SwiftUI

/// The card "Model availability". Its clock ticks every minute, so a release that has passed goes without a new read.
struct AvailabilityCard: View {
    let summary: Reading<Summary>

    var body: some View {
        TimelineView(.everyMinute) { context in
            AvailabilityContent(model: AvailabilityModel(summary, now: context.date))
        }
    }
}

struct AvailabilityContent: View {
    let model: AvailabilityModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .firstTextBaseline, spacing: 16) {
                Text(verbatim: t(.availability)).sectionTitle()
                Spacer(minLength: 0)
                Text(verbatim: model.readAt).font(.system(size: 12)).foregroundStyle(Ink.sub).fixedSize()
            }
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 24) {
                    figures.frame(minWidth: 170, idealWidth: 170, maxWidth: .infinity, alignment: .leading)
                    releases.fixedSize(horizontal: true, vertical: false)
                }
                VStack(alignment: .leading, spacing: 16) {
                    figures
                    releases
                }
            }
            if let section = model.section { totals(section) }
        }
        .monospacedDigit()
        .windowCard()
    }

    // MARK: What is free now

    private var figures: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(verbatim: model.free).font(.system(size: 32, weight: .bold)).tracking(-0.6)
                .foregroundStyle(model.offline ? Ink.sub : Ink.text)
                .fixedSize()
                .accessibilityLabel(Text(verbatim: model.label))
            if let share = model.share {
                ShareBar(share: share, color: Ink.bar(.head(share))).frame(maxWidth: 280).accessibilityHidden(true)
            }
            if let usable = model.usable {
                Text(verbatim: usable).foregroundStyle(Ink.sub).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: What becomes free next

    private var releases: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(verbatim: t(.releases)).fontWeight(.semibold)
            if let message = model.message {
                Text(verbatim: message).font(.system(size: 12)).foregroundStyle(Ink.sub)
            } else {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
                    ForEach(Array(model.releases.enumerated()), id: \.offset) { _, row in release(row) }
                }
                .font(.system(size: 12))
                Text(verbatim: t(.releasesCaption)).font(.system(size: 12)).foregroundStyle(Ink.sub)
            }
        }
    }

    private func release(_ row: AvailabilityModel.ReleaseRow) -> some View {
        GridRow {
            Text(verbatim: row.time)
            Text(verbatim: row.remaining).foregroundStyle(Ink.sub)
            Text(verbatim: row.gain).foregroundStyle(Ink.goodText).gridColumnAlignment(.trailing)
                .accessibilityLabel(Text(verbatim: row.spokenGain))
            Text(verbatim: row.free).fontWeight(.semibold).gridColumnAlignment(.trailing)
        }
    }

    // MARK: The totals

    private func totals(_ section: AvailabilityModel.Total) -> some View {
        VStack(spacing: 0) {
            line(section)
            ForEach(model.providers, id: \.id) { provider in
                Divider().padding(.leading, 16)
                line(provider).padding(.leading, 16)
            }
        }
        .padding(.horizontal, 16)
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Ink.line))
    }

    private func line(_ total: AvailabilityModel.Total) -> some View {
        HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: total.name).fontWeight(.semibold)
                facts(total).font(.system(size: 12)).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let share = total.share {
                ShareBar(share: share, color: Ink.bar(.total(share)), height: 6).frame(width: 100)
                    .accessibilityHidden(true)
            }
            Text(verbatim: total.free).fontWeight(.semibold).fixedSize().frame(minWidth: 116, alignment: .trailing)
        }
        .padding(.vertical, 8)
        .accessibilityElement(children: .combine)
    }

    /// One text, so the facts wrap like a sentence.
    private func facts(_ total: AvailabilityModel.Total) -> Text {
        func part(_ words: String, _ color: Color) -> Text { Text(verbatim: words).foregroundColor(color) }
        var text: Text = part(total.total, Ink.sub)
        if let usable = total.usable {
            text = text + part("  " + usable, total.usedUp ? Ink.badText : Ink.goodText).fontWeight(.semibold)
        }
        for warning in total.warnings {
            text = text + part("  " + warning, Ink.badText).fontWeight(.semibold)
        }
        if let release = total.release {
            text = text + part("  " + release, total.usedUp ? Ink.badText : Ink.sub)
        }
        return text
    }
}
