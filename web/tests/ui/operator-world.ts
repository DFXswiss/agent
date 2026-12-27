// The holder of the platform role `operator` with a granted organization (`operatorOrgs`): the hub's figures of the
// subscriptions are read with the keys of the names, so only after the list of the subscriptions (`useSummary`).
import { ed25519KeyPair } from '../../src/core/crypto/keys';
import { buildPlatformEntries } from '../../src/core/log/entries';
import { appendPlatform } from '../../src/core/log/platform';
import { setProfile } from '../../src/core/store/slices/me';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { OPERATOR_ROLE } from '../../src/core/subscriptions/subscriptions';
import { seed } from '../core/log/world';
import type { TaskWorld } from '../core/tasks/world';

/** Makes the user of `t` that holder, as an admin of the world's organization. */
export async function operatorOf(t: TaskWorld): Promise<void> {
  const root = await ed25519KeyPair(await seed('platform root'));
  const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
  const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
    { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
    { type: 'org_operator_subscriptions', org: t.org, granted: true },
  ]);
  setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
  setProfile(t.store, { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] });
}
