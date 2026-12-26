// The unique name of the organization (06-web.md section 7.2, ADR-2813), beside "Rename organization": an admin sets,
// changes or removes the name its addresses carry (`/o/<name>/…`). The hub alone judges a name; the dialog shows the
// address it leads to, the former names that keep leading here and, behind the (i), what the name is and is not. The
// profile is read again after a change, so the address and every link follow at once (`ui/history.ts`). The dialog
// belongs to the one organization it was opened for; the page ends it with that organization (`WorkgroupsScreen`).
import { useId, useState } from 'react';
import { setUniqueName } from '../../../core/org/set-unique-name';
import { orgNames } from '../../../core/org/unique-name';
import '../../../core/i18n/lazy/workgroups';
import { Info, InfoField } from '../../calm/Info';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ActionDialog, BUTTON, FIELD, LABEL } from '../members/ActionDialog';

/** The refusals the dialog has a sentence of its own for. */
const REFUSALS: Readonly<Record<string, string>> = {
  params_invalid: 'workgroups.unique-name.error.form',
  name_taken: 'workgroups.unique-name.error.taken',
  names_limit: 'workgroups.unique-name.error.limit',
};

export function UniqueNameDialog({ org, onClose }: { readonly org: string; readonly onClose: () => void }) {
  const { app, origin } = useAppEnv();
  const { t, error } = useI18n();
  const nameId = useId();
  const profile = useStore((state) => state.me.profile, app.store);
  const { current, former } = orgNames(profile, org);
  const [typed, setTyped] = useState(current ?? '');
  const [removing, setRemoving] = useState(false);
  const [saving, setSaving] = useState(false);
  // as the hub stores it, for the address below: A to Z alone are lowered (`toLowerCase` of the whole text would make a
  // valid `k` of the Kelvin sign); nothing else is repaired, no space is trimmed, and the hub refuses the rest
  const name = typed.replace(/[A-Z]/g, (letter) => letter.toLowerCase());
  const blank = name.trim() === '';
  const save = async (value: string | null) => {
    await setUniqueName(app.client, org, value);
    // saved: a profile that cannot be read now is read with the next one, the change itself did not fail
    await app.loadMe().catch(() => null);
  };
  // the removal is not offered while a name is being saved: its confirmation would hide how that ends
  const rename = () => {
    setSaving(true);
    return save(name).finally(() => setSaving(false));
  };
  const refusal = (code: string) => {
    const own = REFUSALS[code];
    return <p>{own === undefined ? error(code).title : t(own)}</p>;
  };
  // the two stages are two dialogs (keys): neither shows the refusal of the other
  if (removing) {
    return (
      <ActionDialog
        key="remove"
        title={t('workgroups.unique-name.remove.title')}
        testId="workgroups.unique-name-remove"
        confirmLabel={t('workgroups.unique-name.remove.confirm')}
        danger
        run={() => save(null)}
        onDone={onClose}
        onClose={() => setRemoving(false)}
        errorText={refusal}
      >
        <p>{t('workgroups.unique-name.remove.body')}</p>
      </ActionDialog>
    );
  }
  return (
    <ActionDialog
      key="name"
      title={t('workgroups.unique-name.title')}
      testId="workgroups.unique-name"
      confirmLabel={t('workgroups.unique-name.confirm')}
      ready={!blank && name !== current}
      run={rename}
      onDone={onClose}
      onClose={onClose}
      errorText={refusal}
    >
      <InfoField
        info={
          <Info topic={t('workgroups.unique-name.title')} testId="workgroups.unique-name.info">
            {t('workgroups.unique-name.info.what')}
            {t('workgroups.unique-name.info.form')}
            {t('workgroups.unique-name.info.links')}
          </Info>
        }
      >
        <label htmlFor={nameId} className={LABEL}>
          {t('workgroups.name')}
          <input
            id={nameId}
            className={FIELD}
            value={typed}
            maxLength={40}
            autoCapitalize="none"
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => setTyped(event.target.value)}
            data-testid="workgroups.unique-name.name"
          />
        </label>
      </InfoField>
      {!blank && (
        <p className="break-all text-sm" data-testid="workgroups.unique-name.address">
          {`${origin}/o/${encodeURIComponent(name)}`}
        </p>
      )}
      {former.length > 0 && (
        <p className="break-words text-sm text-gray-700" data-testid="workgroups.unique-name.former">
          {t('workgroups.unique-name.former', { names: former.join(', ') })}
        </p>
      )}
      {current !== null && (
        <div>
          <button
            type="button"
            className={BUTTON}
            disabled={saving}
            onClick={() => setRemoving(true)}
            data-testid="workgroups.unique-name.remove"
          >
            {t('workgroups.unique-name.remove.open')}
          </button>
        </div>
      )}
    </ActionDialog>
  );
}
