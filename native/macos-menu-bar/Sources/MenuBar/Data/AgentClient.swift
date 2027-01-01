import Foundation

/// What the app reads. Every read goes through the paired agent tool `agent-platform`.
protocol AgentReading: Sendable {
    /// The ID of the paired agent. Every pairing has its own.
    func fetchPairing() async throws -> String
    func fetchSummary() async throws -> Summary
    /// The tokens per hour of the days the hub names.
    func fetchTokenUse(_ days: Overview.Tokens) async throws -> TokenUse
    func fetchCounts() async throws -> TaskCounts
    /// The use of a period with the names of its people.
    func fetchPeople(_ period: UsagePeriod) async throws -> People
    func fetchQuestions() async throws -> Questions
    /// The first `limit` tasks of every organization of the person, one list per organization.
    func fetchTasks(_ query: TaskQuery, limit: Int) async throws -> [TaskSection]
    /// The list with its next page.
    func fetchMore(_ query: TaskQuery, of section: TaskSection) async throws -> TaskSection
}

/// Reads the hub with `agent-platform`, which alone holds the credential. Nothing here is logged, written to disk or
/// kept for the next read.
struct AgentClient: AgentReading {
    static func locate(home: URL = FileManager.default.homeDirectoryForCurrentUser,
                       executable: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }) -> URL? {
        [".local/bin/agent-platform", ".agent-platform-venv/bin/agent-platform"]
            .map { home.appendingPathComponent($0) }.first { executable($0.path) }
    }

    /// Up to so many titles are opened one by one; for more, one command opens those of the whole list.
    static let singleTitles = 9

    private let run: @Sendable ([String]) async throws -> Data
    // Without a slot: a long order of the hours must never occupy one of a summary, counter or list, and the check of the
    // pairing, whose answer the others wait for, must never wait for one.
    private let direct: @Sendable ([String]) async throws -> Data
    private let sleep: @Sendable (Int) async throws -> Void

    init(run: @escaping @Sendable ([String]) async throws -> Data = { try await AgentCommand().run($0) },
         sleep: @escaping @Sendable (Int) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }) {
        let slots = CommandSlots()
        direct = run
        self.run = { arguments in
            try await slots.enter()
            do {
                try Task.checkCancellation()
                let result = try await run(arguments)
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
        return try await read(["api", "GET", "/v1/agent/me"], using: direct, decode: Envelope<Agent>.decode).agentId
    }

    // MARK: The subscriptions

    func fetchSummary() async throws -> Summary {
        let response = try await ordered("/v1/me/subscriptions/summary", using: run, decode: SummaryResponse.decode) {
            $0.answer.general == nil ? $0.answer.order?.id ?? "" : nil
        }
        return try response.summary()
    }

    func fetchTokenUse(_ days: Overview.Tokens) async throws -> TokenUse {
        // The hours of a zone such as UTC+05:30 begin between two full hours; the hub takes steps of five minutes.
        let minute = Int(days.first.timeIntervalSince1970 / 300) * 5 % 60
        let endpoint = "/v1/me/subscriptions/usage/hours?since=\(HubTime.query(days.first))&minute=\(minute)"
        let response = try await ordered(endpoint, using: direct, decode: TokenUseResponse.decode) {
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

    func fetchPeople(_ period: UsagePeriod) async throws -> People {
        let path = "/v1/me/subscriptions/usage?period=" + period.rawValue
        async let use = read(["api", "GET", path], decode: PeopleUsage.decode)
        var names = try await fetchNames()
        let usage = try await use
        if !usage.people.allSatisfy({ names.knows($0.id) }) { names.agents = await fetchOwnAgents() }
        try Task.checkCancellation()
        return People(usage: usage, names: names)
    }

    /// The members of the person's organizations. One organization that cannot be read leaves its people without a name;
    /// when none can be read, the read fails.
    private func fetchNames() async throws -> PeopleNames {
        var names = PeopleNames()
        var failure: Error?
        var found = 0
        for organization in try await fetchOrganizations() {
            do {
                names.add(try await read(["member", "list", "--org", organization.orgId],
                                         decode: Self.plain(MemberList.self)))
                found += 1
            } catch {
                try Task.checkCancellation()
                failure = error
            }
        }
        if found == 0, let failure { throw failure }
        return names
    }

    private func fetchOrganizations() async throws -> [OrganizationList.Organization] {
        try await read(["org", "list"], decode: Self.plain(OrganizationList.self)).orgs
            .filter { Platform.valid($0.orgId) }
    }

    /// The agents of the person, or none when they cannot be read: then their rows stay without a name.
    private func fetchOwnAgents() async -> Set<String> {
        struct Agents: Decodable {
            struct Agent: Decodable { let agentId: String }
            let agents: [Agent]
        }
        let answer = try? await read(["api", "GET", "/v1/me/agents"], decode: Envelope<Agents>.decode)
        return Set(answer?.agents.map(\.agentId) ?? [])
    }

    // MARK: The tasks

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

    func fetchQuestions() async throws -> Questions {
        var questions = Questions()
        for organization in try await fetchOrganizations() {
            let page = try await fetchPage(TaskQuery(), of: organization.orgId, limit: TaskQuery.largest)
            questions.rows += page.tasks
        }
        questions.first = try await entitled(Array(questions.rows.prefix(Questions.named)))
        return questions
    }

    func fetchTasks(_ query: TaskQuery, limit: Int) async throws -> [TaskSection] {
        let organizations = try await fetchOrganizations()
        return try await withThrowingTaskGroup(of: (Int, TaskSection).self) { group in
            for (place, organization) in organizations.enumerated() {
                group.addTask {
                    let list = TaskSection(organization: organization.orgId, name: organization.name)
                    let first = query.search.isEmpty ? try await page(query, of: list, limit: limit)
                                                     : try await search(query, in: list)
                    return (place, first)
                }
            }
            var sections: [Int: TaskSection] = [:]
            for try await (place, section) in group { sections[place] = section }
            return organizations.indices.compactMap { sections[$0] }
        }
    }

    func fetchMore(_ query: TaskQuery, of section: TaskSection) async throws -> TaskSection {
        try await page(query, of: section, limit: TaskQuery.page)
    }

    private struct Page: Decodable {
        let tasks: [TaskRow]
        let nextBefore: String?
        let total: Int
    }

    private func fetchPage(_ query: TaskQuery, of organization: String, before: String? = nil,
                           limit: Int) async throws -> Page {
        var path = "/v1/orgs/\(organization)/tasks?\(query.filter)&limit=\(limit)"
        if let before {
            guard let cursor = before.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else {
                throw ReadError.badResponse
            }
            path += "&before=" + cursor
        }
        return try await read(["api", "GET", path], decode: Envelope<Page>.decode)
    }

    /// The list with one more page of the hub and the titles of its rows.
    private func page(_ query: TaskQuery, of section: TaskSection, limit: Int) async throws -> TaskSection {
        let page = try await fetchPage(query, of: section.organization, before: section.next, limit: limit)
        var section = section
        section.rows += try await entitled(page.tasks, from: (query, section.organization))
        section.total = page.total
        section.next = page.nextBefore
        return section
    }

    /// The tasks whose title holds a text. The tool opens every title of the list and compares it, as the web client does.
    private func search(_ query: TaskQuery, in section: TaskSection) async throws -> TaskSection {
        let text = query.search.hasPrefix("-") ? ["--search=" + query.search] : ["--search", query.search]
        var section = section
        section.rows = try await read(Self.overview(query, of: section.organization) + text,
                                      decode: Self.plain(TitleList.self)).tasks
        return section
    }

    private static func overview(_ query: TaskQuery, of organization: String) -> [String] {
        ["task", "overview", "--org", organization] + (query.scope == .mine ? ["--mine"] : [])
            + ["--overview", query.situation.rawValue] + (query.urgency.isEmpty ? [] : ["--urgency", query.urgency])
            + ["--limit", String(TaskQuery.largest)]
    }

    private struct TitleList: Decodable { let tasks: [TaskRow] }

    /// The rows with their titles, which only the tool can open. The rows and their order stay those of the hub.
    /// A title that cannot be opened leaves its row without one.
    private func entitled(_ rows: [TaskRow], from list: (query: TaskQuery, organization: String)? = nil) async throws -> [TaskRow] {
        var titles: [String: String] = [:]
        var missing = Set(rows.compactMap(\.taskId).filter(Platform.valid))
        if let list, rows.count > Self.singleTitles {
            let opened = try await read(Self.overview(list.query, of: list.organization), decode: Self.plain(TitleList.self))
            for row in opened.tasks {
                if let id = row.taskId, missing.remove(id) != nil { titles[id] = row.title }
            }
        }
        titles.merge(try await fetchTitles(missing)) { $1 }
        return rows.map { row in
            var row = row
            row.title = row.taskId.flatMap { titles[$0] }
            return row
        }
    }

    private func fetchTitles(_ ids: Set<String>) async throws -> [String: String] {
        struct Shown: Decodable { let title: String? }
        return try await withThrowingTaskGroup(of: (String, String?).self) { group in
            for id in ids {
                group.addTask {
                    do {
                        return (id, try await read(["task", "show", "--task", id, "--limit", "1"],
                                                   decode: Self.plain(Shown.self)).title)
                    } catch ReadError.unpaired {
                        throw ReadError.unpaired
                    } catch {
                        try Task.checkCancellation()
                        return (id, nil)
                    }
                }
            }
            var titles: [String: String] = [:]
            for try await (id, title) in group { titles[id] = title }
            return titles
        }
    }

    // MARK: Answers

    /// Decodes an answer of a command of the tool, which has no envelope.
    private static func plain<Answer: Decodable>(_ type: Answer.Type) -> (Data) throws -> Answer {
        { data in
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            return try decoder.decode(Answer.self, from: data)
        }
    }

    private func read<Response>(_ arguments: [String], using other: (@Sendable ([String]) async throws -> Data)? = nil,
                                decode: (Data) throws -> Response) async throws -> Response {
        let data = try await (other ?? run)(arguments)
        do {
            return try decode(data)
        } catch {
            if Self.pairingError(data) { throw ReadError.unpaired }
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
