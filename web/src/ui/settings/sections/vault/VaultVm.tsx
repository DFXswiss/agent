// The release of a vault item into the work and test VMs of one task (ADR-904 decision 3, stage S1c) and the
// confirmation per session of SSH forwarding (decision 9, stage S1d): for one of the user's tasks, 1 to 480 minutes,
// optionally asking for a confirmation per session; a new release replaces the old one, "End the release" ends it. The
// hub allows it only for a task of a workgroup where the user alone writes (a personal item only in the user's private
// organization) and checks it again at every use; a refusal is shown with its reason. No step asks for a confirmation
// of its own (rule E-11): the confirmation per session is the owner's optional setting.
import { type FormEvent, type ReactNode, useState } from 'react';
import { requestErrorCode } from '../../../../core/requests/client';
import {
  confirmSession,
  MAX_VM_MINUTES,
  setVmRelease,
  type VaultEntry,
  type VmRelease,
} from '../../../../core/vault/items';
import { Info, InfoField } from '../../../calm/Info';
import { TimeLabel } from '../../../calm/TimeLabel';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { CopyIds } from './VaultPolicy';

const INPUT = 'min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm';

/** The VM release in words: none, or until when, with the confirmation per session and - on demand, by the copy
 *  control - the IDs of the sessions the hub stores as confirmed (no count of them). */
export function VmSummary({ vm }: { readonly vm: VmRelease | null }) {
  const { t } = useI18n();
  if (vm === null) return <p data-testid="vault.vm.summary">{t('vault-view.vm.none')}</p>;
  return (
    <div className="flex flex-col gap-1" data-testid="vault.vm.summary">
      <p>
        {t('vault-view.vm.until')} <TimeLabel at={Date.parse(vm.until)} variant="until" testId="vault.vm.until" />
      </p>
      {vm.confirm ? (
        <div className="flex flex-wrap items-center gap-2">
          <p>{t('vault-view.vm.confirm.on')}</p>
          <CopyIds ids={vm.sessions} label={t('vault-view.vm.sessions.copy')} testId="vault.vm.session-ids" />
        </div>
      ) : (
        <p>{t('vault-view.vm.confirm.off')}</p>
      )}
    </div>
  );
}

/** A small form: its fields, a primary button, "Cancel", and the outcome. */
function Panel({
  testId,
  label,
  submit,
  ready,
  onSubmit,
  onClose,
  failure,
  children,
}: {
  readonly testId: string;
  readonly label: string;
  readonly submit: string;
  readonly ready: boolean;
  readonly onSubmit: () => void;
  readonly onClose: () => void;
  readonly failure: string | null;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <form
      className="flex flex-col gap-2 rounded-lg border border-gray-200 p-4"
      aria-label={label}
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        onSubmit();
      }}
      data-testid={testId}
    >
      {children}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={PRIMARY} disabled={!ready} data-testid={`${testId}.save`}>
          {submit}
        </button>
        <button type="button" className={BUTTON} onClick={onClose} data-testid={`${testId}.cancel`}>
          {t('vault-view.cancel')}
        </button>
      </div>
      {failure !== null && (
        <p role="alert" data-testid={`${testId}.failed`} data-code={failure}>
          {t('vault-view.save-failed', { reason: reason(failure) })}
        </p>
      )}
    </form>
  );
}

interface PanelProps {
  readonly item: VaultEntry;
  readonly onSaved: () => void;
  readonly onClose: () => void;
}

/** Runs a write and reports its refusal (`busy` while it runs). */
function useWrite(onSaved: () => void) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const run = async (write: () => Promise<unknown>) => {
    setBusy(true);
    setFailure(null);
    try {
      await write();
      onSaved();
    } catch (error) {
      setFailure(requestErrorCode(error));
      setBusy(false);
    }
  };
  return { busy, failure, run };
}

export function VaultVm({ item, onSaved, onClose }: PanelProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { busy, failure, run } = useWrite(onSaved);
  const [task, setTask] = useState('');
  const [minutes, setMinutes] = useState(String(MAX_VM_MINUTES));
  const [confirm, setConfirm] = useState(item.meta.vm?.confirm ?? false);
  const count = /^[0-9]{1,3}$/.test(minutes) ? Number(minutes) : 0;
  return (
    <Panel
      testId="vault.vm"
      label={t('vault-view.action.vm')}
      submit={t('vault-view.vm.save')}
      ready={!busy && task.trim() !== '' && count >= 1 && count <= MAX_VM_MINUTES}
      onSubmit={() =>
        void run(() => setVmRelease(app.tasks, item.meta.id, { taskId: task.trim(), minutes: count, confirm }))
      }
      onClose={onClose}
      failure={failure}
    >
      <VmSummary vm={item.meta.vm} />
      {/* what the release and the confirmation let a task or a session do is a consent: it stays in the open (C15) */}
      <p>{t('vault-view.vm.intro')}</p>
      {item.meta.vm !== null && <p className="text-sm text-gray-700">{t('vault-view.vm.replaces')}</p>}
      <InfoField
        info={
          <Info topic={t('vault-view.action.vm')} testId="vault.vm.info">
            {t('vault-view.vm.task.info')}
          </Info>
        }
      >
        <label className="flex flex-col gap-1">
          <span>{t('vault-view.vm.task')}</span>
          <input
            className={INPUT}
            value={task}
            onChange={(event) => setTask(event.target.value)}
            data-testid="vault.vm.task"
          />
        </label>
      </InfoField>
      <label className="flex flex-col gap-1">
        <span>{t('vault-view.vm.minutes', { max: MAX_VM_MINUTES })}</span>
        <input
          type="number"
          min={1}
          max={MAX_VM_MINUTES}
          className={INPUT}
          value={minutes}
          onChange={(event) => setMinutes(event.target.value)}
          data-testid="vault.vm.minutes"
        />
      </label>
      {item.meta.kind === 'ssh_key' && (
        <label className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            checked={confirm}
            onChange={() => setConfirm(!confirm)}
            data-testid="vault.vm.confirm"
          />
          {t('vault-view.vm.confirm')}
        </label>
      )}
      {item.meta.vm !== null && (
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => void run(() => setVmRelease(app.tasks, item.meta.id, null))}
          data-testid="vault.vm.end"
        >
          {t('vault-view.vm.end')}
        </button>
      )}
    </Panel>
  );
}

export function VaultConfirm({ item, onSaved, onClose }: PanelProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { busy, failure, run } = useWrite(onSaved);
  const [session, setSession] = useState('');
  return (
    <Panel
      testId="vault.confirm"
      label={t('vault-view.action.confirm')}
      submit={t('vault-view.confirm.save')}
      ready={!busy && session.trim() !== ''}
      onSubmit={() => void run(() => confirmSession(app.tasks, item.meta.id, session.trim()))}
      onClose={onClose}
      failure={failure}
    >
      <p>{t('vault-view.confirm.intro')}</p>
      <InfoField
        info={
          <Info topic={t('vault-view.action.confirm')} testId="vault.confirm.info">
            {t('vault-view.confirm.session.info')}
          </Info>
        }
      >
        <label className="flex flex-col gap-1">
          <span>{t('vault-view.confirm.session')}</span>
          <input
            className={INPUT}
            value={session}
            onChange={(event) => setSession(event.target.value)}
            data-testid="vault.confirm.session"
          />
        </label>
      </InfoField>
    </Panel>
  );
}
