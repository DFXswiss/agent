// One item of the agent vault (ADR-101 decisions 4 and 5, ADR-904 stage S1e): its name, kind, purpose, tags, version,
// expiry and revocation; behind "Details" its policy and its VM release (S1c) with the confirmation per session (S1d).
// The actions of a collection the user writes: change (edit and rotation, a new version), the policy, the VM release,
// confirming a session and - apart, asked once - revoking (ADR-796 C13). "Show a value" only for an own personal item
// (`VaultReveal`). An item that does not open is "not verifiable" with its code and the error catalog's text of it
// (ADR-082 section 9.14) and can only be revoked. No value of the item is ever in this card.
import { useState } from 'react';
import { requestErrorCode } from '../../../../core/requests/client';
import { CRED, FORM_KINDS, revokeItem, type VaultEntry, VM_KINDS } from '../../../../core/vault/items';
import { ActionGroup, type Action } from '../../../calm/ActionGroup';
import { Disclosure } from '../../../calm/Disclosure';
import { TimeLabel } from '../../../calm/TimeLabel';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { VaultForm } from './VaultForm';
import { VaultPolicy, PolicySummary } from './VaultPolicy';
import { VaultReveal } from './VaultReveal';
import { VaultConfirm, VaultVm, VmSummary } from './VaultVm';

type Open = 'none' | 'edit' | 'policy' | 'vm' | 'confirm' | 'reveal' | 'revoke';

export function VaultItem({
  item,
  writable,
  onChanged,
}: {
  readonly item: VaultEntry;
  readonly writable: boolean;
  readonly onChanged: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useReason();
  const [open, setOpen] = useState<Open>('none');
  const [failure, setFailure] = useState<string | null>(null);
  const { meta } = item;
  const verified = item.status === 'verified';
  const live = meta.revokedAt === null;
  const changes = writable && live;
  const close = () => setOpen('none');
  const done = () => {
    setOpen('none');
    onChanged();
  };
  const revoke = async () => {
    setFailure(null);
    try {
      await revokeItem(app.tasks, meta.id);
      done();
    } catch (error) {
      setFailure(requestErrorCode(error));
    }
  };
  const action = (id: Open, show: boolean): Action[] =>
    show ? [{ id, label: t(`vault-view.action.${id}`), onSelect: () => setOpen(id), testId: `vault.item.${id}` }] : [];
  const more = [
    ...action('policy', changes),
    ...action('vm', changes && verified && VM_KINDS.includes(meta.kind)),
    ...action('confirm', changes && meta.vm?.confirm === true),
    ...action('reveal', verified && meta.scope === CRED),
  ];
  return (
    <article
      className="flex flex-col gap-1 rounded border border-gray-300 p-2"
      data-testid={`vault.item.${meta.id}`}
      data-status={item.status}
    >
      {/* the name with its facts beside the actions, which keep their row (ADR-796 C2: a compact card); kind, version,
          revocation and expiry in one line that wraps where the width ends */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-col">
          <h3 className="break-words font-semibold">{item.name ?? t('vault-view.unverifiable.name')}</h3>
          <div className="flex flex-wrap items-baseline gap-x-2 text-sm text-gray-700">
            <span data-testid="vault.item.facts">
              {t(`vault-view.kind.${meta.kind}`)} · {t('vault-view.version', { version: meta.version })}
            </span>
            {!live && (
              <span className="rounded bg-red-50 px-2 text-red-800" data-testid="vault.item.revoked">
                {t('vault-view.revoked')} <TimeLabel at={Date.parse(meta.revokedAt!)} testId="vault.item.revoked-at" />
              </span>
            )}
            {meta.expiresAt !== null && (
              <span data-testid="vault.item.expires">
                {t('vault-view.expires')}{' '}
                <TimeLabel at={Date.parse(meta.expiresAt)} variant="until" testId="vault.item.expiry" />
              </span>
            )}
          </div>
        </div>
        <ActionGroup
          {...(changes && verified && FORM_KINDS.includes(meta.kind) && { primary: action('edit', true)[0]! })}
          more={more}
          destructive={action('revoke', changes)}
          label={t('vault-view.actions', { name: item.name ?? t('vault-view.unverifiable.name') })}
          testId={`vault.actions.${meta.id}`}
        />
      </div>
      {/* the purpose and the tags in one line that wraps where the width ends */}
      {(item.purpose !== null || item.tags.length > 0) && (
        <p className="flex flex-wrap gap-x-3 text-sm">
          {item.purpose !== null && (
            <span className="min-w-0 break-words text-gray-700" data-testid="vault.item.purpose">
              {item.purpose}
            </span>
          )}
          {item.tags.length > 0 && (
            <span className="min-w-0 break-words text-gray-600" data-testid="vault.item.tags">
              {t('vault-view.tags', { tags: item.tags.join(', ') })}
            </span>
          )}
        </p>
      )}
      {!verified && (
        <p role="alert" className="text-sm text-red-800" data-testid="vault.item.unverifiable" data-code={item.code}>
          {t('vault-view.unverifiable', { reason: reason(String(item.code)) })} {error(String(item.code)).body}{' '}
          {error(String(item.code)).action}
        </p>
      )}
      <Disclosure summary={t('vault-view.details')} testId={`vault.details.${meta.id}`}>
        <div className="flex flex-col gap-2 text-sm">
          <PolicySummary meta={meta} />
          <VmSummary vm={meta.vm} />
        </div>
      </Disclosure>
      {open === 'edit' && <VaultForm collection={null} item={item} onSaved={done} onClose={close} />}
      {open === 'policy' && <VaultPolicy item={item} onSaved={done} onClose={close} />}
      {open === 'vm' && <VaultVm item={item} onSaved={done} onClose={close} />}
      {open === 'confirm' && <VaultConfirm item={item} onSaved={done} onClose={close} />}
      {open === 'reveal' && <VaultReveal item={item} onClose={close} />}
      {open === 'revoke' && (
        <div
          className="flex flex-col gap-2"
          role="alertdialog"
          aria-labelledby={`vault-revoke-${meta.id}`}
          data-testid="vault.revoke"
        >
          <p id={`vault-revoke-${meta.id}`}>{t('vault-view.revoke.confirm')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={PRIMARY} onClick={() => void revoke()} data-testid="vault.revoke.yes">
              {t('vault-view.action.revoke')}
            </button>
            <button type="button" className={BUTTON} onClick={close} data-testid="vault.revoke.no">
              {t('vault-view.cancel')}
            </button>
          </div>
        </div>
      )}
      {failure !== null && (
        <p role="alert" data-testid="vault.item.failed" data-code={failure}>
          {t('vault-view.save-failed', { reason: reason(failure) })}
        </p>
      )}
    </article>
  );
}
