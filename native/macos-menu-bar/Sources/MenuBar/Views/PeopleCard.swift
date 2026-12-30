import SwiftUI

/// The card "Who used how much": a row per person in the order of the hub.
struct PeopleCard: View {
    let model: PeopleModel
    @Binding var period: UsagePeriod
    var fill = false
    let reload: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 8) {
                Text(verbatim: t(.peopleTitle)).fontWeight(.semibold).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                GlassSegment(label: t(.period), options: UsagePeriod.allCases.map { ($0, $0.label) }, selection: $period)
                    .frame(width: 230)
            }
            if let message = model.message { status(message) }
            if !model.rows.isEmpty {
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 10) {
                    ForEach(model.rows, id: \.id) { row in person(row) }
                }
            }
            if let title = model.showAll {
                Button { if let url = model.url { NSWorkspace.shared.open(url) } } label: { Text(verbatim: title) }
                    .buttonStyle(.link)
            }
        }
        .monospacedDigit()
        .windowCard(fill: fill)
    }

    private func status(_ message: String) -> some View {
        HStack(spacing: 12) {
            Text(verbatim: message).foregroundStyle(Ink.sub).fixedSize(horizontal: false, vertical: true)
            if model.retry {
                Button(action: reload) { Text(verbatim: t(.reload)).fixedSize() }.buttonStyle(GlassButtonStyle())
            }
        }
    }

    // Only the name is cut off, never a figure; the whole name stands in its tooltip.
    private func person(_ row: PeopleModel.Row) -> some View {
        GridRow {
            Text(verbatim: row.name).fontWeight(.medium).lineLimit(1).truncationMode(.tail)
                .frame(minWidth: 60, idealWidth: 130, maxWidth: 130, alignment: .leading)
                .help(Text(verbatim: row.name))
            ShareBar(share: row.share).frame(minWidth: 32, maxWidth: .infinity)
                .accessibilityElement()
                .accessibilityLabel(Text(verbatim: row.barLabel))
                .accessibilityValue(Text(verbatim: row.percent))
            Text(verbatim: row.percent).font(.system(size: 12)).foregroundStyle(Ink.sub)
                .fixedSize().gridColumnAlignment(.trailing).accessibilityHidden(true)
            Text(verbatim: row.tokens).fontWeight(.semibold).fixedSize().gridColumnAlignment(.trailing)
            Text(verbatim: row.sessions).font(.system(size: 12)).foregroundStyle(Ink.sub)
                .fixedSize().gridColumnAlignment(.trailing)
        }
    }
}
