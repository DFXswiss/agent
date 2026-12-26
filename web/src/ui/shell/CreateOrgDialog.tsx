import { useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { createOrg, displayName, prepareOrg, type PreparedOrg } from '../../core/account/genesis';
import { selectOwnName } from '../../core/org/members';
import { SESSION_VM_CPUS_DEFAULT } from '../../core/vmsize';
import { Info, InfoRow } from '../calm/Info';
import { VmCpusSelect } from '../vm/VmCpusSelect';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ActionDialog } from '../screens/members/ActionDialog';
import { useAppEnv } from './context';

export default function CreateOrgDialog({ onClose }: { readonly onClose: () => void }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const navigate = useNavigate();
  const ids = { name: useId(), display: useId() };
  const known = useStore(selectOwnName(app.store.getState().session.activeOrg, app.userId), app.store);
  const [name, setName] = useState('');
  // The own name follows the store until the user edits the field: the dialog may open before the profiles of the
  // active org are read (right after sign-in), and a name copied once would stay empty.
  const [typed, setTyped] = useState<string | null>(null);
  const display = typed ?? known;
  // ADR-1085 D5: the person submits the size of the default workgroup's session VM; the form shows 4 first
  const [sessionVmCpus, setSessionVmCpus] = useState(SESSION_VM_CPUS_DEFAULT);
  const created = useRef('');
  // Prepared once: a retry (lost answer, failed install) sends the identical body and the hub answers `replayed`;
  // a changed name prepares a new org.
  const prepared = useRef<{ key: string; org: PreparedOrg } | null>(null);
  const run = async () => {
    const { identity, userId } = app.store.getState().me;
    setTyped(display);
    const key = `${name}\n${display}\n${sessionVmCpus}`;
    if (prepared.current?.key !== key)
      prepared.current = {
        key,
        org: await prepareOrg({
          userId: userId!,
          identity: identity!,
          displayName: display,
          orgName: name,
          locale,
          sessionVmCpus,
          now: app.tasks.now,
        }),
      };
    const org = prepared.current.org;
    await createOrg((method, target, options) => app.client.request(method, target, options), org);
    await app.installOrg(org);
    created.current = org.org;
  };
  return (
    <ActionDialog
      title={t('orgs.create.title')}
      testId="org-switcher.create"
      confirmLabel={t('orgs.create.confirm')}
      ready={displayName(name) !== null && displayName(display) !== null}
      run={run}
      onDone={() => {
        onClose();
        navigate(`/o/${encodeURIComponent(created.current)}`);
      }}
      onClose={onClose}
    >
      <InfoRow
        info={
          <Info topic={t('orgs.create.title')} testId="org-switcher.create.platform-note">
            {t('orgs.create.platform-note')}
          </Info>
        }
      >
        <label htmlFor={ids.name} className="font-medium">
          {t('orgs.create.name')}
        </label>
      </InfoRow>
      <input
        id={ids.name}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={name}
        maxLength={200}
        onChange={(event) => setName(event.target.value)}
        data-testid="org-switcher.create.name"
      />
      <label htmlFor={ids.display} className="font-medium">
        {t('orgs.create.display-name')}
      </label>
      <input
        id={ids.display}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={display}
        maxLength={200}
        onChange={(event) => setTyped(event.target.value)}
        data-testid="org-switcher.create.display-name"
      />
      <VmCpusSelect
        value={sessionVmCpus}
        onChange={setSessionVmCpus}
        label={t('workvm.size.session')}
        testId="org-switcher.create.session-vm-cpus"
      />
    </ActionDialog>
  );
}
