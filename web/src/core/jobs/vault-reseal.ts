// Job: re-sealing the user's personal vault items (ADR-904 S1e, ADR-101; 06-web.md section 11). A `CK` rotation of the
// web client re-seals the personal items right after it (`credentials/rotation.ts`); this job repeats it on sign-in and
// on its interval for what that step or a rotation of an older browser left under an older epoch
// (`resealPersonalVault`: same ID, kind, body and expiry, version + 1, author the user; only items the user or a
// current agent of the user wrote - an item of a former agent is left for the agent tool's `credentials rotate`,
// which re-signs under its narrow rule, ADR-082 section 9.14). Like the credential re-wrap it acts only in the queue of the
// first verified org (`CK` belongs to the user) and runs serialized with it (`exclusive`). Items of a workgroup or an
// organization are not touched: their key is the collection's, not `CK`. The vault module is imported when a run needs
// it (not part of the first load, 06-web.md section 12.2).
import type { RequestsContext } from '../requests/client';
import { exclusive, verifiedLogs } from './credential-rewrap';
import { current, type JobContext, type JobRegistration, type JobRun } from './index';

/** One run (module comment); returns how many items were re-sealed (null when this queue does not act). */
export async function resealVault(context: JobContext, run: JobRun): Promise<number | null> {
  if (verifiedLogs(context.store)[0]?.state.org !== run.org) return null;
  const requests: RequestsContext = { store: context.store, client: context.client, now: context.now };
  return exclusive(context.store, async () => {
    if (!current(context, run)) return 0;
    // loaded when the job runs, so the vault code stays out of the first load (06-web.md section 12.2)
    return import('../vault/items').then(async (vault) => (await vault.resealPersonalVault(requests)).resealed);
  });
}

export const job: JobRegistration = {
  name: 'vault-reseal',
  order: 37,
  triggers: ['login', 'interval'],
  run: async (context: JobContext, run: JobRun) => {
    await resealVault(context, run);
  },
};
