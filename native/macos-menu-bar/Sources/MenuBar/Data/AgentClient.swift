import Foundation

/// What the app reads. Every read goes through the paired agent tool `agent-platform`.
protocol AgentReading: Sendable {
    /// The ID of the paired agent. Every pairing has its own.
    func fetchPairing() async throws -> String
    func fetchSummary() async throws -> Summary
    func fetchTokenUse() async throws -> TokenUse
    func fetchCounts() async throws -> TaskCounts
    /// The use of a period with the names of its people; `known` are the names of an earlier read.
    func fetchPeople(_ period: UsagePeriod, known: PeopleNames?) async throws -> People
    func fetchList(scope: TaskScope, situation: TaskSituation, search: String) async throws -> TaskList
}

extension AgentReading {
    func fetchTokenUse() async throws -> TokenUse { throw ReadError.badResponse }
    func fetchPeople(_ period: UsagePeriod, known: PeopleNames?) async throws -> People { throw ReadError.badResponse }
}

/// Reads the hub with `agent-platform`, which alone holds the credential. Nothing here is logged or written to disk.
struct AgentClient: AgentReading {
    static func locate(home: URL = FileManager.default.homeDirectoryForCurrentUser,
                       executable: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }) -> URL? {
        [".local/bin/agent-platform", ".agent-platform-venv/bin/agent-platform"]
            .map { home.appendingPathComponent($0) }.first { executable($0.path) }
    }

    private let run: @Sendable ([String]) async throws -> Data
    // A long order of the hours must never occupy a summary, counter or list slot.
    private let tokenRun: @Sendable ([String]) async throws -> Data
    private let directory: TitleDirectory
    private let sleep: @Sendable (Int) async throws -> Void
    private let now: @Sendable () -> Date

    init(run: @escaping @Sendable ([String]) async throws -> Data = { try await AgentCommand().run($0) },
         now: @escaping @Sendable () -> Date = { Date() },
         sleep: @escaping @Sendable (Int) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }) {
        let slots = CommandSlots()
        let directory = TitleDirectory()
        self.directory = directory
        let trackedRun: @Sendable ([String]) async throws -> Data = { arguments in
            try Task.checkCancellation()
            do {
                let result = try await run(arguments)
                try Task.checkCancellation()
                return result
            } catch {
                if case ReadError.unpaired = error { await directory.clear() }
                try Task.checkCancellation()
                throw error
            }
        }
        self.tokenRun = trackedRun
        self.now = now
        self.run = { arguments in
            await slots.enter()
            do {
                let result = try await trackedRun(arguments)
                await slots.leave()
                return result
            } catch {
                await slots.leave()
                throw error
            }
        }
        self.sleep = sleep
    }

    func fetchPairing() async throws -> String {
        struct Agent: Decodable { let agentId: String }
        let agent = try await readListResponse(["api", "GET", "/v1/agent/me"], decode: Envelope<Agent>.decode)
        await directory.belong(to: agent.agentId)
        return agent.agentId
    }

    func fetchSummary() async throws -> Summary {
        let response = try await ordered("/v1/me/subscriptions/summary", using: run, decode: SummaryResponse.decode) {
            $0.answer.general == nil ? $0.answer.order?.id ?? "" : nil
        }
        return try response.summary()
    }

    func fetchTokenUse() async throws -> TokenUse {
        let calendar = Reader.calendar
        guard let start = calendar.date(byAdding: .day, value: -7, to: calendar.startOfDay(for: now())) else {
            throw ReadError.badResponse
        }
        // The hours of a zone such as UTC+05:30 begin between two full hours; the hub takes steps of five minutes.
        let minute = Int(start.timeIntervalSince1970 / 300) * 5 % 60
        let endpoint = "/v1/me/subscriptions/usage/hours?since=\(HubTime.query(start))&minute=\(minute)"
        let response = try await ordered(endpoint, using: tokenRun, decode: TokenUseResponse.decode) {
            $0.answer.hours == nil ? $0.answer.order?.id ?? "" : nil
        }
        return try response.tokenUse()
    }

    private func ordered<Response>(_ endpoint: String, using read: @Sendable ([String]) async throws -> Data,
                                   decode: (Data) throws -> Response, pending: (Response) -> String?) async throws -> Response {
        try Task.checkCancellation()
        var response = try decode(await read(["api", "GET", endpoint]))
        guard let order = pending(response) else { return response }
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
        guard let id = order.addingPercentEncoding(withAllowedCharacters: allowed),
              !id.isEmpty else { throw ReadError.badResponse }
        let poll = endpoint + (endpoint.contains("?") ? "&" : "?") + "order=" + id
        for _ in 0..<20 {
            try await sleep(1)
            try Task.checkCancellation()
            response = try decode(await read(["api", "GET", poll]))
            if pending(response) == nil { return response }
        }
        throw ReadError.timeout
    }

    func fetchCounts() async throws -> TaskCounts {
        async let mine = counts("/v1/me/tasks/counts?mine=1")
        async let all = counts("/v1/me/tasks/counts")
        return try await TaskCounts(mine: mine, all: all)
    }

    /// Asks again every five seconds while the hub is still counting, as the web client does.
    private func counts(_ endpoint: String) async throws -> [String: Int] {
        for attempt in 0..<12 {
            if attempt > 0 { try await sleep(5) }
            if let counts = try TaskCounts.decode(await run(["api", "GET", endpoint])) { return counts }
        }
        throw ReadError.timeout
    }

    func fetchPeople(_ period: UsagePeriod, known: PeopleNames?) async throws -> People {
        let path = "/v1/me/subscriptions/usage?period=" + period.rawValue
        async let use = readListResponse(["api", "GET", path], decode: PeopleUsage.decode)
        var names: PeopleNames
        let usage: PeopleUsage
        if let known {
            usage = try await use
            names = known
            if !usage.people.allSatisfy({ known.knows($0.id) }) { names = try await fetchNames() }
        } else {
            names = try await fetchNames()
            usage = try await use
        }
        if !usage.people.allSatisfy({ names.knows($0.id) }) { names.agents = await fetchOwnAgents() }
        try Task.checkCancellation()
        return People(usage: usage, names: names)
    }

    /// The members of the person's organizations. One organization that cannot be read leaves its people without a name;
    /// when none can be read, the read fails.
    private func fetchNames() async throws -> PeopleNames {
        let list = try await readListResponse(["org", "list"], decode: Self.plain(OrganizationList.self))
        let organizations = list.orgs.map(\.orgId).filter(Platform.valid)
        var names = PeopleNames()
        var failure: Error?
        var read = 0
        for id in organizations {
            do {
                names.add(try await readListResponse(["member", "list", "--org", id], decode: Self.plain(MemberList.self)))
                read += 1
            } catch {
                try Task.checkCancellation()
                failure = error
            }
        }
        if read == 0, let failure { throw failure }
        return names
    }

    /// The agents of the person, or none when they cannot be read: then their rows stay without a name.
    private func fetchOwnAgents() async -> Set<String> {
        struct Agents: Decodable {
            struct Agent: Decodable { let agentId: String }
            let agents: [Agent]
        }
        let answer = try? await readListResponse(["api", "GET", "/v1/me/agents"], decode: Envelope<Agents>.decode)
        return Set(answer?.agents.map(\.agentId) ?? [])
    }

    /// Decodes an answer of a command of the tool, which has no envelope.
    private static func plain<Answer: Decodable>(_ type: Answer.Type) -> (Data) throws -> Answer {
        { data in
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            return try decoder.decode(Answer.self, from: data)
        }
    }

    func fetchList(scope: TaskScope, situation: TaskSituation, search: String = "") async throws -> TaskList {
        try Task.checkCancellation()
        let read = await directory.beginRead()
        if search.isEmpty, !read.workgroups.isEmpty {
            let fast: TaskList?
            do {
                fast = try await fetchListRows(scope: scope, situation: situation, workgroups: read.workgroups)
            } catch is CancellationError {
                throw CancellationError()
            } catch ReadError.unpaired {
                try Task.checkCancellation()
                throw ReadError.unpaired
            } catch {
                try Task.checkCancellation()
                fast = nil
            }
            if let fast {
                return try await resolveTitles(fast, scope: scope, situation: situation, read: read)
            }
        }

        try await directory.check(read)
        let overview = try await fetchOverview(scope: scope, situation: situation, search: search)
        try await directory.record(read, overview: overview)
        return overview.list
    }

    private func fetchOverview(scope: TaskScope, situation: TaskSituation, search: String) async throws -> TaskOverview {
        var arguments = ["task", "overview"]
        if scope == .mine { arguments.append("--mine") }
        arguments += ["--overview", situation.rawValue, "--limit", "200"]
        if !search.isEmpty {
            arguments += search.hasPrefix("-") ? ["--search=" + search] : ["--search", search]
        }
        return try await readListResponse(arguments, decode: TaskOverview.decode)
    }

    private func fetchListRows(scope: TaskScope, situation: TaskSituation, workgroups: [String]) async throws -> TaskList? {
        guard workgroups.allSatisfy(Platform.valid) else { return nil }
        let filter = "situation=\(situation.rawValue)" + (scope == .mine ? "&mine=1" : "")
        return try await withThrowingTaskGroup(of: ListReply.self) { group in
            group.addTask {
                let counts = try await readListResponse(["api", "GET", "/v1/me/tasks/counts?" + filter],
                                                        decode: Envelope<ListCount>.decode)
                return .total(counts.total)
            }
            for id in workgroups {
                group.addTask {
                    let path = "/v1/workgroups/\(id)/tasks?limit=200&order=activity&" + filter
                    let page = try await readListResponse(["api", "GET", path], decode: Envelope<ListPage>.decode)
                    return .rows(page)
                }
            }

            var total = 0
            var moreRows = false
            var rows: [TaskRow] = []
            for try await reply in group {
                switch reply {
                case .total(let count): total = count
                case .rows(let page):
                    rows += page.tasks
                    moreRows = moreRows || page.nextBefore != nil
                }
            }

            let byActivity = rows.compactMap { row -> (id: String, row: TaskRow, activity: Date)? in
                guard let id = row.taskId, Platform.valid(id) else { return nil }
                return (id, row, row.activity ?? .distantPast)
            }.sorted { lhs, rhs in
                if lhs.activity == rhs.activity { return lhs.id < rhs.id }
                return lhs.activity > rhs.activity
            }
            var seen: Set<String> = []
            let merged = byActivity.filter { seen.insert($0.id).inserted }.map { $0.row }
            guard moreRows || merged.count == total else { return nil }
            return TaskList(rows: Array(merged.prefix(200)), total: total)
        }
    }

    private func resolveTitles(_ list: TaskList, scope: TaskScope, situation: TaskSituation,
                               read: TitleDirectory.Read) async throws -> TaskList {
        let entries = try await directory.titles(for: list.rows.compactMap(\.taskId), read: read)
        var titles: [String: TitleDirectory.Title] = [:]
        var unknown: [String] = []
        for row in list.rows {
            guard let id = row.taskId else { continue }
            guard let entry = entries[id] else { unknown.append(id); continue }
            if let events = entry.events {
                if events != TitleDirectory.Events(row) { unknown.append(id) }
            } else {
                // This is the first event-bearing row for an overview candidate.
                titles[id] = entry.title
            }
        }

        let overview: TaskOverview?
        if unknown.count > 9 {
            let fallback = try await fetchOverview(scope: scope, situation: situation, search: "")
            let missing = Set(unknown)
            for row in fallback.list.rows {
                if let id = row.taskId, missing.contains(id) { titles[id] = TitleDirectory.Title(value: row.title) }
            }
            overview = fallback
        } else {
            titles.merge(try await fetchTitles(unknown)) { _, verified in verified }
            overview = nil
        }

        try await directory.record(read, overview: overview, rows: list.rows, resolved: titles)
        var result = list
        result.rows = list.rows.map { row in
            var row = row
            row.title = row.taskId.flatMap { titles[$0] ?? entries[$0]?.title }?.value
            return row
        }
        return result
    }

    private func fetchTitles(_ ids: [String]) async throws -> [String: TitleDirectory.Title] {
        try await withThrowingTaskGroup(of: (String, TitleDirectory.Title?).self) { group in
            for id in ids where Platform.valid(id) {
                group.addTask {
                    do {
                        let reply = try await readListResponse(["task", "show", "--task", id, "--limit", "1"],
                                                              decode: ShownTitle.decode)
                        return (id, TitleDirectory.Title(value: reply.title))
                    } catch is CancellationError {
                        throw CancellationError()
                    } catch ReadError.unpaired {
                        try Task.checkCancellation()
                        throw ReadError.unpaired
                    } catch {
                        try Task.checkCancellation()
                        return (id, nil)
                    }
                }
            }
            var titles: [String: TitleDirectory.Title] = [:]
            for try await (id, title) in group { titles[id] = title }
            return titles
        }
    }

    private func readListResponse<Response>(_ arguments: [String], decode: (Data) throws -> Response) async throws -> Response {
        let data = try await run(arguments)
        do {
            return try decode(data)
        } catch {
            try Task.checkCancellation()
            if Self.pairingError(data) {
                await directory.clear()
                try Task.checkCancellation()
                throw ReadError.unpaired
            }
            throw error
        }
    }

    /// Whether the tool says that this Mac has no pairing (`src/agent_platform/errors.py`).
    static func pairingError(_ data: Data) -> Bool {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let error = json["error"] as? String else { return false }
        return ["not_paired", "agent_revoked"].contains(error)
    }
}

private struct Envelope<Answer: Decodable>: Decodable {
    let ok: Bool
    let answer: Answer

    static func decode(_ data: Data) throws -> Answer {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(Self.self, from: data)
        guard response.ok else { throw ReadError.badResponse }
        return response.answer
    }
}

private struct ListPage: Decodable, Sendable {
    let tasks: [TaskRow]
    let nextBefore: String?
}

private struct ListCount: Decodable {
    let total: Int
}

private enum ListReply: Sendable {
    case rows(ListPage)
    case total(Int)
}

private struct ShownTitle: Decodable {
    private enum CodingKeys: String, CodingKey { case title }
    let title: String?

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        title = try fields.decode(String?.self, forKey: .title)
    }

    static func decode(_ data: Data) throws -> Self { try JSONDecoder().decode(Self.self, from: data) }
}
