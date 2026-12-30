import SwiftUI

/// The page "My subscriptions", built after `/subscriptions` of the web client: the card "Model availability", then the
/// course and the token use on one time axis.
struct SubscriptionsPage: View {
    @ObservedObject var state: WindowState
    let summary: Reading<Summary>
    let model: SubscriptionsModel
    let people: PeopleModel

    private var choices: [(value: String?, title: String)] {
        [(nil, t(.providerAll))] + model.providers.map { ($0, Kinds.shared.name($0)) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(verbatim: WindowPage.subscriptions.title).pageTitle()
            AvailabilityCard(summary: summary)
            HStack(spacing: 16) {
                Text(verbatim: t(.charts)).sectionTitle()
                Spacer(minLength: 0)
                filter
            }
            .padding(.top, 8)
            CourseCard(outlook: model.outlook, prepared: model.historyPrepared, expanded: $state.expanded)
            UsageCard(model: model)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 16) {
                    peopleCard(fill: true).frame(minWidth: 440, idealWidth: 440, maxWidth: .infinity)
                    histogram(fill: true).frame(width: 300)
                }
                .fixedSize(horizontal: false, vertical: true)  // both as high as the higher one
                VStack(spacing: 16) {
                    peopleCard(fill: false)
                    histogram(fill: false)
                }
            }
        }
    }

    // A switch has room for three providers; the hub may name more.
    @ViewBuilder private var filter: some View {
        if choices.count <= 4 {
            GlassSegment(label: t(.provider), options: choices, selection: $state.provider).frame(width: 310)
        } else {
            GlassMenu(label: t(.provider), options: choices, selection: $state.provider).frame(width: 200)
        }
    }

    private func histogram(fill: Bool) -> some View {
        HistogramCard(histogram: model.histogram, usable: model.usable, fill: fill)
    }

    private func peopleCard(fill: Bool) -> some View {
        PeopleCard(model: people, period: $state.usagePeriod, fill: fill) { state.showPeople(force: true) }
    }
}
