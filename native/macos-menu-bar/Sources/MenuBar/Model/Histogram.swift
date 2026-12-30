import Foundation

/// How many subscriptions stand in each tenth of the scale of net free.
/// The hub sends the figure of each subscription and no such distribution.
struct Histogram: Equatable {
    let columns: [Int]

    init(_ subscriptions: [Double?]) {
        var counts = Array(repeating: 0, count: 10)
        for value in subscriptions.compactMap(\.asPercent) { counts[min(9, Int(value / 10))] += 1 }
        columns = counts
    }
}
