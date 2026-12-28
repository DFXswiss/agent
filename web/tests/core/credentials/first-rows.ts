// The first rows of the one list as the hub answers them (`onelist.paged` of `agent_hub.subscriptions`): with
// `sort=attention` what waits for a person first, then what the platform settles by itself, then the rest, each in the
// order of the whole list; at most `limit` rows, with the numbers of all.
interface Listed {
  readonly id: string;
  readonly need?: unknown;
}

const rank = (row: Listed): number => {
  const need = row.need as { readonly blocker: string | null } | null | undefined;
  if (need === null || need === undefined) return 2;
  return need.blocker === null ? 1 : 0;
};

/** The answer to `target`: `body` as it is for a request of the whole list, else its first rows with the numbers under
 *  the names of the route (`total` or `subscriptions_total`) and the IDs of those no list names yet (`unlisted`). */
export function firstOf<T extends Listed>(
  body: { readonly subscriptions: readonly T[] } & Readonly<Record<string, unknown>>,
  target: string,
  total: 'total' | 'subscriptions_total',
  unlisted: readonly string[] = [],
): Record<string, unknown> {
  const query = new URLSearchParams(target.split('?')[1]);
  const limit = query.get('limit');
  if (limit === null) return body;
  const all = body.subscriptions;
  const rows = [...all].sort((a, b) => rank(a) - rank(b)).slice(0, Number(limit));
  const ids = new Set(rows.map((row) => row.id));
  const { records } = body;
  return {
    ...body,
    subscriptions: rows,
    [total]: all.length,
    waiting_total: all.filter((row) => rank(row) === 0).length,
    unlisted,
    ...(Array.isArray(records) && { records: (records as Listed[]).filter((item) => ids.has(item.id)) }),
  };
}
