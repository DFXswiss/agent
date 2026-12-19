// Settings section "Push notifications" (rule E-50: the subscriptions live on the hub, only the browser's consent is
// per device). "This device" switches push on or off for this browser; the permission is asked only on that click.
// The browser's limits are shown instead: no push support, notifications blocked, and on an iPhone outside the
// installed app the hint to add it to the home screen first. Below, every push device of the account from the hub
// (browser service, added, last notification, the mark of this device) with "Remove"; removing this device switches it
// off here as well. Loaded on demand by `index.tsx`, so neither this view nor the push code is part of the first load.
import { useCallback, useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/pushview';
import { exactTime, relativeTime } from '../../../../core/calm/time';
import { localTimeZone } from '../../../../core/i18n';
import { deleteSubscription, endpointSha256, listSubscriptions, type PushDevice } from '../../../../core/push/api';
import {
  browserPush,
  currentEndpoint,
  devicePushOn,
  disablePush,
  enablePush,
  PushError,
  type PushEnv,
  pushSupport,
} from '../../../../core/push/device';
import { useNow } from '../../../countdown/useNow';
import { CARD_BODY } from '../../../screens/task/look';
import { SectionHead } from '../../SectionHead';
import { ResponsiveTable } from '../../../calm/ResponsiveTable';
import { RowMenu } from '../../../calm/RowMenu';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50';
const SERVICES: readonly string[] = ['apple', 'google', 'mozilla', 'microsoft'];

type Devices =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly items: readonly PushDevice[]; readonly own: string | null }
  | { readonly kind: 'error'; readonly code: string };

type Notice = { readonly text: string; readonly alert: boolean } | null;

/** The SHA-256 of this browser's endpoint, or null without a subscription. */
async function ownHash(env: PushEnv): Promise<string | null> {
  const endpoint = await currentEndpoint(env);
  return endpoint === null ? null : endpointSha256(env.subtle, endpoint);
}

/** `env`: the browser to work with (tests); the page's own by default. */
export function PushView({ env: given }: { readonly env?: PushEnv | undefined }) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const env = useMemo(() => given ?? browserPush(app.client), [given, app]);
  const { support, iosHint } = useMemo(() => pushSupport(env), [env]);
  const [on, setOn] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const [devices, setDevices] = useState<Devices>({ kind: 'loading' });
  const now = useNow(false);
  const reason = (caught: unknown) => error(errorCode(caught)).title;

  const reload = useCallback(() => setDevices({ kind: 'loading' }), []);
  useEffect(() => {
    let live = true;
    void devicePushOn(env).then((value) => live && setOn(value));
    return () => {
      live = false;
    };
  }, [env]);
  useEffect(() => {
    if (devices.kind !== 'loading') return;
    let live = true;
    Promise.all([listSubscriptions(env.client), ownHash(env)]).then(
      ([items, own]) => live && setDevices({ kind: 'ready', items, own }),
      (caught: unknown) => live && setDevices({ kind: 'error', code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [env, devices]);

  const toggle = async () => {
    const next = !on;
    setBusy(true);
    setNotice(null);
    try {
      if (next) await enablePush(env, locale);
      else await disablePush(env);
      setOn(next);
      setNotice({ text: t(next ? 'pushview.device.enabled' : 'pushview.device.disabled'), alert: false });
    } catch (caught) {
      const text =
        caught instanceof PushError && caught.code === 'push_denied'
          ? t('pushview.not-allowed')
          : t(next ? 'pushview.on-failed' : 'pushview.off-failed', { reason: reason(caught) });
      setNotice({ text, alert: true });
      // switching off unsubscribes this browser even when the hub refused
      setOn(await devicePushOn(env));
    }
    setBusy(false);
    reload();
  };

  const remove = async (device: PushDevice, own: boolean) => {
    setBusy(true);
    setNotice(null);
    try {
      if (own) {
        await disablePush(env);
        setOn(false);
      } else {
        await deleteSubscription(env.client, device.id);
      }
      setNotice({ text: t('pushview.removed'), alert: false });
    } catch (caught) {
      setNotice({ text: t('pushview.remove-failed', { reason: reason(caught) }), alert: true });
      // removing this device unsubscribes it even when the hub refused: show the state it is in now
      if (own) setOn(await devicePushOn(env));
    }
    setBusy(false);
    reload();
  };

  // the table's times relative to now (the design's lists), the exact time in titles and sentences
  const when = (ms: number) => relativeTime(ms, { locale, timeZone: localTimeZone(), now });
  const exact = (ms: number) => exactTime(ms, { locale, timeZone: localTimeZone() });
  const service = (name: string) =>
    SERVICES.includes(name) ? t(`pushview.service.${name}`) : t('pushview.service.other', { service: name });
  const offerOn = support === 'ready' || on === true;

  // the design's card: "On this device" as the tool of its head, the devices of the account as its table
  const deviceSwitch =
    support === 'unsupported' ? undefined : (
      <span className="flex items-center gap-2">
        <span id="push-device-label" className="text-sm text-gray-900">
          {t('pushview.device.label')}
        </span>
        <button
          type="button"
          role="switch"
          aria-checked={on === true}
          aria-labelledby="push-device-label"
          className={`${BUTTON} md:min-h-9`}
          onClick={() => void toggle()}
          disabled={busy || on === null || !offerOn}
          data-testid="push.device"
        >
          {on === true ? t('pushview.device.on') : t('pushview.device.off')}
        </button>
      </span>
    );
  return (
    <div className="flex min-w-0 flex-col" data-testid="push.section">
      <SectionHead id="push" title={t('push.title')}>
        {deviceSwitch}
      </SectionHead>
      <div className={CARD_BODY}>
        {support === 'unsupported' && (
          <p className="text-sm text-gray-700" data-testid="push.unsupported">
            {t('pushview.unsupported')}
          </p>
        )}
        {support === 'denied' && (
          <p className="text-sm text-gray-700" data-testid="push.denied">
            {t('pushview.denied')}
          </p>
        )}
        {iosHint && (
          <p className="text-sm text-gray-700" data-testid="push.ios-hint">
            {t('pushview.ios-hint')}
          </p>
        )}
        {busy && (
          <span role="status" className="text-sm text-gray-700" data-testid="push.saving">
            {t('pushview.device.saving')}
          </span>
        )}
        {notice !== null && (
          <p role={notice.alert ? 'alert' : 'status'} data-testid="push.notice">
            {notice.text}
          </p>
        )}
        {devices.kind === 'loading' && (
          <p aria-live="polite" data-testid="push.devices.loading">
            {t('pushview.devices.loading')}
          </p>
        )}
        {devices.kind === 'error' && (
          <>
            <p role="alert" data-testid="push.devices.failed" data-code={devices.code}>
              {t('pushview.devices.failed', { reason: error(devices.code).title })}
            </p>
            <button type="button" className={BUTTON} onClick={reload} data-testid="push.devices.retry">
              {t('pushview.devices.retry')}
            </button>
          </>
        )}
        {devices.kind === 'ready' && devices.items.length === 0 && (
          <p data-testid="push.devices.empty">{t('pushview.devices.empty')}</p>
        )}
        {devices.kind === 'ready' && devices.items.length > 0 && (
          // the devices as the design's card table (Device, Added, Last notification, the row's menu), across the card
          <div className="-mx-4 min-w-0" data-testid="push.devices">
            <ResponsiveTable
              label={t('pushview.devices.title')}
              rows={devices.items}
              limit={devices.items.length}
              getKey={(device) => device.id}
              rowAttributes={(device) => ({ 'data-testid': 'push.devices.item', 'data-id': device.id })}
              testId="push.table"
              columns={[
                {
                  id: 'device',
                  header: t('pushview.col.device'),
                  kind: 'title',
                  cell: (device) => (
                    <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                      <span>{service(device.service)}</span>
                      {device.endpointSha256 === devices.own && (
                        <span className="text-xs font-normal text-gray-500" data-testid="push.devices.own">
                          {t('pushview.this-device')}
                        </span>
                      )}
                    </span>
                  ),
                },
                {
                  id: 'added',
                  header: t('pushview.col.added'),
                  kind: 'extra',
                  cell: (device) => (
                    <span
                      className="font-mono text-xs text-gray-500"
                      title={t('pushview.created', { time: exact(device.createdAt) })}
                    >
                      {when(device.createdAt)}
                    </span>
                  ),
                },
                {
                  id: 'last',
                  header: t('pushview.col.last'),
                  kind: 'time',
                  cell: (device) => (device.lastUsedAt === null ? t('pushview.never-used') : when(device.lastUsedAt)),
                },
                {
                  id: 'menu',
                  header: t('pushview.col.actions'),
                  kind: 'menu',
                  cell: (device) => (
                    <RowMenu
                      name={t('pushview.remove.name', {
                        device: service(device.service),
                        time: exact(device.createdAt),
                      })}
                      testId="push.devices.menu"
                      items={[
                        {
                          id: 'remove',
                          label: t('pushview.remove'),
                          danger: true,
                          disabled: busy,
                          testId: 'push.devices.remove',
                          onSelect: () => void remove(device, device.endpointSha256 === devices.own),
                        },
                      ]}
                    />
                  ),
                },
              ]}
            />
          </div>
        )}
      </div>
    </div>
  );
}

export default PushView;
