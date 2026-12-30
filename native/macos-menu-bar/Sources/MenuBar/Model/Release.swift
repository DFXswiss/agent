import Foundation

/// A coming step upwards of net free over all providers, if nothing more is used.
///
/// The app reads these steps from the hub's preview: the hub has the next release only, no list of them. That deviates
/// from the rule that a client computes no figure and is named as an open decision of the repository owner in ADR-4509.
struct Release: Equatable {
    let date: Date
    /// How many percentage points it adds to the share shown before it.
    let gain: Double
    /// The share that is free afterwards.
    let free: Double

    /// The precision the app shows a share with: one decimal.
    private static func shown(_ value: Double) -> Double { (value * 10).rounded() / 10 }

    /// The first releases after `now`. A step too small to be seen counts with the next one, so no gain is zero.
    static func next(_ curve: FreeCurve, after now: Date, limit: Int = 5) -> [Release] {
        let points = Array(zip(curve.dates, curve.values))
        // The value of a point holds until the next point.
        guard let current = points.last(where: { $0.0 <= now }) ?? points.first else { return [] }
        var before = shown(current.1)
        var releases: [Release] = []
        for (date, value) in points where date > now && releases.count < limit {
            let after = shown(value)
            if after > before { releases.append(Release(date: date, gain: shown(after - before), free: after)) }
            before = after
        }
        return releases
    }
}
