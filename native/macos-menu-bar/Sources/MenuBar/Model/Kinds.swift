import Foundation

/// The registry of the kinds of subscriptions, `contracts/subscriptions/kinds.json`. It alone names a kind (ADR-3383):
/// the app takes the providers and their order from the hub and only their names from here.
struct Kinds: Decodable {
    struct Kind: Decodable {
        let family: String
        let name: String
    }
    let kinds: [Kind]

    static let source = Resources.package.appendingPathComponent("../../contracts/subscriptions/kinds.json")

    static let shared: Kinds = {
        let data = Resources.data("kinds.json", source: source)
        return data.flatMap { try? JSONDecoder().decode(Kinds.self, from: $0) } ?? Kinds(kinds: [])
    }()

    /// The name of a provider's subscription. A provider the installed app does not know yet shows its own ID.
    func name(_ provider: String) -> String { kinds.first { $0.family == provider }?.name ?? provider }
}
