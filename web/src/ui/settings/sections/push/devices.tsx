// The push devices of the account as the settings section "Push notifications" (the newest ten) and its list page show
// them (rule E-50): read from the hub in its order, newest first, asked with the hash of this browser's endpoint, whose
// row the hub names (`own`: "this device"); "Remove" with its outcome - removing this device switches push off here as well -, and the parts of a
// row: the browser service, added, last notification and the row's menu.
import { useCallback, useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/pushview';
import { exactTime, relativeTime } from '../../../../core/calm/time';
import { localTimeZone } from '../../../../core/i18n';
import {
  type DeviceList,
  deleteSubscription,
  endpointSha256,
  listDevices,
  type PushDevice,
} from '../../../../core/push/api';
import { browserPush, currentEndpoint, disablePush, type PushEnv } from '../../../../core/push/device';
import type { HubView } from '../../../../core/lists/view';
import { RowMenu } from '../../../calm/RowMenu';
import type { AskedView } from '../../../calm/useHubView';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

/** The list page of every push device. */
export const DEVICES_PATH = '/settings/preferences/push';

export const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50';
const SERVICES: readonly string[] = ['apple', 'google', 'mozilla', 'microsoft'];

/** `view`: the one the answer was asked for with. */
type Devices =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly list: DeviceList; readonly view: HubView | undefined }
  | { readonly kind: 'error'; readonly code: string; readonly view: HubView | undefined };

const LOADING: Devices = { kind: 'loading' };

export type Notice = { readonly text: string; readonly alert: boolean } | null;

/** The browser push works with: `given` (tests), else the page's own. */
export function usePushEnv(given?: PushEnv): PushEnv {
  const { app } = useAppEnv();
  return useMemo(() => given ?? browserPush(app.client), [given, app]);
}

/** The SHA-256 of this browser's endpoint, or null without a subscription. */
async function ownHash(env: PushEnv): Promise<string | null> {
  const endpoint = await currentEndpoint(env);
  return endpoint === null ? null : endpointSha256(env.subtle, endpoint);
}

/** The newest `limit` push devices or the first ones in the view `asked` of the list page, what the last action said, and
 *  "Remove"; `onOwn` runs once this device was removed, also when the hub refused: the browser unsubscribed it either
 *  way. */
export function usePushDevices(env: PushEnv, limit: number, onOwn?: () => Promise<void>, asked?: AskedView) {
  const { view, took } = asked ?? {};
  const { t, error } = useI18n();
  const [held, setDevices] = useState<Devices>(LOADING);
  // the answer to another view is none to this one
  const devices = held.kind !== 'loading' && held.view !== view ? LOADING : held;
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const reload = useCallback(() => setDevices({ kind: 'loading' }), []);
  useEffect(() => {
    if (devices.kind !== 'loading') return;
    let live = true;
    ownHash(env)
      .then((endpoint) => listDevices(env.client, limit, endpoint, view))
      .then(
        (list) => {
          if (!live) return;
          took?.(list);
          setDevices({ kind: 'ready', list, view });
        },
        (caught: unknown) => live && setDevices({ kind: 'error', code: errorCode(caught), view }),
      );
    return () => {
      live = false;
    };
  }, [env, limit, devices, view, took]);
  const remove = async (device: PushDevice, own: boolean) => {
    setBusy(true);
    setNotice(null);
    let said: Notice;
    try {
      if (own) await disablePush(env);
      else await deleteSubscription(env.client, device.id);
      said = { text: t('pushview.removed'), alert: false };
    } catch (caught) {
      said = { text: t('pushview.remove-failed', { reason: error(errorCode(caught)).title }), alert: true };
    }
    if (own) await onOwn?.();
    setNotice(said);
    setBusy(false);
    reload();
  };
  return { devices, reload, remove, busy, setBusy, notice, setNotice };
}

export function PushNotice({ notice }: { readonly notice: Notice }) {
  if (notice === null) return null;
  return (
    <p role={notice.alert ? 'alert' : 'status'} data-testid="push.notice">
      {notice.text}
    </p>
  );
}

export function DevicesFailed({ code, onRetry }: { readonly code: string; readonly onRetry: () => void }) {
  const { t, error } = useI18n();
  return (
    <>
      <p role="alert" data-testid="push.devices.failed" data-code={code}>
        {t('pushview.devices.failed', { reason: error(code).title })}
      </p>
      <button type="button" className={BUTTON} onClick={onRetry} data-testid="push.devices.retry">
        {t('pushview.devices.retry')}
      </button>
    </>
  );
}

/** The words of a device: its service, and its times relative to now with the exact ones for titles and sentences. */
export function useDeviceWords() {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const zone = { locale, timeZone: localTimeZone() };
  return {
    service: (name: string) =>
      SERVICES.includes(name) ? t(`pushview.service.${name}`) : t('pushview.service.other', { service: name }),
    when: (ms: number) => relativeTime(ms, { ...zone, now }),
    exact: (ms: number) => exactTime(ms, zone),
  };
}

export const deviceAttributes = (device: PushDevice) => ({ 'data-testid': 'push.devices.item', 'data-id': device.id });

export function DeviceName({ device, own }: { readonly device: PushDevice; readonly own: boolean }) {
  const { t } = useI18n();
  const { service } = useDeviceWords();
  return (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
      <span>{service(device.service)}</span>
      {own && (
        <span className="text-xs font-normal text-gray-500" data-testid="push.devices.own">
          {t('pushview.this-device')}
        </span>
      )}
    </span>
  );
}

export function DeviceAdded({ device }: { readonly device: PushDevice }) {
  const { t } = useI18n();
  const { when, exact } = useDeviceWords();
  return (
    <span className="font-mono text-xs text-gray-500" title={t('pushview.created', { time: exact(device.createdAt) })}>
      {when(device.createdAt)}
    </span>
  );
}

export function DeviceUsed({ device }: { readonly device: PushDevice }) {
  const { t } = useI18n();
  const { when } = useDeviceWords();
  return <>{device.lastUsedAt === null ? t('pushview.never-used') : when(device.lastUsedAt)}</>;
}

export function DeviceMenu(props: {
  readonly device: PushDevice;
  readonly busy: boolean;
  readonly onRemove: () => void;
}) {
  const { t } = useI18n();
  const { service, exact } = useDeviceWords();
  return (
    <RowMenu
      name={t('pushview.remove.name', {
        device: service(props.device.service),
        time: exact(props.device.createdAt),
      })}
      testId="push.devices.menu"
      items={[
        {
          id: 'remove',
          label: t('pushview.remove'),
          danger: true,
          disabled: props.busy,
          testId: 'push.devices.remove',
          onSelect: props.onRemove,
        },
      ]}
    />
  );
}
