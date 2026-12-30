import SwiftUI

struct SubscriptionsPage: View {
    @ObservedObject var state: WindowState
    let model: SubscriptionsModel
    let providers: [String]

    private var choices: [(value: String?, title: String)] {
        [(nil, t(.providerAll))] + providers.map { ($0, Kinds.shared.name($0)) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(verbatim: WindowPage.subscriptions.title).pageTitle()
                Spacer()
                // A switch has room for three providers; the hub may name more.
                if choices.count <= 4 {
                    GlassSegment(label: t(.provider), options: choices, selection: $state.provider).frame(width: 310)
                } else {
                    GlassMenu(label: t(.provider), options: choices, selection: $state.provider).frame(width: 200)
                }
            }
            CourseCard(outlook: model.outlook, prepared: model.historyPrepared, expanded: $state.expanded)
            UsageCard(model: model)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 16) {
                    urgencies(fill: true).frame(minWidth: 350, maxWidth: .infinity)
                    histogram(fill: true).frame(minWidth: 320, maxWidth: .infinity)
                }
                .fixedSize(horizontal: false, vertical: true)  // both as high as the higher one
                VStack(spacing: 16) {
                    urgencies(fill: false)
                    histogram(fill: false)
                }
            }
        }
    }

    private func histogram(fill: Bool) -> some View {
        HistogramCard(histogram: model.histogram, usable: model.usable, fill: fill)
    }

    private func urgencies(fill: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                Text(verbatim: t(.urgencyTitle)).fontWeight(.semibold)
                if let about = model.urgencyAbout { InfoButton(topic: t(.urgencyTitle), text: about) }
            }
            ForEach(model.urgencies, id: \.id) { row in
                Divider()
                HStack(spacing: 8) {
                    Text(verbatim: urgencyName(row.id)).fontWeight(.medium).frame(width: 72, alignment: .leading)
                    Text(verbatim: row.threshold).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    Spacer(minLength: 0)
                    StatusIcon(status: row.status)
                    Text(verbatim: word(row.status))
                }.frame(minHeight: 20)
            }
            if let again = model.runsAgain {
                Text(verbatim: again).font(.system(size: 12)).foregroundStyle(Ink.sub)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .windowCard(fill: fill)
    }

    private func word(_ status: SubscriptionsModel.Status) -> String {
        switch status {
        case .running: return t(.urgencyRuns)
        case .paused: return t(.urgencyPaused)
        case .unknown: return t(.urgencyUnknown)
        }
    }
}
