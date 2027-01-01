// The org world of `core/org/trust.ts` (ADR-082 section 9.1 as amended): bob joined ada's org through his agent
// `bobBot` (the agent signed bob's `accept`), the device dev1 reads the default workgroup, and bob re-paired: his
// `agent_add` of `bobBot2` (generation 2) supersedes `bobBot`, so the org waits for bob's explicit confirmation.
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { type LogFields, logBody, signLogEntry } from '../../../src/core/log/entries';
import { appendEntries } from '../../../src/core/log/verify';
import { type Actor, actors, EXPIRES, inviteFor, TS } from '../log/world';
import { orgWorld } from './world';

/** The `agent_add` fields of `agent` for `user`, certified by the user in the form of ADR-082 (the entry replaces the
 *  user's other agents; ADR-432 keeps reading it). */
export async function agentAdd(user: Actor, agent: Actor, gen: number) {
  const pub = agent.identity.public();
  const fields = { agent: agent.id, pub, user: user.id, gen };
  const cert = await signCert(user.identity.sig.privateKey, fields, CERT_VERSION_REPLACING);
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen, cert } satisfies LogFields;
}

/** The world as bob (module comment); `bobBot2` is bob's current agent. */
export async function trustWorld() {
  const [bobBot, bobBot2] = await actors('trust bob bot', 'trust bob bot 2');
  const t = await orgWorld({
    as: 'bob',
    setup: async (world, { ada, bob, dev1 }) => {
      world.add(bobBot!, bobBot2!);
      const secrets = await inviteFor('trust bob');
      await world.batch(ada, [
        {
          type: 'invite',
          invite_id: secrets.inviteId,
          pk_inv: secrets.pkInv,
          kind: 'user',
          role: 'member',
          wgs: {},
          expires: EXPIRES,
        },
      ]);
      const first = await agentAdd(bob, bobBot!, 1);
      const fields: LogFields = {
        type: 'accept',
        invite_id: secrets.inviteId,
        subject: bob.id,
        kind: 'user',
        pub: bob.identity.public(),
        agent: { id: bobBot!.id, pub: first.pub, gen: 1, cert: first.cert },
      };
      const body = logBody({ org: world.org, head: world.log!.head }, bob.id, fields, TS);
      world.log = await appendEntries(
        world.log!,
        [await signLogEntry(body, bobBot!.identity.sig.privateKey, secrets.signing.privateKey)],
        '',
      );
      await world.admitDevice(ada, dev1, [world.defaultWg]);
      await world.batch(bob, [await agentAdd(bob, bobBot2!, 2)]);
    },
  });
  return { ...t, bobBot: bobBot!, bobBot2: bobBot2! };
}
