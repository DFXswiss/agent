// The signed-in browser (06-web.md sections 2.3, 2.6, 3.4, 11): one `AppSession` owns the certified session key, the
// signed client, the background-job runner, the event reader and the live channel of the active org.
//
// - `restore()` at start-up: a stored, unexpired session key makes the browser `locked` (signed requests work, but
//   identity and scope keys live only in memory, section 2.3). A browser that stays signed in (rule E-40, ADR-102)
//   opens the identity with its device key (`persist/device-key.ts`) and goes on to `unlocked` without the passkey.
// - `begin(signIn)` stores a new session key (non-extractable, IndexedDB) – first sign-in and renewal alike.
// - `unlock(identity)` checks the identity against the registered public keys (`GET /v1/me`), loads the profile,
//   verifies the logs and opens the wraps of every org (jobs `login`), then `unlocked`. With "Stay signed in" on
//   (`Prefs.staySignedIn`) the device key then keeps the identity on this browser, with it off its entry is deleted.
// - While a browser stays signed in, `renewIfDue()` runs every minute: it takes over a session another tab renewed
//   or signed in (IndexedDB), and at most once an hour – or when the session is about to end – one tab renews it with
//   `POST /v1/session/renew`, signed by the still valid key (one tab at a time: `exclusive`, the page's Web Locks).
// - `signOut()` ends the session at the hub (`POST /v1/session/end`), stops jobs and channel, deletes the IndexedDB
//   session entries and this browser's device-key entry of the user and clears memory (`store.reset()`).
import type { BrowserContext } from '../browser/watch';
import type { BrowserWatchList } from '../browser/watchlist';
import { b64uDecode } from '../encoding/b64u';
import { parseTime } from '../encoding/time';
import type { PlatformConfig } from '../config/check';
import { CryptoError, fail } from '../crypto/errors';
import type { Identity } from '../crypto/keys';
import { isLocale, type Locale } from '../i18n/locale';
import { backgroundJobs, JobRunner, type JobRegistration } from '../jobs';
import { INTERVAL_MS } from '../jobs/catch-up';
import { keepPin } from '../jobs/log-verify';
import { applyFrame } from '../net/frames';
import { connectLive, type LiveConnection, type LiveWiring } from '../net/live';
import type { LiveShare } from '../net/shared';
import { hostOf, HubError, RENEW_BEFORE_MS, type Session, type SessionNotice, SignedClient } from '../net/signedFetch';
import type { Persist, StoredSession } from '../persist';
import type { DeviceKeys } from '../persist/device-key';
import { isRecord } from '../registry';
import { refreshShown } from '../store/focus';
import { EventReader } from '../store/reader';
import { noteSession, sessionRenewed } from '../store/slices/connection';
import { setIdentity, setProfile, setSession } from '../store/slices/me';
import { addKeys, ensureOrg, setLog } from '../store/slices/orgs';
import { setActiveOrg, setLiveOrg, setLocale, setPhase, setPrfMissing, setTheme } from '../store/slices/session';
import { settingsTheme, type ThemeChoice } from '../theme/theme';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { anonClient, type AnonRequest } from './anon';
import type { PreparedOrg } from './genesis';
import { passkeyBundle, sameIdentity, settledBundle, type SignIn, slotOf } from './login';
import type { Prefs } from './prefs';

export type SessionPersist = Pick<
  Persist,
  | 'saveSession'
  | 'loadSession'
  | 'clearSession'
  | 'loadPinned'
  | 'savePinned'
  | 'loadPlatformHead'
  | 'savePlatformHead'
  | 'loadCursors'
  | 'saveCursors'
>;

/** What the session needs of this browser's device keys (`persist/device-key.ts`). */
export type DeviceStore = Pick<DeviceKeys, 'remember' | 'unlock' | 'forget'>;

/** How often a browser that stays signed in looks at its session (rule E-40). */
export const KEEP_CHECK_MS = 60_000;
/** A tab renews the session when its last renewal is this old (or the session is about to end). */
export const RENEW_EVERY_MS = 3_600_000;

/** Runs `run` alone among the tabs of this browser (Web Locks); without them it just runs. */
export function exclusiveOf(
  locks: { request(name: string, run: () => Promise<unknown>): Promise<unknown> } | undefined,
): <T>(run: () => Promise<T>) => Promise<T> {
  if (locks === undefined) return (run) => run();
  return <T>(run: () => Promise<T>) => locks.request('agent-platform.session-renew', run) as Promise<T>;
}

/** Deletes the device-key entry of `userId`; a refusing IndexedDB only keeps it (nothing to do about it here). */
const forgetQuietly = (device: DeviceStore, userId: string): Promise<void> =>
  device.forget(userId).catch(() => undefined);

export interface AppSessionDeps {
  readonly store: Store;
  readonly fetch: typeof globalThis.fetch;
  readonly config: PlatformConfig;
  /** The platform root key compiled into the build (b64u). */
  readonly rootKey: string;
  readonly persist: SessionPersist;
  readonly prefs: Prefs;
  readonly now?: () => number;
  /** Registered background jobs (default: the discovered ones). */
  readonly jobs?: readonly JobRegistration[];
  /** Starts the live channel (default `connectLive`). */
  readonly live?: (wiring: LiveWiring) => Promise<LiveConnection>;
  /** The browser profile's sharing of the live stream among its tabs (`core/net/shared.ts`; absent: each tab its own). */
  readonly share?: LiveShare | null;
  /** Timer of the `interval` trigger (default `setInterval`/`clearInterval`). */
  readonly timer?: {
    readonly start: (tick: () => void, ms: number) => unknown;
    readonly stop: (handle: unknown) => void;
  };
  /** This browser's device keys (rule E-40); without them the browser never stays signed in. */
  readonly device?: () => Promise<DeviceStore>;
  /** Runs a renewal alone among the tabs of this browser (default: `exclusiveOf(undefined)`). */
  readonly exclusive?: <T>(run: () => Promise<T>) => Promise<T>;
}

/** What `GET /v1/me` lists per org (03-api.md section 4.1). */
export interface MeOrg {
  readonly org_id: string;
  readonly role: string;
  readonly private: boolean;
  readonly default_wg: string;
}

const isMeOrg = (value: unknown): value is MeOrg =>
  isRecord(value) &&
  typeof value.org_id === 'string' &&
  typeof value.default_wg === 'string' &&
  typeof value.private === 'boolean';

/** The orgs of a `GET /v1/me` body (malformed items are left out). */
export function meOrgs(profile: Readonly<Record<string, unknown>> | null): MeOrg[] {
  const orgs = profile?.orgs;
  return Array.isArray(orgs) ? orgs.filter(isMeOrg) : [];
}

/** The locale of `user_settings` in a `GET /v1/me` body, if valid. */
export function settingsLocale(profile: Readonly<Record<string, unknown>> | null): Locale | null {
  const settings = profile?.settings;
  return isRecord(settings) && isLocale(settings.locale) ? settings.locale : null;
}

export class AppSession {
  readonly store: Store;
  readonly anon: AnonRequest;
  readonly client: SignedClient;
  readonly #deps: AppSessionDeps;
  readonly #now: () => number;
  #session: Session | null = null;
  /** b64u ID of the passkey that certified the current session. */
  #credentialId: string | null = null;
  /** The sign-in with a bundle the user's agent staged, until the identity is there to settle it (ADR-5003). */
  #staged: SignIn | null = null;
  #runner: JobRunner | null = null;
  #reader: EventReader | null = null;
  #live: { readonly org: string; readonly connection: Promise<LiveConnection | null> } | null = null;
  /** The showings of orgs a page shows without making them active (`show`), oldest first; each is its own object. */
  #showings: readonly { readonly org: string }[] = [];
  /** The handle of the `interval` timer while unlocked. */
  #interval: unknown = null;
  /** This browser keeps the signed-in user's identity with its device key (rule E-40). */
  #remembered = false;
  /** The handle of the renewal check while the browser stays signed in. */
  #keeping: unknown = null;
  /** A renewal check is running (one at a time per tab). */
  #renewing: Promise<void> | null = null;
  /** The number of the newest read of the profile, and of the read whose answer the store holds (`loadMe`). */
  #profileReads = 0;
  #profileShown = 0;
  /** The settings the store took from a read of the profile; any other ones in the store come from a save. */
  #settingsRead: unknown = undefined;
  /** `setInterval`/`clearInterval` are called as functions (a browser refuses them as methods of another object). */
  readonly #timer: NonNullable<AppSessionDeps['timer']>;
  /** Open monitoring views per org (06-web.md section 9.1: `metrics` frames only while one is open). */
  readonly #monitoring = new Map<string, number>();
  /**
   * Watched platform browsers (06-web.md section 5.4b): sessions, bandwidth wishes and the views of their frames. The
   * list comes with the Browser tab's lazy chunk (`browserWatches`), so it is null until a browser is watched.
   */
  #browsers: BrowserWatchList | null = null;

  constructor(deps: AppSessionDeps) {
    this.#deps = deps;
    this.store = deps.store;
    this.#now = deps.now ?? Date.now;
    this.#timer = deps.timer ?? {
      start: (tick, ms) => setInterval(tick, ms),
      stop: (handle) => clearInterval(handle as ReturnType<typeof setInterval>),
    };
    this.anon = anonClient(deps.fetch);
    this.client = new SignedClient({
      fetch: deps.fetch,
      host: hostOf(deps.config.origin),
      hubKey: { id: deps.config.hub_key.id, publicKey: b64uDecode(deps.config.hub_key.public_key) },
      session: () => this.#session,
      now: this.#now,
      onSession: (notice: SessionNotice) => noteSession(this.store, notice),
    });
  }

  get config(): PlatformConfig {
    return this.#deps.config;
  }

  /** The platform root key compiled into the build (b64u; equal to the hub's, checked at start-up). */
  get rootKey(): string {
    return this.#deps.rootKey;
  }

  get prefs(): Prefs {
    return this.#deps.prefs;
  }

  /** `fetch` of the page (requests that need response headers, e.g. `Retry-After` of the recovery). */
  get fetch(): typeof globalThis.fetch {
    return this.#deps.fetch;
  }

  /** b64u ID of the passkey that certified the current session, null without a session. */
  get credentialId(): string | null {
    return this.#credentialId;
  }

  /** The signed-in user, null when anonymous. */
  get userId(): string | null {
    return this.store.getState().me.userId;
  }

  /** This browser keeps the identity with its device key and renews the session by itself (rule E-40). */
  get staysSignedIn(): boolean {
    return this.#remembered;
  }

  /**
   * Start-up: a stored, unexpired session key makes the browser `locked`; anything else `anonymous`. A browser that
   * stays signed in opens the identity with its device key and unlocks (an entry that does not open is deleted; a hub
   * that cannot be reached leaves the browser `locked`, the passkey still unlocks).
   */
  async restore(): Promise<void> {
    const stored = await this.#deps.persist.loadSession().catch(() => null);
    if (stored === null || stored.expiresAt <= this.#now()) {
      if (stored !== null) await this.#deps.persist.clearSession().catch(() => undefined);
      setPhase(this.store, 'anonymous');
      return;
    }
    this.#take(stored);
    this.#userPrefs(stored.userId);
    setPhase(this.store, 'locked');
    const device = await this.#device();
    if (device === null) return;
    const forget = () => forgetQuietly(device, stored.userId);
    let identity: Identity | null;
    try {
      identity = await device.unlock(stored.userId);
    } catch {
      // an entry that does not open (another browser's data, tampering) can never unlock
      await forget();
      return;
    }
    if (identity === null) return;
    try {
      if (!(await this.#unlock(identity))) return;
    } catch (caught) {
      // another identity than the registered one can never unlock either
      if (caught instanceof CryptoError && caught.code === 'decrypt_failed') await forget();
      return;
    }
    this.#keep(true);
  }

  /** The session of `stored` in memory and in the store. */
  #take(stored: StoredSession): void {
    this.#session = { keyId: stored.keyId, privateKey: stored.privateKey, expiresAt: stored.expiresAt };
    this.#credentialId = stored.credentialId;
    setSession(this.store, stored.userId, { keyId: stored.keyId, expiresAt: stored.expiresAt });
  }

  async #device(): Promise<DeviceStore | null> {
    return (await this.#deps.device?.().catch(() => null)) ?? null;
  }

  /**
   * A certified session key from a sign-in: stored (non-extractable), used for every further request. A sign-in of
   * another user than the one in memory first signs the old one out locally (nothing of it stays in memory).
   */
  async begin(signIn: SignIn): Promise<void> {
    const current = this.userId;
    if (current !== null && current !== signIn.userId) await this.#clear();
    const session = { keyId: signIn.keyId, privateKey: signIn.privateKey, expiresAt: signIn.expiresAt };
    await this.#deps.persist.saveSession({
      ...session,
      publicKey: signIn.publicKey,
      userId: signIn.userId,
      credentialId: signIn.credentialId,
    });
    this.#session = session;
    this.#credentialId = signIn.credentialId;
    this.#staged = signIn.stagedCt === null ? null : signIn;
    setSession(this.store, signIn.userId, { keyId: signIn.keyId, expiresAt: signIn.expiresAt });
    sessionRenewed(this.store);
    this.#userPrefs(signIn.userId);
    const { identity } = this.store.getState().me;
    if (identity === null) setPhase(this.store, 'locked');
    else void this.#settleStaged(identity).catch(() => undefined);
  }

  #userPrefs(userId: string): void {
    this.prefs.forgetRecoveryReminder(userId);
  }

  /** Records whether the last sign-in could unlock with PRF (the `prf_missing` event, 06-web.md section 3.3). */
  notePrf(signIn: SignIn, unlocked: boolean): void {
    setPrfMissing(this.store, !unlocked && signIn.prf === null);
  }

  /**
   * `GET /v1/me` into the store (profile, locale, orgs); returns the body. Reads may overlap (two `org` frames): an
   * answer that arrives after the one of a later read writes nothing, so the profile never goes back to an older state
   * of the hub; a later read that failed leaves the place to the earlier one. Settings saved while the answer was on
   * its way stay, since the answer may be older than the save.
   */
  async loadMe(): Promise<Readonly<Record<string, unknown>>> {
    const generation = this.store.generation;
    const held = this.store.getState().me.profile?.settings;
    this.#profileReads += 1;
    const read = this.#profileReads;
    const me = await this.client.request('GET', '/v1/me');
    if (!isRecord(me) || me.user_id !== this.userId) fail('header_invalid');
    // an answer after a sign-out writes nothing into the next person's store
    if (this.store.generation !== generation || read < this.#profileShown) return me;
    this.#profileShown = read;
    const settings = this.store.getState().me.profile?.settings;
    const saved = settings !== held && settings !== this.#settingsRead;
    const profile = saved ? { ...me, settings } : me;
    if (!saved) this.#settingsRead = me.settings;
    setProfile(this.store, profile);
    setLocale(this.store, settingsLocale(profile));
    setTheme(this.store, settingsTheme(profile));
    return profile;
  }

  /**
   * Unlocks with `identity`: it must carry the public keys the hub registered for this user (`decrypt_failed`
   * otherwise), then logs and wraps of every org are verified (awaited, 06-web.md section 3.4) and the phase is
   * `unlocked`.
   */
  async unlock(identity: Identity): Promise<void> {
    if (await this.#unlock(identity)) await this.#stayOnBrowser(identity);
  }

  /**
   * "Stay signed in" after an unlock (rule E-40): on – this browser's device key keeps `identity` and the session
   * renews itself; off – this browser's entry of the user is deleted (a reload is `locked` as before).
   */
  async #stayOnBrowser(identity: Identity): Promise<void> {
    const userId = this.userId!;
    const device = await this.#device();
    if (device === null) return;
    if (!this.prefs.staySignedIn()) {
      await forgetQuietly(device, userId);
      this.#keep(false);
      return;
    }
    this.#keep(
      await device.remember(userId, identity).then(
        () => true,
        () => false,
      ),
    );
  }

  /**
   * Whether this browser stays signed in, after the settings changed its device-key entry ("Forget on this browser",
   * "Stay signed in on this browser"): on starts the renewal, off stops it (the session then simply ends).
   */
  noteRemembered(on: boolean): void {
    this.#keep(on);
  }

  #keep(on: boolean): void {
    this.#remembered = on;
    if (!on) {
      if (this.#keeping !== null) this.#timer.stop(this.#keeping);
      this.#keeping = null;
      return;
    }
    if (this.#keeping !== null) return;
    this.#keeping = this.#timer.start(() => void this.renewIfDue(), KEEP_CHECK_MS);
    void this.renewIfDue();
  }

  /**
   * The renewal check of a browser that stays signed in (rule E-40, ADR-102): a session another tab renewed or signed
   * in for the same user (IndexedDB) is taken over; when this browser's last renewal is an hour old or the session is
   * about to end, `POST /v1/session/renew` (signed by the still valid key) moves its end and the new end is stored for
   * every tab. One tab at a time (`exclusive`); a failure leaves the session as it is (an ended one shows the usual
   * "Sign in again").
   */
  renewIfDue(): Promise<void> {
    if (!this.#remembered || this.#session === null) return Promise.resolve();
    if (this.#renewing === null) {
      const exclusive = this.#deps.exclusive ?? exclusiveOf(undefined);
      this.#renewing = exclusive(() => this.#renew())
        .catch(() => undefined)
        .finally(() => {
          this.#renewing = null;
        });
    }
    return this.#renewing;
  }

  async #renew(): Promise<void> {
    const persist = this.#deps.persist;
    const stored = await persist.loadSession();
    const userId = this.userId;
    if (stored === null || stored.userId !== userId || this.#session === null) return;
    if (stored.keyId !== this.#session.keyId || stored.expiresAt > this.#session.expiresAt) {
      this.#take(stored);
      sessionRenewed(this.store);
    }
    const now = this.#now();
    if (now - (stored.renewedAt ?? 0) < RENEW_EVERY_MS && stored.expiresAt - now > RENEW_BEFORE_MS) return;
    const body = await this.client.request('POST', '/v1/session/renew', { body: {} });
    if (!isRecord(body) || body.key_id !== stored.keyId) fail('header_invalid');
    const renewed: StoredSession = { ...stored, expiresAt: parseTime(body.expires_at), renewedAt: now };
    // signed out (or in again) while the hub answered: nothing of the old session is stored again
    if (this.#session?.keyId !== stored.keyId) return;
    await persist.saveSession(renewed);
    // signed out (or in again) while the entry was written: the old session neither comes back into memory nor stays
    // stored (a new sign-in's entry is left as it is)
    if (this.#session?.keyId !== stored.keyId) {
      const left = await persist.loadSession().catch(() => null);
      if (left?.keyId === stored.keyId) await persist.clearSession().catch(() => undefined);
      return;
    }
    this.#take(renewed);
    sessionRenewed(this.store);
  }

  /** The unlock itself; false when a sign-out came in between (then nothing of it is in the store). */
  async #unlock(identity: Identity): Promise<boolean> {
    const generation = this.store.generation;
    const me = await this.loadMe();
    if (!sameIdentity(identity, me.identity)) fail('decrypt_failed');
    // an answer after a sign-out writes nothing into the next person's store: no identity, no phase `unlocked`
    if (this.store.generation !== generation) return false;
    setIdentity(this.store, identity);
    const runner = this.#jobs();
    const orgs = meOrgs(me);
    for (const org of orgs) ensureOrg(this.store, org.org_id);
    await Promise.all(orgs.map((org) => runner.trigger('login', org.org_id)));
    if (this.store.generation !== generation) return false;
    setPhase(this.store, 'unlocked');
    this.#startInterval();
    void this.#settleStaged(identity).catch(() => undefined);
    return true;
  }

  /**
   * Settles the key bundle the user's agent staged for the passkey of this sign-in (ADR-5003 section 8): the staged one
   * counts once this client opened it to `identity`, else the one in force is written again. Nobody waits for it; after
   * a refusal the next sign-in with the passkey settles it.
   */
  async #settleStaged(identity: Identity): Promise<void> {
    const signIn = this.#staged;
    this.#staged = null;
    if (signIn === null) return;
    const bundle = await settledBundle(signIn, identity);
    if (bundle === null || this.userId !== signIn.userId) return;
    await this.client.request('PUT', `/v1/me/bundles/${slotOf(signIn)}`, { body: { bundle_ct: bundle } });
  }

  /**
   * The `interval` trigger (06-web.md section 11: catch-up wrapping and pending rotations every 10 minutes) for every
   * org of the profile, while unlocked.
   */
  #startInterval(): void {
    if (this.#interval !== null) return;
    this.#interval = this.#timer.start(() => {
      for (const org of meOrgs(this.store.getState().me.profile)) void this.#jobs().trigger('interval', org.org_id);
    }, INTERVAL_MS);
  }

  #jobs(): JobRunner {
    if (this.#runner === null) {
      const runner = new JobRunner(
        {
          store: this.store,
          client: this.client,
          persist: this.#deps.persist,
          rootKey: this.#deps.rootKey,
          now: this.#now,
          changed: (org) => this.#reader?.retry(org),
          prefs: this.#deps.prefs,
        },
        this.#deps.jobs ?? backgroundJobs(),
      );
      this.#runner = runner;
      this.#reader = new EventReader(this.store, runner);
    }
    return this.#runner;
  }

  /** Uploads the passkey slot of `identity` for the PRF output of `signIn` (`PUT /v1/me/bundles/{slot}`). */
  async uploadPasskeySlot(signIn: SignIn, identity: Identity): Promise<boolean> {
    const bundle = await passkeyBundle(signIn, identity);
    if (bundle === null) return false;
    await this.client.request('PUT', `/v1/me/bundles/${slotOf(signIn)}`, { body: { bundle_ct: bundle } });
    return true;
  }

  /** The recovery slot for an unlock without PRF (`GET /v1/me/bundles/recovery`, no rotation). */
  async recoveryBundle(): Promise<string> {
    const body = await this.client.request('GET', '/v1/me/bundles/recovery');
    if (!isRecord(body) || typeof body.bundle_ct !== 'string') fail('header_invalid');
    return body.bundle_ct;
  }

  /**
   * After `POST /v1/orgs` accepted a prepared org, or `POST /v1/orgs/{org}/log` an `accept` (WEB-08): its log, pinned
   * founder (the verified log's, L3) and head (L9), its keys in memory, the profile reloaded, and it becomes the
   * user's last org.
   */
  async installOrg(prepared: Pick<PreparedOrg, 'org' | 'log' | 'keys'>): Promise<void> {
    const { generation } = this.store;
    if (this.store.getState().me.identity === null) fail('decrypt_failed');
    await keepPin(this.#deps.persist, prepared.org, prepared.log);
    // signed out while the pin was saved: no log and no key may reach the store of the next user
    if (this.store.generation !== generation) fail('decrypt_failed');
    ensureOrg(this.store, prepared.org);
    setLog(this.store, prepared.org, prepared.log);
    addKeys(this.store, prepared.org, prepared.keys);
    this.rememberOrg(prepared.org);
    await this.loadMe();
  }

  /**
   * The org a signed-in user lands in: the last one used on this browser if still a member, else the first that is
   * not private, else the first.
   */
  landingOrg(): string | null {
    const orgs = meOrgs(this.store.getState().me.profile);
    const userId = this.userId;
    const last = userId === null ? null : this.prefs.lastOrg(userId);
    const found = orgs.find((org) => org.org_id === last) ?? orgs.find((org) => !org.private) ?? orgs[0];
    return found?.org_id ?? null;
  }

  rememberOrg(org: string): void {
    const userId = this.userId;
    if (userId !== null) this.prefs.setLastOrg(userId, org);
  }

  /**
   * Makes `org` the active org: its live channel runs (one org at a time, 03-api.md section 5), unless a page still
   * shows another org (`show`), whose channel then runs until its last showing ends. The channel of the org before is
   * stopped first; only then does the new one start, so a switch never holds two streams.
   */
  activate(org: string): void {
    setActiveOrg(this.store, org);
    if (this.store.getState().session.phase === 'unlocked') this.rememberOrg(org);
    // a showing still running keeps its channel (the shell activates the landing org on the way to the orchestrator
    // page); the active org's channel runs once the last showing ended (`show`)
    this.#connect(this.shownOrg ?? org);
  }

  /**
   * Shows `org` on a page that belongs to no organization (the hosted orchestrator, ADR-320, ADR-763): its live channel
   * runs, but the active org - the org switcher, the remembered org and every section of the active org - stays as
   * the user chose it. Every call is a showing of its own (the shell and the page may show the same org at once); the
   * returned function ends only this one. While another showing is left, its org's channel runs; after the last one
   * the channel of the active org runs again, unless the page that follows made an org active or showed one
   * meanwhile, so leaving to that org never starts a second stream in between.
   */
  show(org: string): () => void {
    const showing = { org };
    this.#showings = [...this.#showings, showing];
    this.#connect(org);
    return () => {
      if (!this.#showings.includes(showing)) return;
      this.#showings = this.#showings.filter((item) => item !== showing);
      const left = this.#showings.at(-1);
      if (left !== undefined) {
        this.#connect(left.org);
        return;
      }
      // after the navigation's effects: a page of the org path that follows has activated its org by then
      queueMicrotask(() => {
        const active = this.store.getState().session.activeOrg;
        if (this.#showings.length === 0 && active !== null) this.#connect(active);
      });
    };
  }

  /** The org a page shows without making it the active one (`show`; the newest showing), else null. */
  get shownOrg(): string | null {
    return this.#showings.at(-1)?.org ?? null;
  }

  /** Runs the live channel of `org` (one org at a time); nothing while it already runs or the identity is locked. */
  #connect(org: string): void {
    if (this.#live?.org === org || this.store.getState().session.phase !== 'unlocked') return;
    const stopped = this.#stopLive();
    const start = this.#deps.live ?? connectLive;
    const wiring: LiveWiring = {
      store: this.store,
      client: this.client,
      runner: this.#jobs(),
      reader: this.#reader!,
      persist: this.#deps.persist,
      org,
      share: this.#deps.share ?? null,
      user: this.userId!,
      ...(this.#browsers !== null && {
        browsers: this.#browsers.sessions(org),
        browserKbps: this.#browsers.kbps(org),
      }),
      monitoring: this.#monitoring.has(org),
      onFrame: (type, data) => {
        if (this.#browsers?.dispatch(type, data) === true) return;
        applyFrame(this.store, type, data, this.#now());
        // the unique name of the org was set, changed or removed (ADR-2813): only `GET /v1/me` names it
        if (type === 'org') void this.loadMe().catch(() => null);
        // the bulk events of the open views were not pulled after `resync`: they read their newest page
        if (type === 'resync') refreshShown(this.store);
      },
    };
    const connection = stopped.then(() => start(wiring)).catch(() => null);
    this.#live = { org, connection };
    setLiveOrg(this.store, org);
  }

  /**
   * The watched browsers of this session (live `browser_action` and `browser_live` frames of the active org's channel,
   * at most three sessions; the newest win): `create` makes the list on first use, with the function that hands its
   * changes to the channel.
   */
  browserWatches(create: (changed: () => void) => BrowserWatchList): BrowserWatchList {
    this.#browsers ??= create(() => this.#syncBrowsers());
    return this.#browsers;
  }

  #syncBrowsers(): void {
    const live = this.#live;
    if (live === null) return;
    const sessions = this.#browsers!.sessions(live.org);
    const kbps = this.#browsers!.kbps(live.org);
    void live.connection.then((connection) => connection?.channel.setBrowsers(sessions, kbps));
  }

  /**
   * Opens a monitoring view of `org`: the live channel of the active org requests `metrics` frames while at least one
   * view of it is open. The returned function closes this view.
   */
  watchMonitoring(org: string): () => void {
    this.#monitoring.set(org, (this.#monitoring.get(org) ?? 0) + 1);
    this.#syncMonitoring();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const left = this.#monitoring.get(org)! - 1;
      if (left > 0) this.#monitoring.set(org, left);
      else this.#monitoring.delete(org);
      this.#syncMonitoring();
    };
  }

  #syncMonitoring(): void {
    const live = this.#live;
    if (live === null) return;
    const on = this.#monitoring.has(live.org);
    void live.connection.then((connection) => connection?.channel.setMonitoring(on));
  }

  /** What the Browser tab needs (`core/browser/watch.ts`): store, client, the reader without storage, and the watches. */
  get browser(): BrowserContext {
    return {
      store: this.store,
      client: this.client,
      read: async (org, scopeId, items) => {
        this.#jobs();
        const reader = this.#reader!;
        const entries = [];
        for (const item of items) {
          entries.push(
            await reader.read({
              org,
              scopeId,
              scopeSeq: item.scope_seq,
              receivedAt: item.received_at,
              event: item.event,
              status: 'pending',
              code: null,
              header: null,
              body: null,
            }),
          );
        }
        return entries;
      },
      watches: (create) => this.browserWatches(create),
    };
  }

  /** Stops the live channel; settles once it stopped (at once without one). */
  #stopLive(): Promise<void> {
    const live = this.#live;
    this.#live = null;
    setLiveOrg(this.store, null);
    return live === null ? Promise.resolve() : live.connection.then((connection) => connection?.stop());
  }

  /** What the task flows need (`core/tasks`): store, client, the log job and the event reader of this session. */
  get tasks(): TasksContext {
    return {
      store: this.store,
      client: this.client,
      now: this.#now,
      refreshLog: (org) => this.#jobs().trigger('log', org),
      ingest: (org, scopeId, items, each) => {
        this.#jobs();
        return this.#reader!.ingest(org, scopeId, items, each === undefined ? {} : { each });
      },
    };
  }

  /** `PUT /v1/me/settings` with a new locale (model settings unchanged; without `fallback` the hub keeps the stored
   * fallback settings, ADR-081 section 1). */
  async saveLocale(locale: Locale): Promise<void> {
    const profile = this.store.getState().me.profile;
    const settings = isRecord(profile?.settings) ? profile.settings : {};
    const body = {
      model_access: typeof settings.model_access === 'string' ? settings.model_access : 'auto',
      model_id: typeof settings.model_id === 'string' ? settings.model_id : null,
      locale,
    };
    const generation = this.store.generation;
    const saved = await this.client.request('PUT', '/v1/me/settings', { body });
    // an answer after a sign-out writes nothing into the next person's store
    if (this.store.generation !== generation) return;
    // the settings alone change: a profile read meanwhile (a new unique name, ADR-2813) stays
    setProfile(this.store, { ...this.store.getState().me.profile, settings: isRecord(saved) ? saved : body });
    setLocale(this.store, locale);
  }

  /** `PUT /v1/me/settings` with a new theme (06-web.md section 12.3a; ADR-906 section 10, WM-04): the stored model
   * settings unchanged, `locale` the one the interface shows. The hub's answer is what the client then shows: an
   * answer that does not carry the theme sent is `unavailable`, and nothing changes. */
  async saveTheme(theme: ThemeChoice, locale: Locale): Promise<void> {
    const profile = this.store.getState().me.profile;
    const settings = isRecord(profile?.settings) ? profile.settings : {};
    const body = {
      model_access: typeof settings.model_access === 'string' ? settings.model_access : 'auto',
      model_id: typeof settings.model_id === 'string' ? settings.model_id : null,
      locale,
      theme,
    };
    const generation = this.store.generation;
    const saved = await this.client.request('PUT', '/v1/me/settings', { body });
    if (!isRecord(saved) || saved.theme !== theme) throw new HubError('unavailable', 200);
    // an answer after a sign-out writes nothing into the next person's store
    if (this.store.generation !== generation) return;
    // the settings alone change, as in `saveLocale`
    setProfile(this.store, { ...this.store.getState().me.profile, settings: saved });
    setLocale(this.store, locale);
    setTheme(this.store, theme);
  }

  async #clear(): Promise<void> {
    if (this.#interval !== null) this.#timer.stop(this.#interval);
    this.#interval = null;
    this.#keep(false);
    void this.#stopLive();
    this.#runner?.stop();
    this.#runner = null;
    this.#reader = null;
    this.#session = null;
    this.#credentialId = null;
    this.#staged = null;
    await this.#deps.persist.clearSession().catch(() => undefined);
    this.store.reset();
  }

  /**
   * Sign-out (06-web.md section 2.6): the hub ends the session (best effort), this browser's device-key entry of the
   * user is deleted (rule E-40: nothing keeps the browser signed in any more), then everything local is cleared.
   */
  async signOut(): Promise<void> {
    const userId = this.userId;
    if (this.#session !== null) await this.client.request('POST', '/v1/session/end', { body: {} }).catch(() => null);
    const device = userId === null ? null : await this.#device();
    if (device !== null) await forgetQuietly(device, userId!);
    await this.#clear();
    setPhase(this.store, 'anonymous');
  }
}
