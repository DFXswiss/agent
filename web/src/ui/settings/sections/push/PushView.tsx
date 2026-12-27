// Settings section "Push notifications" (rule E-50: the subscriptions live on the hub, only the browser's consent is
// per device). "This device" switches push on or off for this browser; the permission is asked only on that click.
// The browser's limits are shown instead: no push support, notifications blocked, and on an iPhone outside the
// installed app the hint to add it to the home screen first. Below, the first ten push devices of the account from the
// hub (browser service, added, last notification, the mark of this device) with "Remove" and a link to all of them
// (`PushDevicesScreen`); removing this device switches it off here as well. Loaded on demand by `index.tsx`, so neither
// this view nor the push code is part of the first load.
import { useCallback, useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/pushview';
import {
  devicePushOn,
  disablePush,
  enablePush,
  PushError,
  type PushEnv,
  pushSupport,
} from '../../../../core/push/device';
import { CARD_BODY } from '../../../screens/task/look';
import { SectionHead } from '../../SectionHead';
import { Overview, OVERVIEW_LIMIT } from '../../../calm/Overview';
import { ResponsiveTable } from '../../../calm/ResponsiveTable';
import { useI18n } from '../../../i18n';
import { errorCode } from '../../../shell/errors';
import {
  BUTTON,
  DeviceAdded,
  deviceAttributes,
  DeviceMenu,
  DeviceName,
  DEVICES_PATH,
  DevicesFailed,
  DeviceUsed,
  PushNotice,
  usePushDevices,
  usePushEnv,
} from './devices';

/** `env`: the browser to work with (tests); the page's own by default. */
export function PushView({ env: given }: { readonly env?: PushEnv | undefined }) {
  const { t, error, locale } = useI18n();
  const env = usePushEnv(given);
  const { support, iosHint } = useMemo(() => pushSupport(env), [env]);
  const [on, setOn] = useState<boolean | null>(null);
  // removing this device unsubscribes it even when the hub refused: show the state it is in now
  const readOn = useCallback(async () => setOn(await devicePushOn(env)), [env]);
  const found = usePushDevices(env, OVERVIEW_LIMIT, readOn);
  const { devices, reload, remove, busy, setBusy, notice, setNotice } = found;
  const reason = (caught: unknown) => error(errorCode(caught)).title;

  useEffect(() => {
    let live = true;
    void devicePushOn(env).then((value) => live && setOn(value));
    return () => {
      live = false;
    };
  }, [env]);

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
        <PushNotice notice={notice} />
        {devices.kind === 'loading' && (
          <p aria-live="polite" data-testid="push.devices.loading">
            {t('pushview.devices.loading')}
          </p>
        )}
        {devices.kind === 'error' && <DevicesFailed code={devices.code} onRetry={reload} />}
        {devices.kind === 'ready' && devices.list.items.length === 0 && (
          <p data-testid="push.devices.empty">{t('pushview.devices.empty')}</p>
        )}
        {devices.kind === 'ready' && devices.list.items.length > 0 && (
          <Overview total={devices.list.total} allTo={DEVICES_PATH} testId="push.oldest">
            {/* the devices as the design's card table (Device, Added, Last notification, the row's menu), across the
                card */}
            <div className="-mx-4 min-w-0" data-testid="push.devices">
              <ResponsiveTable
                label={t('pushview.devices.title')}
                rows={devices.list.items}
                limit={OVERVIEW_LIMIT}
                getKey={(device) => device.id}
                rowAttributes={deviceAttributes}
                testId="push.table"
                columns={[
                  {
                    id: 'device',
                    header: t('pushview.col.device'),
                    kind: 'title',
                    cell: (device) => <DeviceName device={device} own={device.endpointSha256 === devices.own} />,
                  },
                  {
                    id: 'added',
                    header: t('pushview.col.added'),
                    kind: 'extra',
                    cell: (device) => <DeviceAdded device={device} />,
                  },
                  {
                    id: 'last',
                    header: t('pushview.col.last'),
                    kind: 'time',
                    cell: (device) => <DeviceUsed device={device} />,
                  },
                  {
                    id: 'menu',
                    header: t('pushview.col.actions'),
                    kind: 'menu',
                    cell: (device) => (
                      <DeviceMenu
                        device={device}
                        busy={busy}
                        onRemove={() => void remove(device, device.endpointSha256 === devices.own)}
                      />
                    ),
                  },
                ]}
              />
            </div>
          </Overview>
        )}
      </div>
    </div>
  );
}

export default PushView;
