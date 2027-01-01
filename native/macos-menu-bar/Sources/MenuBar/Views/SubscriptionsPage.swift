import SwiftUI

/// The page "My subscriptions": what is free now and next, the tokens per hour, who used them and how the subscriptions
/// are spread over the scale.
struct SubscriptionsPage: View {
    @ObservedObject var state: WindowState
    let summary: Reading<Summary>
    let model: SubscriptionsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(verbatim: WindowPage.subscriptions.title).pageTitle()
            HeadCard(summary: summary)
            TokenCard(model: model.tokens, provider: $state.provider)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 16) {
                    people(fill: true).frame(minWidth: 440, idealWidth: 440, maxWidth: .infinity)
                    HistogramCard(histogram: model.histogram, fill: true).frame(width: 288)
                }
                .fixedSize(horizontal: false, vertical: true)  // both as high as the higher one
                VStack(spacing: 16) {
                    people(fill: false)
                    HistogramCard(histogram: model.histogram)
                }
            }
        }
    }

    private func people(fill: Bool) -> some View {
        // Reads the page again, so also the chart, which has no button of its own.
        PeopleCard(model: model.people, period: $state.usagePeriod, fill: fill) { state.load() }
    }
}
