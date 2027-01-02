// CON-02 (log part, TypeScript side) and CON-03: the log vectors of contracts/vectors/ (`log*.json`,
// `platform-log.json`, CRY-02) checked against src/core/log. `LogContext` is the TypeScript twin of
// `agent_hub.log.vectors.Context`: it resolves the log references of a vector file (`{"log": {name, count}}`,
// `{"platform": {name, count, root}}`) and runs the operations the negative vectors name.
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import { unwrapKey } from '../../../src/core/crypto/wrap';
import { parseTime } from '../../../src/core/encoding/time';
import { CryptoError } from '../../../src/core/crypto/errors';
import { Secret } from '../../../src/core/crypto/secret';
import { checkExtends, LOG_TYPES, PLATFORM_TYPES } from '../../../src/core/log/entries';
import * as catchup from '../../../src/core/log/catchup';
import * as events from '../../../src/core/log/events';
import * as platform from '../../../src/core/log/platform';
import * as rotation from '../../../src/core/log/rotation';
import { NO_ROSTER, type OrgState, type Roster } from '../../../src/core/log/state';
import * as verify from '../../../src/core/log/verify';
import * as wraps from '../../../src/core/log/wraps';
import { Mismatch, type Outcome, runChecks, same, VECTOR_FILES } from '../crypto/vector-suite';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- vector files are untyped JSON
type Any = any;

/** The log vector files (contracts/vectors/README.md, "Log vectors"). */
export const LOG_CONSUMED = ['log', 'log-events', 'log-rotation', 'log-wraps', 'platform-log'];

const time = (value: Any): number | null => (value ? parseTime(value) : null);

/** The logs of one vector file and the operations that resolve references into them. */
export class LogContext {
  readonly ops: Record<string, (a: Any) => Promise<unknown>>;

  constructor(readonly logs: Record<string, unknown[]>) {
    this.ops = {
      verify_log: async (a) => verify.verifyLog(this.entries(a), a.founder, await this.platform(a)),
      append_log: async (a) =>
        verify.appendEntries(await this.log(a), a.append, a.founder, {
          platform: await this.platform(a),
          now: time(a.now),
          platformAccess: a.platform_access ?? false,
        }),
      check_extends: async (a) => checkExtends(a.head, this.entries(a)),
      require_lh: async (a) => verify.requireLh(await this.log(a), a.lh),
      verify_platform_log: async (a) => platform.verifyPlatformLog(this.entries(a), a.root),
      append_platform_log: async (a) =>
        platform.appendPlatform(await platform.verifyPlatformLog(this.entries(a), a.root), a.append, a.root),
      check_batch: async (a) =>
        rotation.checkBatch(await this.log(a), a.append, a.wraps, a.wrapped_by, {
          platform: await this.platform(a),
          now: parseTime(a.now),
          platformAccess: a.platform_access ?? false,
          excluded: a.excluded ?? [],
          roster: await this.roster(a),
        }),
      check_wrap: async (a) =>
        wraps.checkWrap(
          a.wrap,
          a.wrapped_by,
          await this.log(a),
          a.excluded ?? [],
          a.require_active ?? false,
          await this.roster(a),
        ),
      check_cred_wrap: async (a) =>
        wraps.checkCredWrap(a.wrap, a.wrapped_by, await this.logsOf(a), a.current_epoch, a.excluded ?? []),
      cred_readers: async (a) =>
        [
          ...wraps.credReaders(
            (await this.logsOf(a)).map((log) => log.state),
            a.owner,
          ),
        ].sort(),
      revoked_agents: async (a) => [...wraps.revokedAgents((await this.logsOf(a)).map((log) => log.state))].sort(),
      check_event: async (a) =>
        events.checkEvent(a.event, await this.log(a), {
          sessionDevice: a.session_device ?? null,
          excluded: a.excluded ?? [],
          support: await this.authors(a),
        }),
      check_event_hub: async (a) =>
        events.checkEventHub(
          a.event,
          await this.log(a),
          parseTime(a.now),
          time(a.rotated_at),
          a.session_device ?? null,
          a.excluded ?? [],
          await this.roster(a),
          a.session_starter ?? null,
        ),
      check_replay: async (a) => events.checkReplay(a.stored, a.incoming),
    };
  }

  /** The prefix `args.log` followed by `args.entries`. */
  entries(args: Any): unknown[] {
    return [...this.logs[args.log.name]!.slice(0, args.log.count), ...(args.entries ?? [])];
  }

  /** The verified platform state named by `args.platform`, if any. */
  async platform(args: Any): Promise<platform.PlatformState | null> {
    const ref = args.platform;
    if (!ref) return null;
    return (await platform.verifyPlatformLog(this.logs[ref.name]!.slice(0, ref.count), ref.root)).state;
  }

  /** The support roster of the platform state of `args` (ADR-096), empty without one. */
  async roster(args: Any): Promise<Roster> {
    return (await this.platform(args))?.supportRoster() ?? NO_ROSTER;
  }

  /** The support authors (history) of the platform state of `args` (ADR-096), empty without one. */
  async authors(args: Any): Promise<Roster> {
    return (await this.platform(args))?.supportAuthors() ?? NO_ROSTER;
  }

  /** The verified membership log of `args`. */
  async log(args: Any): Promise<verify.VerifiedLog> {
    return verify.verifyLog(this.entries(args), args.founder, await this.platform(args));
  }

  /** The verified logs of `args.logs` (each `{log, founder}`), else the one log of `args`. */
  async logsOf(args: Any): Promise<verify.VerifiedLog[]> {
    if (!args.logs) return [await this.log(args)];
    return Promise.all(args.logs.map((ref: Any) => this.log(ref)));
  }

  /** Runs `op(args)` and returns the code it fails with (null if it succeeds; other errors propagate). */
  async refusal(op: string, args: Any): Promise<string | null> {
    try {
      await this.ops[op]!(args);
    } catch (error) {
      if (error instanceof CryptoError) return error.code;
      throw error;
    }
    return null;
  }
}

export interface Check {
  readonly name: string;
  readonly run: () => Promise<void>;
}

const file = (name: string): Any => VECTOR_FILES[name];
const contextOf = (name: string) => new LogContext(file(name).logs);

/** One check per negative vector of every log file. */
export function logNegativeChecks(): Check[] {
  return LOG_CONSUMED.flatMap((name) =>
    (file(name).invalid as Any[]).map((vector) => ({
      name: `${name}: invalid ${vector.op}:${vector.name}`,
      run: async () => {
        const ctx = contextOf(name);
        if (!Object.hasOwn(ctx.ops, vector.op)) throw new Mismatch(`unknown op ${vector.op}`);
        same(await ctx.refusal(vector.op, vector.args), vector.error, `${vector.op}:${vector.name}`);
      },
    })),
  );
}

const slots = (items: Any[]) => items.map((item) => wraps.slotOf(item));

const POSITIVE: Record<string, (data: Any) => Promise<void>> = {
  log: async (data) => {
    const ctx = new LogContext(data.logs);
    const log = await ctx.log({ ...data.valid, founder: data.founder });
    same(
      log.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.valid.heads,
      'heads',
    );
    same(
      log.states.map((s) => s.projection()),
      data.valid.projections,
      'projections',
    );
    const admitted = await ctx.log({ ...data.admit_valid, founder: data.founder });
    const from = data.valid.heads.length;
    same(
      admitted.states.slice(from).map((s) => ({ seq: s.seq, hash: s.head })),
      data.admit_valid.heads,
      'admit heads',
    );
    same(
      admitted.states.slice(from).map((s) => s.projection()),
      data.admit_valid.projections,
      'admit projections',
    );
    const orgwide = await ctx.log({ ...data.orgwide, founder: data.founder });
    // ADR-082: agents as sub-principals of their users (agent_add, the agent member of genesis/accept)
    const agents = await ctx.log({ ...data.agents_valid, founder: data.founder });
    same(
      agents.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.agents_valid.heads,
      'agents heads',
    );
    same(
      agents.states.map((s) => s.projection()),
      data.agents_valid.projections,
      'agents projections',
    );
    // ADR-432: several agents of one user (`alongside`), the revocation of one of them, the old form still replacing;
    // the revoked agents and the credential readers (by user) of its final state
    const alongside = await ctx.log({ ...data.alongside_valid, founder: data.founder });
    same(
      alongside.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.alongside_valid.heads,
      'alongside heads',
    );
    same(
      alongside.states.map((s) => s.projection()),
      data.alongside_valid.projections,
      'alongside projections',
    );
    same([...wraps.revokedAgents([alongside.state])].sort(), data.alongside_valid.revoked_agents, 'alongside revoked');
    for (const [user, readers] of Object.entries(data.alongside_valid.cred_readers as Record<string, string[]>)) {
      same([...wraps.credReaders([alongside.state], user)].sort(), readers, `alongside cred readers ${user}`);
    }
    // a second org of the same user: an older agent added there by the user, below a sibling that added itself
    const alongsideOther = await ctx.log({ ...data.alongside_valid.other, founder: data.founder });
    same(
      alongsideOther.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.alongside_valid.other.heads,
      'alongside other heads',
    );
    same(
      [...wraps.revokedAgents([alongside.state, alongsideOther.state])].sort(),
      data.alongside_valid.other.revoked_agents,
      'alongside other revoked',
    );
    // an agent of the older form that comes back `alongside` keeps its mark: the agent it replaced stays superseded
    const returning = await ctx.log({ ...data.alongside_valid.returning, founder: data.founder });
    same(
      returning.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.alongside_valid.returning.heads,
      'alongside returning heads',
    );
    same(
      [...wraps.revokedAgents([returning.state])].sort(),
      data.alongside_valid.returning.revoked_agents,
      'alongside returning revoked',
    );
    // agents added `alongside` that come back `alongside` keep that mark: neither supersedes the other
    const rejoining = await ctx.log({ ...data.alongside_valid.rejoining, founder: data.founder });
    same(
      rejoining.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.alongside_valid.rejoining.heads,
      'alongside rejoining heads',
    );
    same(
      [...wraps.revokedAgents([rejoining.state])].sort(),
      data.alongside_valid.rejoining.revoked_agents,
      'alongside rejoining revoked',
    );
    same(data.alongside_valid.rejoining.revoked_agents, [], 'alongside rejoining none revoked');
    // ADR-4880: the kind of access of the agents, named by the certificate or stated by the user
    const access = await ctx.log({ ...data.access_valid, founder: data.founder });
    same(
      access.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.access_valid.heads,
      'access heads',
    );
    same(
      access.states.map((s) => s.projection()),
      data.access_valid.projections,
      'access projections',
    );
    // ADR-5003: agents that other agents confirmed; they end with any agent between them and the user, in every log
    const chain = await ctx.log({ ...data.chain_valid, founder: data.founder });
    same(
      chain.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.chain_valid.heads,
      'chain heads',
    );
    same(
      chain.states.map((s) => s.projection()),
      data.chain_valid.projections,
      'chain projections',
    );
    const elsewhere = await ctx.log({ ...data.chain_valid.other, founder: data.founder });
    const revoked = (...states: OrgState[]) => [...wraps.revokedAgents(states)].sort();
    same(revoked(chain.states[5]!, elsewhere.state), data.chain_valid.other.before, 'chain before the removal');
    same(revoked(chain.state, elsewhere.state), data.chain_valid.other.after, 'chain after the removal');
    same(revoked(elsewhere.state), data.chain_valid.other.alone, 'chain of the other org alone');
    // ADR-096: releases to support (read, write, revoked with rotation, archived)
    const support = await ctx.log({ ...data.support_valid, founder: data.founder });
    same(
      support.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.support_valid.heads,
      'support heads',
    );
    same(
      support.states.map((s) => s.projection()),
      data.support_valid.projections,
      'support projections',
    );
    same(support.state.supportRelease(support.state.defaultWg), null, 'support release of the default workgroup');
    same(
      [...support.state.support.values()].map(([access]) => access),
      [...support.state.support.keys()].map(() => 'write'),
      'support releases at the head',
    );
    same(Object.hasOwn(data.support_valid.projections[7], 'support'), false, 'no release yet');
    same(data.support_valid.projections[8].support[0].access, 'read', 'first release');
    const all = [
      ...data.logs.access,
      ...log.entries,
      ...admitted.entries,
      ...orgwide.entries,
      ...agents.entries,
      ...alongside.entries,
      ...support.entries,
    ];
    const types = new Set(all.map((entry) => entry.body.type));
    same([...types].sort(), [...LOG_TYPES].sort(), 'every entry type');
    // ADR-075: a device assigned to the organization reads every workgroup, also a later one; ending the
    // organization assignment keeps its explicit assignment; `remove` ends both
    same(
      orgwide.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.orgwide.heads,
      'orgwide heads',
    );
    same(
      orgwide.states.map((s) => s.projection()),
      data.orgwide.projections,
      'orgwide projections',
    );
    same(
      orgwide.states.map((s, i) =>
        Object.fromEntries(Object.keys(data.orgwide.device_wgs[i]).map((device) => [device, s.deviceWgs(device)])),
      ),
      data.orgwide.device_wgs,
      'orgwide device workgroups',
    );
    const device = String(orgwide.entries[4]!.body.device);
    const created = orgwide.states[5]!;
    same(created.orgAssigned(device), true, 'org assigned');
    same(created.canRead(device, 'wg', created.defaultWg), true, 'org device reads the default workgroup');
    same(created.canRead(device, 'wg', String(orgwide.entries[5]!.body.wg)), true, 'org device reads a later one');
    same(orgwide.states[6]!.orgAssigned(device), false, 'org assignment ended');
    same(orgwide.states[6]!.assigned(device, String(orgwide.entries[1]!.body.wg)), true, 'explicit stays');
    // ADR-471 (E-50): a certified platform device joins the organization by itself, until an admin takes it out
    const joined = await ctx.log({ ...data.platform_join, founder: data.founder });
    same(
      joined.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.platform_join.heads,
      'platform join heads',
    );
    same(
      joined.states.map((s) => s.projection()),
      data.platform_join.projections,
      'platform join projections',
    );
    same(
      joined.states.map((s, i) =>
        Object.fromEntries(Object.keys(data.platform_join.device_wgs[i]).map((dev) => [dev, s.deviceWgs(dev)])),
      ),
      data.platform_join.device_wgs,
      'platform join device workgroups',
    );
    const joinBody = joined.entries[2]!.body;
    same(verify.platformJoin(joined.states[1]!, joinBody), true, 'joins by itself');
    same(verify.platformJoin(joined.states[2]!, joinBody), false, 'not while it is assigned');
    same(verify.platformJoin(joined.states[8]!, joinBody), true, 'again after an admin took it out');
    same(joined.entries[9]!.body.by, joinBody.device, 'joined again by itself');
    same(joined.states[9]!.member(String(joinBody.device)), joined.states[8]!.member(String(joinBody.device)), 'same');
    same(verify.platformJoin(joined.states[11]!, joinBody), false, 'never after an admin assigned it');
    same(joined.states[3]!.orgAssigned(String(joinBody.device)), true, 'joined device assigned to the org');
    for (const item of data.extends) await checkExtends(item.head, ctx.entries(item));
    for (const item of data.excluded) {
      const state = (await ctx.platform(item))!;
      same(state.excluded((await ctx.log({ ...item, founder: data.founder })).state), item.excluded, 'excluded');
    }
    const lhLog = await ctx.log({ log: data.lh.log, founder: data.founder, platform: data.valid.platform });
    for (const item of data.lh.needs_refresh) same(verify.needsRefresh(lhLog, item.lh), item.refresh, 'needs refresh');
  },
  'platform-log': async (data) => {
    const log = await platform.verifyPlatformLog(data.logs.platform, data.root);
    same(
      log.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.valid.heads,
      'platform heads',
    );
    same(
      log.states.map((s) => s.projection()),
      data.valid.projections,
      'platform projections',
    );
    // a device certified with three counters; the log above holds the former form (VM-SLOTS)
    const three = await platform.verifyPlatformLog(data.three_counters.entries, data.root);
    same(
      three.states.map((s) => ({ seq: s.seq, hash: s.head })),
      data.three_counters.heads,
      'platform heads with three counters',
    );
    same(
      three.states.map((s) => s.projection()),
      data.three_counters.projections,
      'platform projections with three counters',
    );
    same([...new Set(log.entries.map((e) => e.body.type))].sort(), [...PLATFORM_TYPES].sort(), 'platform types');
    for (const item of data.valid.platform_access) {
      same(log.states[item.count - 1]!.platformAccess(item.org, item.private), item.access, 'platform access');
    }
  },
  'log-rotation': async (data) => {
    const ctx = new LogContext(data.logs);
    const seen = new Set<string>();
    for (const item of data.cases) {
      const args = { log: item.log, founder: data.founder, platform: data.platform };
      const before = await ctx.log(args);
      const after = await verify.apply(before.state, item.entry, data.founder, { platform: await ctx.platform(args) });
      same(rotation.entrySubject(item.entry.body), item.subject, `subject ${item.name}`);
      same(rotation.asJson(rotation.requiredSet(before.state, after, item.subject)), item.required, item.name);
      seen.add(item.entry.body.type);
    }
    for (const type of [
      'remove',
      'ungrant',
      'device_unassign',
      'device_unassign_org',
      'accept',
      'grant',
      'role',
      'rotate',
      'wg_create',
    ]) {
      same(seen.has(type), true, `rotation case ${type}`);
    }
    const results = new Map<string, rotation.BatchResult>();
    for (const item of data.batches) {
      const result = (await ctx.ops.check_batch!(item.args)) as rotation.BatchResult;
      same(rotation.asJson(result.required), item.required, 'batch R');
      same(rotation.asJson(result.log.state.pending), item.pending, 'batch pending');
      same(result.log.head, item.head, 'batch head');
      results.set(item.name, result);
    }
    // ADR-096: a revocation owes the rotation of the workgroup; a grant wraps to the support persons
    same(results.get('support_revoke_with_rotation')!.required.size > 0, true, 'support revoke R');
    same(results.get('support_grant_with_wraps_to_support')!.wraps.length, 2, 'support grant wraps');
    same(results.get('support_grant_with_wraps_to_support')!.required.size, 0, 'support grant R');
  },
  'log-wraps': async (data) => {
    const ctx = new LogContext(data.logs);
    const kemOf = new Map(Object.values<Any>(data.identities).map((who) => [who.id, who.kem_sk]));
    let opened = 0;
    const opens = async (wrap: Any) => {
      const expected = data.scope_keys[`${wrap.scope}/${wrap.scope_id}/${wrap.epoch}`];
      if (expected === undefined) return; // the file lists the keys of the wraps it seals itself
      const target = { scope: wrap.scope, scope_id: wrap.scope_id, epoch: wrap.epoch, recipient: wrap.recipient_id };
      const key = await unwrapKey(await x25519KeyPair(b64uDecode(kemOf.get(wrap.recipient_id))), target, wrap.wrap);
      same(key.reveal(b64uEncode), expected, 'unwrapped key');
      opened += 1;
    };
    const wrapSection = async (section: Any, what: string) => {
      for (const item of section.valid) {
        await ctx.ops.check_wrap!(item.args);
        await opens(item.args.wrap);
      }
      for (const item of section.cred_valid) {
        await ctx.ops.check_cred_wrap!(item.args);
        await opens(item.args.wrap);
      }
      const ref = section.catch_up.log ? { log: section.catch_up.log, founder: data.founder } : section.valid[0].args;
      const log = await ctx.log(ref);
      const existing = slots(section.catch_up.existing);
      for (const plan of section.catch_up.plans) {
        const missing = catchup.missingWraps(log, plan.wrapper, existing, plan.excluded);
        same(missing.map(wraps.slotJson), plan.missing, `${what}catch-up ${plan.wrapper}`);
      }
      // admins reading by inheritance get every epoch (ADR-058 section 2); the browser confirms exactly these slots
      const adminLog = await ctx.log({ log: section.admin_catch_up.log, founder: data.founder });
      const adminExisting = slots(section.admin_catch_up.existing);
      for (const plan of section.admin_catch_up.plans) {
        const missing = catchup.missingWraps(adminLog, plan.wrapper, adminExisting, plan.excluded);
        same(missing.map(wraps.slotJson), plan.missing, `${what}admin catch-up ${plan.wrapper}`);
        const offered = plan.missing.map(wraps.slotOf);
        const confirmed = catchup
          .confirmedSlots(adminLog, plan.wrapper, offered, plan.excluded)
          .concat(offered.filter((slot: wraps.WrapSlot) => catchup.compatSkip(adminLog.state, plan.wrapper, slot)))
          .sort(wraps.compareSlots);
        same(confirmed.map(wraps.slotJson), plan.missing, `${what}admin catch-up confirmed ${plan.wrapper}`);
      }
      const credExisting = slots(section.cred_catch_up.existing);
      for (const plan of section.cred_catch_up.plans) {
        const missing = catchup.missingCredWraps([log], plan.owner, plan.wrapper, plan.current_epoch, credExisting);
        same(missing.map(wraps.slotJson), plan.missing, `${what}cred catch-up ${plan.wrapper}`);
      }
    };
    await wrapSection(data, '');
    same(opened >= data.valid.length, true, 'wraps opened to the vector keys');
    // ADR-082: agents receive what their users receive; revoked agents and the consent of their joins
    await wrapSection(data.agents, 'agents ');
    for (const item of data.agents.cred_readers) {
      same(await ctx.ops.cred_readers!(item), item.readers, 'cred readers');
    }
    for (const item of data.agents.revoked_agents) {
      same(await ctx.ops.revoked_agents!(item), item.revoked, 'revoked agents');
    }
    // only its user (or the agent itself) revokes an agent everywhere; catch-up after a rejoin
    const revocation = data.agents.revocation;
    for (const item of revocation.cred_readers) {
      same(await ctx.ops.cred_readers!(item), item.readers, 'revocation cred readers');
    }
    for (const item of revocation.revoked_agents) {
      same(await ctx.ops.revoked_agents!(item), item.revoked, 'revocation revoked agents');
    }
    for (const item of revocation.cred_valid) await ctx.ops.check_cred_wrap!(item.args);
    const rejoinLog = await ctx.log({ log: revocation.rejoin_catch_up.log, founder: data.founder });
    const rejoinExisting = slots(revocation.rejoin_catch_up.existing);
    for (const plan of revocation.rejoin_catch_up.plans) {
      const missing = catchup.missingWraps(rejoinLog, plan.wrapper, rejoinExisting, plan.excluded);
      same(missing.map(wraps.slotJson), plan.missing, `rejoin catch-up ${plan.wrapper}`);
      const confirmed = catchup.confirmedSlots(rejoinLog, plan.wrapper, missing, plan.excluded);
      same(confirmed.map(wraps.slotJson), plan.missing, `rejoin catch-up confirmed ${plan.wrapper}`);
    }
    // ADR-096: wraps to the support persons of a released workgroup, every epoch; catch-up with the roster
    for (const item of data.support.valid) {
      const slot = (await ctx.ops.check_wrap!(item.args)) as wraps.WrapSlot;
      same(slot.recipient, item.args.wrap.recipient_id, `support wrap ${item.name}`);
      await opens(item.args.wrap);
    }
    const plans = data.support.catch_up;
    const supportArgs = { log: plans.log, founder: data.founder, platform: plans.platform };
    const supportLog = await ctx.log(supportArgs);
    const roster = await ctx.roster(supportArgs);
    const supportExisting = slots(plans.existing);
    for (const plan of plans.plans) {
      const missing = catchup.missingWraps(supportLog, plan.wrapper, supportExisting, plan.excluded, roster);
      same(missing.map(wraps.slotJson), plan.missing, `support catch-up ${plan.wrapper}`);
    }
    same(plans.plans[3].missing, [], 'a support person wraps nothing');
    same((await ctx.roster({})).size, 0, 'no roster without a platform state');
    same((await ctx.authors({})).size, 0, 'no authors without a platform state');
  },
  'log-events': async (data) => {
    const ctx = new LogContext(data.logs);
    for (const item of data.valid) {
      const log = await ctx.log(item.args);
      const opened = await events.openCheckedEvent(item.args.event, log, Secret.of(b64uDecode(item.scope_key)), {
        sessionDevice: item.args.session_device ?? null,
        excluded: item.args.excluded ?? [],
      });
      same(opened.checked.header.id, item.args.event.header.id, `event ${item.name}`);
    }
    for (const item of data.hub_valid) await ctx.ops.check_event_hub!(item.args);
    // ADR-082: events authored by agents with their users' rights
    for (const item of data.agents.valid) {
      const log = await ctx.log(item.args);
      const opened = await events.openCheckedEvent(item.args.event, log, Secret.of(b64uDecode(item.scope_key)), {
        sessionDevice: item.args.session_device ?? null,
        excluded: item.args.excluded ?? [],
      });
      same(opened.checked.header.id, item.args.event.header.id, `agent event ${item.name}`);
    }
    for (const item of data.agents.hub_valid) await ctx.ops.check_event_hub!(item.args);
    // ADR-096: events of support persons in a workgroup released to support
    for (const item of data.support.valid) {
      const log = await ctx.log(item.args);
      const opened = await events.openCheckedEvent(item.args.event, log, Secret.of(b64uDecode(item.scope_key)), {
        sessionDevice: item.args.session_device ?? null,
        excluded: item.args.excluded ?? [],
        support: await ctx.authors(item.args),
      });
      same(opened.checked.header.id, item.args.event.header.id, `support event ${item.name}`);
    }
    for (const item of data.support.hub_valid) await ctx.ops.check_event_hub!(item.args);
    same(
      [...events.SUPPORT_KINDS].sort(),
      ['prompt', 'whiteboard.delete', 'whiteboard.edit', 'whiteboard.entry'],
      'support kinds',
    );
    same(events.checkReplay(data.replay.stored, data.replay.incoming), data.replay.replayed, 'replay');
    same(data.grace_seconds * 1000, events.GRACE_MS, 'grace');
    same(events.matrix(), data.matrix, 'CON-03 matrix (vector)');
  },
};

/** One check per log file (all positive vectors of that file). */
export function logPositiveChecks(): Check[] {
  return LOG_CONSUMED.map((name) => ({ name: `${name}: positive vectors`, run: () => POSITIVE[name]!(file(name)) }));
}

/** Runs every log check and reports each outcome (the browser entry point of e2e/core-interop.spec.ts). */
export async function runAll(): Promise<Outcome[]> {
  return runChecks([...logPositiveChecks(), ...logNegativeChecks()]);
}
