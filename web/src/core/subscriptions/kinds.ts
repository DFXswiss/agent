// The registry of the subscription kinds (ADR-3383): the web's typed twin of `contracts/subscriptions/kinds.json`, kept
// equal to it by `tests/core/subscriptions/kinds.test.ts`. The only module of the web that names a kind. Code that
// needs one takes it from a record or from here and treats every entry the same; it exports no name for a single one.

export const SUBSCRIPTIONS = [
  {
    kind: 'claude_subscription',
    family: 'claude',
    program: 'claude-code',
    agent: 'claude',
    api_key_kind: 'anthropic_api_key',
    name: 'Claude',
    company: 'Anthropic',
  },
  {
    kind: 'openai_subscription',
    family: 'openai',
    program: 'codex-app-server',
    agent: 'codex',
    api_key_kind: 'openai_api_key',
    name: 'ChatGPT',
    company: 'OpenAI',
  },
] as const;

export type Subscription = (typeof SUBSCRIPTIONS)[number];
export type SubscriptionKind = Subscription['kind'];
export const SUBSCRIPTION_KINDS: readonly SubscriptionKind[] = SUBSCRIPTIONS.map((entry) => entry.kind);
export const API_KEY_KINDS: readonly Subscription['api_key_kind'][] = SUBSCRIPTIONS.map((entry) => entry.api_key_kind);

/** Whether a record kind is one of the registered subscriptions. */
export const isSubscriptionKind = (kind: string): kind is SubscriptionKind =>
  SUBSCRIPTION_KINDS.includes(kind as SubscriptionKind);

/** The entry of a kind. */
export const subscriptionOf = (kind: SubscriptionKind): Subscription =>
  SUBSCRIPTIONS.find((entry) => entry.kind === kind)!;
