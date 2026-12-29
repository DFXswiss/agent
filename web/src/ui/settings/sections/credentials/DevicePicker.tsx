// The execution device of a device request of the credentials section (06-web.md section 8.2): the same choice as the
// GitHub connect (`connectDevices`: automatic assignment of a fresh org first, devices the verified logs confirm, the
// online one of the default workgroup preselected, offline ones disabled), then `onPick` with the chosen device.
// `children` adds controls to the choice (the login mode); `ready` false keeps the start off until they are filled.
// `load` replaces that choice (the login of a subscription: only devices that can run it, `primaryLoginDevices`); its
// `cause` names why there is none (`login_cli_missing`, `device_outdated`; none: no device is online).
import { type ReactNode, useEffect, useState } from 'react';
import { connectDevices, type DeviceChoice } from '../../../../core/github/connection';
import { requestErrorCode } from '../../../../core/requests/client';
import type { TasksContext } from '../../../../core/tasks/pull';
import { useI18n } from '../../../i18n';
import { PickerSelect } from '../../../lists/PickerSelect';
import { useProfileDeviceNames } from '../../../screens/devices/labels';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import '../../../../core/i18n/lazy/credentials';

export const BUTTON = 'min-h-11 self-start rounded border border-gray-400 px-4';
export const PRIMARY = 'min-h-11 self-start rounded bg-blue-700 px-4 text-white';

type Phase =
  | { readonly kind: 'loading' }
  | { readonly kind: 'choose'; readonly devices: readonly DeviceChoice[]; readonly selected: string }
  | { readonly kind: 'none'; readonly cause: string | null }
  | { readonly kind: 'error'; readonly code: string };

/** The devices to choose from and the preselected one; `cause` why none can serve (null: none is online). */
export interface DeviceOffer {
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly cause?: string | null;
}

export function DevicePicker({
  testId,
  startLabel,
  onPick,
  children,
  ready = true,
  load = connectDevices,
}: {
  readonly testId: string;
  readonly startLabel: string;
  readonly onPick: (device: string) => void;
  readonly children?: ReactNode;
  readonly ready?: boolean;
  readonly load?: (context: TasksContext) => Promise<DeviceOffer>;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const deviceName = useProfileDeviceNames();
  const [phase, setPhase] = useState<Phase>({ kind: 'loading' });
  useEffect(() => {
    if (phase.kind !== 'loading') return;
    // the picker is unmounted by its flow's "Close": a late answer then changes nothing that is shown
    load(app.tasks).then(
      (found) =>
        setPhase(
          found.preselected === null
            ? { kind: 'none', cause: found.cause ?? null }
            : { kind: 'choose', devices: found.devices, selected: found.preselected },
        ),
      (error: unknown) => setPhase({ kind: 'error', code: requestErrorCode(error) }),
    );
  }, [app, phase, load]);
  const retry = () => setPhase({ kind: 'loading' });
  if (phase.kind === 'loading')
    return (
      <p aria-live="polite" data-testid={`${testId}.devices.loading`}>
        {t('credentials.devices.loading')}
      </p>
    );
  if (phase.kind !== 'choose')
    return (
      <div className="flex flex-col gap-2">
        <p
          role="alert"
          data-testid={`${testId}.devices.failed`}
          data-code={phase.kind === 'error' ? phase.code : (phase.cause ?? '')}
        >
          {phase.kind === 'error'
            ? t('credentials.devices.failed', { reason: reason(phase.code) })
            : phase.cause === 'login_cli_missing'
              ? t('credentials.devices.login-cli-missing')
              : phase.cause === 'device_outdated'
                ? t('credentials.devices.outdated')
                : t('credentials.devices.none')}
        </p>
        <button type="button" className={BUTTON} onClick={retry} data-testid={`${testId}.devices.retry`}>
          {t('credentials.retry')}
        </button>
      </div>
    );
  const id = `${testId}-device`;
  return (
    <div className="flex flex-col gap-2">
      <label htmlFor={id}>{t('credentials.devices.label')}</label>
      <PickerSelect
        id={id}
        className="min-h-11 rounded border border-gray-400 px-4"
        options={phase.devices.map((device) => {
          const label = t('credentials.devices.option', { device: deviceName(device.device) });
          return {
            value: device.device,
            label: device.online ? label : t('credentials.devices.offline', { label }),
            disabled: !device.online,
          };
        })}
        value={phase.selected}
        onChange={(selected) => setPhase({ ...phase, selected })}
        testId={`${testId}.devices.select`}
      />
      {children}
      <button
        type="button"
        className={PRIMARY}
        disabled={!ready}
        onClick={() => onPick(phase.selected)}
        data-testid={`${testId}.start`}
      >
        {startLabel}
      </button>
    </div>
  );
}
