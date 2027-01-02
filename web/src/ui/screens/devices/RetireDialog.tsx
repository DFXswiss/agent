// Retiring a device for good (ADR-1006, ADR-5845): the one confirmation of it and what its answer counts, for the page
// of one device of the platform overview (a platform operator, any device) and for the devices of an organization (an
// admin of it, its own devices). What follows the hub's answer is the caller's.
import '../../../core/i18n/lazy/platform-fleet';
import { useId, useState } from 'react';
import { type Retired, retireDevice, retireReasonValid } from '../../../core/platform/fleet';
import { Disclosure } from '../../calm/Disclosure';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ActionDialog } from '../members/ActionDialog';

/** The refusals of the retirement the dialog says in a sentence of its own; any other code reads "could not". */
const RETIRE_ERRORS: readonly string[] = ['forbidden', 'not_found', 'request_invalid'];

/** The sentence of a refusal of the retirement, its code on request. */
function RetireError({ code }: { readonly code: string }) {
  const { t } = useI18n();
  return (
    <>
      <span>{t(`platform-fleet.retire.error.${RETIRE_ERRORS.includes(code) ? code : 'other'}`)}</span>
      <Disclosure summary={t('platform-fleet.failed.detail')} inline testId="platform-fleet.retire.error.detail">
        <code className="text-sm">{code}</code>
      </Disclosure>
    </>
  );
}

/** The confirmation of the retirement (the shared confirmation dialog, `ActionDialog`): what happens, what stays owed
 *  for this kind of device, the reason and the box "I understand"; only both enable "Retire for good". It is the same
 *  for an online and an offline device. A refusal is a sentence with its code on request. */
export function RetireDialog(props: {
  readonly device: string;
  readonly kind: 'platform' | 'org';
  readonly name: string;
  readonly onRetired: (result: Retired) => void;
  readonly onClose: () => void;
}) {
  const { device, kind, name, onRetired, onClose } = props;
  const { t } = useI18n();
  const { app } = useAppEnv();
  const reasonId = useId();
  const [reason, setReason] = useState('');
  const [understood, setUnderstood] = useState(false);
  const valid = retireReasonValid(reason);
  return (
    <ActionDialog
      title={t('platform-fleet.retire.title', { name })}
      testId="platform-fleet.retire.dialog"
      confirmLabel={t('platform-fleet.retire.confirm')}
      danger
      ready={valid && understood}
      run={() => retireDevice(app.client, device, reason)}
      onDone={onRetired}
      onClose={onClose}
      errorText={(code) => <RetireError code={code} />}
    >
      <p className="font-medium" data-testid="platform-fleet.retire.ends">
        {t('platform-fleet.retire.ends')}
      </p>
      <p>{t('platform-fleet.retire.what')}</p>
      <p data-testid="platform-fleet.retire.owed">
        {t(kind === 'platform' ? 'platform-fleet.retire.owed.platform' : 'platform-fleet.retire.owed.org')}
      </p>
      <label htmlFor={reasonId} className="flex flex-col gap-1">
        <span>{t('platform-fleet.retire.reason')}</span>
        <input
          id={reasonId}
          className="min-h-11 rounded border border-gray-300 px-2"
          value={reason}
          aria-invalid={reason !== '' && !valid}
          onChange={(event) => setReason(event.target.value)}
          data-testid="platform-fleet.retire.reason"
        />
      </label>
      {reason !== '' && !valid && (
        <p className="text-sm text-red-800" data-testid="platform-fleet.retire.reason.invalid">
          {t('platform-fleet.retire.reason.invalid')}
        </p>
      )}
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="checkbox"
          checked={understood}
          onChange={(event) => setUnderstood(event.target.checked)}
          data-testid="platform-fleet.retire.understood"
        />
        <span>{t('platform-fleet.retire.understood')}</span>
      </label>
    </ActionDialog>
  );
}

/** How many sessions and VMs the retirement affected, each as the hub counted it; nothing for a repeat, which affects
 *  none, and for a count an older hub does not send. */
export function RetiredCounts({ result }: { readonly result: Retired }) {
  const { t } = useI18n();
  const { changed, sessions, vms } = result;
  if (!changed || (sessions === undefined && vms === undefined)) return null;
  return (
    <ul className="flex flex-wrap gap-x-4 tabular-nums" data-testid="platform-fleet.retired.counts">
      {sessions !== undefined && (
        <li data-testid="platform-fleet.retired.sessions">
          {t('platform-fleet.retired.sessions', { count: String(sessions) })}
        </li>
      )}
      {vms !== undefined && (
        <li data-testid="platform-fleet.retired.vms">{t('platform-fleet.retired.vms', { count: String(vms) })}</li>
      )}
    </ul>
  );
}
