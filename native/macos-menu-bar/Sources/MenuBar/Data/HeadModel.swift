import Foundation

/// The head card: what is free right now, what becomes free next and the share of each provider.
/// It always counts every provider and always means now.
struct HeadModel {
    struct ReleaseColumn {
        /// The weekday and the date, unless it is today.
        let day: String?
        let time, remaining, gain: String
        /// The whole column in words, for VoiceOver.
        let spoken: String
        /// The share that is free afterwards.
        let share: Double
    }

    struct Tile {
        let id: String
        let name: String
        let free: String
        let share: Double
        let usable: String?
    }

    let share: Double?
    let figure: Figure
    /// The figure with its full name, for VoiceOver.
    let label: String
    let usable: String?
    /// How many subscriptions ask the person to act.
    let asking: String?
    /// The figure is the last one the hub sent, not the one of now.
    let offline: Bool
    let releases: [ReleaseColumn]
    /// Why there is no release to show.
    let message: String?
    let tiles: [Tile]

    init(_ reading: Reading<Summary>, now: Date) {
        let summary = reading.value
        share = (summary?.free).asPercent
        figure = Figure(Format.number(share))
        label = Self.label(share.map { t(.free, ["p": Format.percent($0)]) } ?? Format.none)
        usable = summary.flatMap { Self.usable(.usable, $0.usable, of: $0.counts.counted ?? $0.total) }
        asking = (summary?.counts.asking).flatMap { $0 > 0 ? t(.asking, ["n": Format.count($0)]) : nil }
        offline = reading.failed

        // A release that has passed goes with the clock; the ones after it stay as the hub sent them.
        let known = summary?.overview?.releases
        releases = (known ?? []).filter { $0.date > now }.map { ReleaseColumn($0, now: now) }
        if summary == nil, !reading.failed {
            message = t(.loadingSubscriptions)
        } else if let known, known.isEmpty {
            message = t(.releasesNone)
        } else {
            message = releases.isEmpty ? t(.releasesUnknown) : nil
        }

        // Calm pages show at most ten entries of a list.
        tiles = (summary?.groups ?? []).prefix(10).map { group in
            Tile(id: group.provider, name: Kinds.shared.name(group.provider), free: Format.percent(group.free),
                 share: group.free.asPercent ?? 0,
                 usable: Self.usable(.usableShort, group.usable, of: group.counts.counted ?? group.total))
        }
    }

    static func label(_ free: String) -> String { "\(t(.freeHeadline)): \(free)" }

    private static func usable(_ key: TextKey, _ usable: Int, of counted: Int) -> String? {
        counted == 0 ? nil : t(key, ["n": Format.count(usable), "total": Format.count(counted)])
    }
}

extension HeadModel.ReleaseColumn {
    init(_ release: Overview.Release, now: Date) {
        day = Format.otherDay(release.date, now: now)
        time = Format.time(release.date)
        remaining = Format.until(release.date, now: now)
        gain = "+" + Format.fixedPercent(release.gain)
        let points = t(.releaseGainSpoken, ["n": Format.points(release.gain)])
        spoken = "\([day, time].compactMap { $0 }.joined(separator: " ")), \(remaining), \(points)"
        share = release.free
    }
}

/// A figure whose digits roll. Each digit is a wheel with the rows 0 to 9.
struct Figure: Equatable {
    struct Glyph: Equatable {
        /// The place of the glyph, the units at 0 and the decimal mark between them and the tenths. A digit keeps its
        /// wheel when a digit before it comes or goes.
        let place: Double
        let text: String
        /// The row its wheel stands at in the end, nothing for a mark that does not roll.
        var digit: Int? { Int(text) }
    }

    static let rows = 0...9
    let glyphs: [Glyph]

    init(_ number: String) {
        let marks = number.map(String.init)
        let units = (marks.firstIndex { Int($0) == nil } ?? marks.count) - 1
        glyphs = marks.enumerated().map { index, text in
            let place = Double(units - index)
            return Glyph(place: index > units ? place + (Int(text) == nil ? 0.5 : 1) : place, text: text)
        }
    }

    /// What a reader sees when every wheel has rolled to these rows.
    func text(at rows: [Int]) -> String {
        zip(glyphs, rows).map { glyph, row in glyph.digit == nil ? glyph.text : String(row) }.joined()
    }
}

/// What the head card draws. Every part of it is a value of the last read or its start, nothing runs by itself.
struct HeadPose: Equatable {
    /// The ends of the blue arc and of the light one behind it, 0 to 100.
    let arc, reach: Double
    /// The row of every wheel of the figure.
    let rows: [Int]
    /// The bars of the providers, 0 to 100.
    let bars: [Double]
    /// How many dots of the rail are filled, and how much of its width.
    let lit: Int
    let fill: Double
    /// The width of the rail itself, from the middle of the first column to the middle of the last one.
    let rail: Double

    /// `filled` is the state the card moves to; before it everything stands at zero. `focus` is the release under the
    /// pointer or the keyboard.
    init(_ model: HeadModel, filled: Bool, focus: Int? = nil) {
        let releases = model.releases
        let focus = focus.flatMap { releases.indices.contains($0) ? $0 : nil }
        // An arc of no length would show no round end.
        arc = filled ? max(0.01, model.share ?? 0) : 0.01
        let target = focus.map { releases[$0].share } ?? releases.last?.share ?? 0
        reach = filled ? max(arc, target) : 0.01
        rows = model.figure.glyphs.map { filled ? $0.digit ?? 0 : 0 }
        bars = model.tiles.map { filled ? $0.share : 0 }
        lit = releases.isEmpty ? 0 : (focus ?? 0) + 1
        fill = Self.width(focus ?? 0)
        rail = Self.width(releases.count - 1)
    }

    /// The rail always has room for five columns.
    private static func width(_ steps: Int) -> Double { Double(max(0, steps)) / 5 }
}

/// The motion of the head card, with the values of the approved design. A length is in points, a time in seconds.
enum Motion {
    static let stiffness = 230.0, damping = 24.0
    static let curve = (0.2, 0.72, 0.2, 1.0)
    /// The digits, which start and land together, and the bars of the providers.
    static let roll = 0.7
    static let rail = 0.5
    static let dot = 0.24, dotCurve = (0.3, 1.35, 0.5, 1.0), dotScale = 1.35
    static let background = 0.18
    static let rise = 0.42, distance = 12.0
    /// The start after the page is there.
    static let wait = 0.1

    /// The releases enter one after the other.
    static func delay(_ column: Int) -> Double { 0.06 * Double(column) }

    enum Start { case nothing, atOnce, moves }

    /// What a new figure starts. `old` is nothing when the page opens. A figure that reads the same starts nothing.
    static func start(from old: Double?, to new: Double?, reduceMotion: Bool) -> Start {
        guard new != nil, Format.percent(old) != Format.percent(new) else { return .nothing }
        return reduceMotion ? .atOnce : .moves
    }

    /// What moves the parts of the card: the start of the page, another figure, or another release under the pointer.
    /// Every other change is there at once.
    struct Cause: Equatable {
        let filled: Bool
        let figure: Figure
        let focus: Int?
    }
}
