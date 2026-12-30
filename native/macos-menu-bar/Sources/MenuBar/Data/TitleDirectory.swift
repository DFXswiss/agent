import Foundation

/// The titles `agent-platform` opened and the workgroups it read, in memory only. They end with the app.
actor TitleDirectory {
    struct Read: Sendable {
        fileprivate let generation: UInt64
        fileprivate let sequence: UInt64
        let workgroups: [String]
    }

    struct Title: Equatable, Sendable {
        let value: String?
    }

    struct Events: Equatable, Sendable {
        let title: String?
        let name: String?

        init(_ row: TaskRow) {
            title = row.titleEventId
            name = row.nameEventId
        }
    }

    struct Entry: Equatable, Sendable {
        let title: Title
        let events: Events?
        let titleRead: UInt64
        var lastSeen: UInt64
    }

    private struct Contents {
        var workgroups: [String] = []
        var titles: [String: Entry] = [:]

        mutating func trimTitles() {
            let excess = titles.count - 3000
            guard excess > 0 else { return }
            let oldest = titles.sorted { lhs, rhs in
                if lhs.value.lastSeen == rhs.value.lastSeen { return lhs.key < rhs.key }
                return lhs.value.lastSeen < rhs.value.lastSeen
            }
            for entry in oldest.prefix(excess) { titles.removeValue(forKey: entry.key) }
        }
    }

    private var agent: String?
    private var contents = Contents()
    private var generation: UInt64 = 0
    private var sequence: UInt64 = 0
    private var workgroupsRead: UInt64 = 0

    func beginRead() -> Read {
        sequence += 1
        return Read(generation: generation, sequence: sequence, workgroups: contents.workgroups)
    }

    func check(_ read: Read) throws {
        try Task.checkCancellation()
        guard read.generation == generation else { throw ReadError.unpaired }
    }

    func titles(for ids: [String], read: Read) throws -> [String: Entry] {
        try check(read)
        var entries: [String: Entry] = [:]
        for id in ids { entries[id] = contents.titles[id] }
        return entries
    }

    func record(_ read: Read, overview: TaskOverview? = nil, rows: [TaskRow] = [],
                resolved: [String: Title] = [:]) throws {
        try check(read)
        if let overview {
            if !overview.workgroups.isEmpty, read.sequence >= workgroupsRead {
                workgroupsRead = read.sequence
                let groups = overview.complete ? overview.workgroups : contents.workgroups + overview.workgroups
                contents.workgroups = Set(groups).sorted()
            }
            for row in overview.list.rows {
                guard let id = row.taskId, Platform.valid(id) else { continue }
                let entry = contents.titles[id]
                // Overview has no event IDs and cannot replace a verified title.
                if entry?.events == nil, (entry?.titleRead ?? 0) <= read.sequence {
                    contents.titles[id] = Entry(title: Title(value: row.title), events: nil, titleRead: read.sequence,
                                                lastSeen: max(entry?.lastSeen ?? 0, read.sequence))
                } else {
                    contents.titles[id] = entry?.seen(at: read.sequence)
                }
            }
        }
        for row in rows {
            guard let id = row.taskId else { continue }
            let entry = contents.titles[id]
            let events = Events(row)
            // Keep a title already recorded for these events by a concurrent list.
            if let title = resolved[id], entry?.events != events,
               entry?.events == nil || (entry?.titleRead ?? 0) <= read.sequence {
                contents.titles[id] = Entry(title: title, events: events, titleRead: read.sequence,
                                            lastSeen: max(entry?.lastSeen ?? 0, read.sequence))
            } else {
                contents.titles[id] = entry?.seen(at: read.sequence)
            }
        }
        contents.trimTitles()
    }

    /// Another agent is another pairing: nothing of the one before stays.
    func belong(to agent: String) {
        if let known = self.agent, known != agent { clear() }
        self.agent = agent
    }

    func clear() {
        generation += 1
        agent = nil
        contents = Contents()
    }
}

private extension TitleDirectory.Entry {
    func seen(at sequence: UInt64) -> Self {
        var entry = self
        entry.lastSeen = max(lastSeen, sequence)
        return entry
    }
}
