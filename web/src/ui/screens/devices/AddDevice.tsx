// "Add org device" (06-web.md section 7.3, 04-crypto.md sections 5.7, 5.8): the admin chooses the workgroups of the
// device (only workgroups whose current key the admin holds; the default workgroup preselected) and the expiry (24 h
// default, 1 h – 30 d), and gets the code once with the command `agent-runner enroll --hub <origin> --code <code>`
// (copy buttons, confidentiality warning) and, when the hub offers a notarised runner package, its download for a Mac
// (ADR-074: the package asks for the code). The result follows the verified log: once the device's `accept` arrives (the
// live channel's `log` frame refreshes the log) it says the device has enrolled, and the device appears in the list.
// In the DFX Work design it is the one dialog the page head's primary action opens (form, then the result with "Done").
// Open device invitations (checked against the verified log, `OpenInvites`) can be revoked.
import '../../../core/i18n/lazy/devices';
import { useCallback, useEffect, useState } from 'react';
import type { OrgState } from '../../../core/log/state';
import { actionErrorCode, keyRing } from '../../../core/org/batch';
import { enrollCommand } from '../../../core/org/devices';
import { loadMacDownload, type MacDownload } from '../../../core/org/download';
import {
  type CreatedInvite,
  createInvite,
  DEVICE_EXPIRY_HOURS,
  invitable,
  type InviteRow,
} from '../../../core/org/invites';
import type { Directory } from '../../../core/tasks/directory';
import { CopyButton } from '../../calm/CopyButton';
import { StateLabel } from '../../calm/StateLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import { useI18n } from '../../i18n';
import { DialogActions } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { Dialog } from '../members/Dialog';
import { type InviteLabel, OpenInvites } from '../members/OpenInvites';
import { ExpirySelect } from './parts';
import { deviceInvitesPath } from './paths';

function AddForm(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onCreated: (created: CreatedInvite) => void;
  readonly onCancel: () => void;
}) {
  const { org, state, directory } = props;
  const { app, origin } = useAppEnv();
  const { t, error } = useI18n();
  const held = keyRing(app.store, org);
  const choices = [...state.workgroups.keys()]
    .filter((wg) => invitable(state, held, wg))
    .sort((a, b) => Number(b === state.defaultWg) - Number(a === state.defaultWg) || Number(a > b) - Number(a < b));
  const [wgs, setWgs] = useState<string[]>(choices.includes(state.defaultWg) ? [state.defaultWg] : []);
  const [hours, setHours] = useState<number>(DEVICE_EXPIRY_HOURS);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true);
    setCode(null);
    try {
      props.onCreated(
        await createInvite(app.tasks, org, {
          request: { kind: 'device', wgs, hours },
          directory,
          hubKey: app.config.hub_key,
          origin,
        }),
      );
    } catch (failure) {
      setCode(actionErrorCode(failure));
      setBusy(false);
    }
  };
  const toggle = (wg: string, on: boolean) => setWgs(on ? [...wgs, wg] : wgs.filter((item) => item !== wg));
  return (
    <form
      className="flex min-w-0 flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      data-testid="devices.add.form"
    >
      <fieldset className="flex min-w-0 flex-col gap-2">
        <legend className="text-sm font-medium">{t('devices.add.workgroups')}</legend>
        {choices.length === 0 && (
          <p className="text-sm" data-testid="devices.add.none">
            {t('devices.add.none')}
          </p>
        )}
        {choices.map((wg) => (
          <label key={wg} className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={wgs.includes(wg)}
              onChange={(event) => toggle(wg, event.target.checked)}
              data-testid={`devices.add.wg.${wg}`}
            />
            <span>{directory.workgroups.get(wg) ?? t('devices.wg.unnamed')}</span>
          </label>
        ))}
      </fieldset>
      <ExpirySelect label={t('devices.expiry')} value={hours} onChange={setHours} testId="devices.add.expiry" />
      {code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="devices.add.error" data-code={code}>
          {error(code).title}
        </p>
      )}
      <DialogActions>
        <button type="button" className={BUTTON} onClick={props.onCancel} data-testid="devices.add.cancel">
          {t('devices.cancel')}
        </button>
        <button type="submit" className={PRIMARY} disabled={busy || wgs.length === 0} data-testid="devices.add.submit">
          {t('devices.add.submit')}
        </button>
      </DialogActions>
    </form>
  );
}

function useMacDownload(): MacDownload | null {
  const [download, setDownload] = useState<MacDownload | null>(null);
  useEffect(() => {
    let live = true;
    void loadMacDownload(globalThis.fetch.bind(globalThis), Date.now()).then((found) => {
      if (live) setDownload(found);
    });
    return () => {
      live = false;
    };
  }, []);
  return download;
}

function AddResult(props: { readonly created: CreatedInvite; readonly state: OrgState }) {
  const { created, state } = props;
  const { t } = useI18n();
  const { origin } = useAppEnv();
  const command = enrollCommand(origin, created.code);
  const download = useMacDownload();
  const enrolled = (state.invites.get(created.inviteId)?.acceptedSeq ?? null) !== null;
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="devices.add.result">
      <p role="note" className="text-sm" data-testid="devices.add.warning">
        {t('devices.add.result.warning')}
      </p>
      <p className="font-mono text-base" data-testid="devices.add.code">
        {created.code}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <CopyButton
          text={created.code}
          label={t('devices.add.copy-code')}
          copiedLabel={t('devices.copied')}
          testId="devices.add.copy-code"
        />
        {download !== null && (
          <a
            href={download.href}
            download
            className={`${BUTTON} inline-flex items-center`}
            data-testid="devices.add.mac-download"
          >
            {t('devices.add.mac-download')}
          </a>
        )}
      </div>
      {download !== null && (
        <p className="text-sm" data-testid="devices.add.mac">
          {t('devices.add.mac-hint')}
        </p>
      )}
      <p className="text-sm">{t('devices.add.command')}</p>
      <pre
        className="overflow-x-auto whitespace-pre-wrap break-all rounded-[10px] border border-gray-200 p-4 font-mono text-xs text-gray-600"
        data-testid="devices.add.command"
      >
        {command}
      </pre>
      <div className="flex flex-wrap items-center gap-2">
        <CopyButton
          text={command}
          label={t('devices.add.copy-command')}
          copiedLabel={t('devices.copied')}
          testId="devices.add.copy-command"
        />
      </div>
      <p className="text-sm text-gray-600" data-testid="devices.add.expires">
        <TimeSentence
          text={(time) => t('devices.add.expires', { time })}
          at={Date.parse(created.expires)}
          variant="exact"
          testId="devices.add.expires.time"
        />
      </p>
      <StateLabel
        label={enrolled ? t('devices.add.enrolled') : t('devices.add.waiting')}
        tone={enrolled ? 'good' : 'warn'}
        role="status"
        wrap
        testId="devices.add.status"
        data={{ 'data-enrolled': String(enrolled) }}
      />
    </div>
  );
}

/** "Add org device" as the one dialog (the design's dialog): the form, then the code shown once with its one button
 *  "Done". */
export function AddDeviceDialog(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  const [created, setCreated] = useState<CreatedInvite | null>(null);
  if (created !== null)
    return (
      <Dialog
        title={t('devices.add.result.title')}
        testId="devices.add"
        onClose={props.onClose}
        dismiss={t('devices.add.done')}
        dismissTestId="devices.add.done"
      >
        <AddResult created={created} state={props.state} />
      </Dialog>
    );
  return (
    <Dialog title={t('devices.add.open')} testId="devices.add" onClose={props.onClose}>
      <AddForm
        org={props.org}
        state={props.state}
        directory={props.directory}
        onCreated={setCreated}
        onCancel={props.onClose}
      />
    </Dialog>
  );
}

/** How an open device invitation is named: by the workgroups it gives the device. */
export function useInviteLabel(state: OrgState | null, directory: Directory): InviteLabel {
  const { t } = useI18n();
  const names = directory.workgroups;
  return useCallback(
    (row: InviteRow) => {
      const wgs = Object.keys(state?.invites.get(row.invite_id)?.wgs ?? {});
      return wgs.length === 0
        ? t('devices.no-workgroups')
        : wgs.map((wg) => names.get(wg) ?? t('devices.wg.unnamed')).join(', ');
    },
    [t, state, names],
  );
}

/** The newest open device invitations of the device page. */
export function DeviceInvites(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
}) {
  const label = useInviteLabel(props.state, props.directory);
  // the list follows the log: a new, revoked or accepted invitation changes its head
  return (
    <OpenInvites org={props.org} version={props.state.head} label={label} allTo={deviceInvitesPath(props.org)} />
  );
}
