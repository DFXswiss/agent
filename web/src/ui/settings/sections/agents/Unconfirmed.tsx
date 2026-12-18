// The organizations that wait for the person's confirmation (ADR-082 section 9.1 as amended, `core/org/trust.ts`):
// an agent the user replaced or disconnected had joined them for the user, so their devices get the user's
// credentials again only after the user confirmed each one by name. Each one is listed with its verified name (while
// that name is not known, the row says so and "Confirm" stays disabled: nobody confirms an org shown only by its ID);
// "Confirm" opens a dialog that names the organization again, and only its confirm button signs the `trust` entry. The same
// confirmation in the agent tool: `agent-platform org catch-up --org <org_id> --trust "<org name>"`.
import { useMemo, useState } from 'react';
import { trustOrg, unconfirmedOrgs } from '../../../../core/org/trust';
import { requestErrorCode } from '../../../../core/requests/client';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { DialogActions } from '../../../responsive/Sheet';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

const BUTTON = 'min-h-11 rounded border border-gray-400 px-4';
const PRIMARY = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-60';

function Org({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const directory = useDirectory(org, true);
  const name = directory.orgName;
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const close = () => {
    setOpen(false);
    setFailure(null);
  };
  const confirm = async () => {
    setBusy(true);
    setFailure(null);
    try {
      await trustOrg(app.tasks, org);
      setOpen(false);
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="flex flex-wrap items-center gap-4 py-2" data-testid="agents.unconfirmed.item" data-org={org}>
      <span className="min-w-0 flex-1 break-words font-medium" data-testid="agents.unconfirmed.name">
        {name ?? t('agents.unconfirmed.unnamed')}
      </span>
      <button
        type="button"
        className={`${BUTTON} disabled:opacity-60`}
        onClick={() => setOpen(true)}
        disabled={name === null}
        data-testid="agents.unconfirmed.open"
      >
        {t('agents.unconfirmed.confirm')}
      </button>
      {open && name !== null && (
        <Dialog
          title={t('agents.unconfirmed.dialog.title', { name })}
          testId="agents.unconfirmed.dialog"
          busy={busy}
          onClose={close}
        >
          <p data-testid="agents.unconfirmed.dialog.body">{t('agents.unconfirmed.dialog.body', { name })}</p>
          {failure !== null && (
            <p role="alert" data-testid="agents.unconfirmed.dialog.failed" data-code={failure}>
              {t('agents.unconfirmed.dialog.failed', { reason: reason(failure) })}
            </p>
          )}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              onClick={close}
              disabled={busy}
              data-testid="agents.unconfirmed.dialog.cancel"
            >
              {t('agents.dialog.cancel')}
            </button>
            <button
              type="button"
              className={PRIMARY}
              onClick={() => void confirm()}
              disabled={busy}
              data-testid="agents.unconfirmed.dialog.confirm"
            >
              {t('agents.unconfirmed.dialog.confirm', { name })}
            </button>
          </DialogActions>
        </Dialog>
      )}
    </li>
  );
}

export function Unconfirmed() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgs = useStore((state) => state.orgs, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- recomputed when the logs or the user change
  const list = useMemo(() => unconfirmedOrgs(app.store), [app, orgs, userId]);
  if (list.length === 0) return null;
  return (
    <section className="flex flex-col gap-2" data-testid="agents.unconfirmed">
      <h3 className="text-sm font-semibold text-gray-900">{t('agents.unconfirmed.title')}</h3>
      <p className="text-xs text-gray-500">{t('agents.unconfirmed.about')}</p>
      <ul className="flex flex-col divide-y divide-gray-200">
        {list.map((org) => (
          <Org key={org} org={org} />
        ))}
      </ul>
    </section>
  );
}
