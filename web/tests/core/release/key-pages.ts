// The hub's answer of `GET /v1/me/approval-passkeys` for the test doubles (`agent_hub.auth.approval_passkeys.listing`,
// 03-api.md section 4.1b): one page of the person's keys by the query of the request, the sign-in passkeys first, the
// key `first` before all others, the number of sign-in passkeys the page left out and the cursor of the next page. The
// passkeys that cannot approve count on the last page here. The cursor is opaque to the client; here it is the number of
// keys before the page.
export interface ListedKey {
  readonly credential_id: string;
  readonly public_key: string;
  readonly created_at: string;
}

export interface HeldKeys {
  readonly rpId: string;
  readonly signIn: readonly ListedKey[];
  readonly dedicated: readonly ListedKey[];
  readonly unusable?: number;
}

export function keysAnswer(held: HeldKeys, target = '') {
  const query = new URLSearchParams(target.split('?')[1]);
  const all = [
    ...held.signIn.map((key) => ({ key, signsIn: true })),
    ...held.dedicated.map((key) => ({ key, signsIn: false })),
  ];
  const isFirst = ({ key }: { key: ListedKey }) => key.credential_id === query.get('first');
  const ordered = [...all.filter(isFirst), ...all.filter((item) => !isFirst(item))];
  const start = Number(query.get('after')?.slice(1) ?? 0);
  const end = start + Number(query.get('limit') ?? 100);
  const page = ordered.slice(start, end);
  const more = end < ordered.length;
  const listed = (signsIn: boolean) => page.filter((item) => item.signsIn === signsIn).map((item) => item.key);
  return {
    rp_id: held.rpId,
    approval_passkeys: listed(false),
    sign_in_passkeys: listed(true),
    sign_in_unusable: more ? 0 : (held.unusable ?? 0),
    next_after: more ? `k${end}` : null,
  };
}
