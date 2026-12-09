// The Telegram part of the hub in memory, behind the credential world's client: the `telegram_bot` record (`GET`, `PUT`
// with `expected_version`, the stored ID and the plaintext `bot_id`, which another user's bot refuses with `409
// id_conflict` `bot_in_use`; `DELETE`), `GET /v1/me/telegram` and `GET /v1/me/orchestrator`. Shared by the core and UI
// tests of the section "Telegram". The token is obviously fake and matches the form only.
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';
import type { Actor } from '../log/world';
import { sealed } from '../github/identity-hub';
import { credWorld, type CredWorld } from './world';

export const TOKEN = '123456789:FAKE-test-token-not-real-000000000000';
export const BOT_ID = 123456789;
export const OTHER_TOKEN = '987654321:FAKE-test-token-not-real-111111111111';
export const RECORD_ID = '0190f000-0000-7000-8000-0000000000c1';
export const SESSION = '0190f000-0000-7000-8000-0000000000c2';
export const ORCH_TASK = '0190f000-0000-7000-8000-0000000000c3';
export const T0 = '2026-11-21T12:00:00.000Z';

export const botBody = (extra: Record<string, unknown> = {}) => ({
  token: TOKEN,
  bot_id: BOT_ID,
  bot_username: 'fake_test_bot',
  accounts: [] as unknown[],
  notice_confirmed_at: T0,
  ...extra,
});

export const account = (userId: number, linkedAt = T0) => ({ user_id: userId, chat_id: userId, linked_at: linkedAt });

interface Stored {
  record: Sealed;
  version: number;
}

/** The user's hosted orchestrator as `GET /v1/me/orchestrator` names it, for a phase and a session device (no session:
 *  `session` false) and the state of its task. */
function hostedEntry(
  t: CredWorld,
  phase: string,
  device: string | null,
  session: boolean,
  taskState: string,
): Record<string, unknown> {
  return {
    task_id: ORCH_TASK,
    number: 1,
    org_id: t.org,
    wg_id: t.wg,
    task_state: taskState,
    created_at: T0,
    session: session ? { session_id: SESSION, state: 'running', device_id: device } : null,
    agent: null,
    status: {
      phase,
      step: null,
      since: T0,
      reason: null,
      until: null,
      resumable: false,
      prompt_waiting: false,
    },
  };
}

/** The answer of `GET /v1/me/orchestrator` while the user has no hosted orchestrator. */
export const noOrchestrator = () => ({ orchestrator: null, orchestrators: [] });

/** The answer of `GET /v1/me/orchestrator` with the user's one hosted orchestrator (ADR-763) in a phase with a session
 *  device; `orchestrators` holds it only while its task is not closed, as the hub gives it. */
export function orchestrator(
  t: CredWorld,
  phase: string,
  device: string | null,
  session = true,
  taskState = 'working',
) {
  const entry = hostedEntry(t, phase, device, session, taskState);
  return { orchestrator: entry, orchestrators: taskState === 'closed' ? [] : [entry] };
}

export class TelegramHub {
  stored: Stored | null = null;
  readonly puts: Record<string, unknown>[] = [];
  /** Bot IDs of other users. */
  readonly taken = new Set<number>();
  failPut: HubError[] = [];
  failGet: HubError | null = null;
  failDelete: HubError | null = null;
  deleted = 0;
  status: unknown = { telegram: null };
  hosted: unknown = noOrchestrator();

  constructor(readonly t: CredWorld) {
    const path = '/v1/me/credentials/telegram_bot';
    t.client.on(`GET ${path}`, () => {
      if (this.failGet !== null) throw this.failGet;
      if (this.stored === null) throw new HubError('not_found', 404);
      return { record: this.stored.record };
    });
    t.client.on(`PUT ${path}`, (body) => this.put(body as Record<string, unknown>));
    t.client.on(`DELETE ${path}`, () => {
      if (this.failDelete !== null) throw this.failDelete;
      if (this.stored === null) throw new HubError('not_found', 404);
      this.stored = null;
      this.deleted += 1;
      // the hub marks the row `removed_at` and `GET /v1/me/telegram` reads only rows not removed (`telegram.store`)
      if (!(this.status instanceof HubError)) this.status = { telegram: null };
      this.rowRecord = null;
      return {};
    });
    t.client.on('GET /v1/me/telegram', () => {
      if (this.status instanceof HubError) throw this.status;
      return this.status;
    });
    t.client.on('GET /v1/me/orchestrator', () => {
      if (this.hosted instanceof HubError) throw this.hosted;
      return this.hosted;
    });
  }

  put(body: Record<string, unknown>) {
    this.puts.push(body);
    const failure = this.failPut.shift();
    if (failure !== undefined) throw failure;
    const record = body.record as Sealed;
    const header = record.header as Record<string, unknown>;
    if (header.epoch !== 1) throw new HubError('epoch_stale', 400);
    if ((this.stored?.version ?? 0) !== body.expected_version) throw new HubError('version_conflict', 409);
    if (this.stored !== null && (this.stored.record.header as Record<string, unknown>).id !== header.id)
      throw new HubError('request_invalid', 400);
    // the hub's answer for a missing or malformed `bot_id` (`BotId`: an integer 1 .. 2^53-1; `http.handlers`)
    if (!Number.isSafeInteger(body.bot_id) || (body.bot_id as number) < 1)
      throw new HubError('request_invalid', 400, { pointers: ['/bot_id'] });
    if (this.taken.has(body.bot_id as number)) throw new HubError('id_conflict', 409, { reason: 'bot_in_use' });
    this.stored = { record, version: header.version as number };
    this.recheck(body.bot_id as number, header.id as string);
    return { version: header.version };
  }

  /** The record the status row belongs to (`credential_id` of the hub's row); null: a row a test set itself. */
  private rowRecord: string | null = null;

  /** The hub's rule for the status row of a stored bot (`telegram.store.mirror`): the first write, a write of another
   *  bot and a write of another record (its ID, also for the same bot) insert a new row (`unchecked`, no time, counters
   *  0), a new version of the same record and bot sets `unchecked` at the time of the write (here `T0`), and a row
   *  already `unchecked` stays as it is. A status a test set to an error or to an answer of the wrong form stays (it
   *  tests the read, not the write). */
  private recheck(botId: number, recordId: string) {
    if (this.status instanceof HubError || typeof this.status !== 'object' || this.status === null) return;
    const row = (this.status as { telegram?: Record<string, unknown> | null }).telegram;
    if (row === undefined) return;
    const otherRecord = this.rowRecord !== null && this.rowRecord !== recordId;
    if (row === null || row.bot_id !== botId || otherRecord) {
      this.status = { telegram: { bot_id: botId, state: 'unchecked', state_at: null, refused: 0, blocked: 0 } };
    } else if (row.state !== 'unchecked') {
      this.status = { telegram: { ...row, state: 'unchecked', state_at: T0 } };
    }
    this.rowRecord = recordId;
  }

  /** Stores a record straight away (as the runner or another browser would write it); like the hub's write it inserts
   *  the status row of its bot (`unchecked`) when there is none, and keeps a row a test set before. */
  async seed(
    content: unknown,
    extra: { author?: Actor; key?: Secret; epoch?: number; version?: number; owner?: string } = {},
  ): Promise<Sealed> {
    const options: Parameters<typeof sealed>[1] = { id: RECORD_ID, kind: 'telegram_bot', body: content };
    if (extra.author !== undefined) options.author = extra.author;
    if (extra.key !== undefined) options.key = extra.key;
    if (extra.epoch !== undefined) options.epoch = extra.epoch;
    if (extra.version !== undefined) options.version = extra.version;
    if (extra.owner !== undefined) options.owner = extra.owner;
    const record = await sealed(this.t, options);
    this.stored = { record, version: extra.version ?? 1 };
    const botId = (content as { bot_id?: unknown } | null)?.bot_id;
    const row = (this.status as { telegram?: unknown } | null)?.telegram;
    if (typeof botId === 'number' && Number.isSafeInteger(botId) && row === null) this.recheck(botId, RECORD_ID);
    return record;
  }

  /** The stored body, opened with the user's CK (signed by the user). */
  async opened(): Promise<Record<string, unknown>> {
    const key = b64uDecode(this.t.me.identity.public().sig);
    return parseJson(await openCredential(this.t.credKey, this.stored!.record, key)) as Record<string, unknown>;
  }
}

export async function telegramWorld() {
  const t = await credWorld();
  return { t, hub: new TelegramHub(t) };
}
