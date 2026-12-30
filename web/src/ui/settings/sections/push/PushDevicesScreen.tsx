// Every push device of the account, the list page `/settings/preferences/push` below the page "Preferences"
// (06-web.md section 10.6): newest first, as the hub sends them - an account has at most 20, so one answer is the whole
// list, which the search and the orders cover -, each with "Remove" in its row menu as in the section "Push
// notifications".
import '../../../../core/i18n/lazy/pushview';
import { DEVICES_MAX, type PushDevice } from '../../../../core/push/api';
import type { PushEnv } from '../../../../core/push/device';
import { FullListPage } from '../../../calm/FullListPage';
import { byLatest } from '../../../calm/orders';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useListSorts } from '../../../screens/task/work/sorts';
import {
  DeviceAdded,
  deviceAttributes,
  DeviceMenu,
  DeviceName,
  DevicesFailed,
  DeviceUsed,
  PushNotice,
  useDeviceWords,
  usePushDevices,
  usePushEnv,
} from './devices';

interface Item {
  readonly device: PushDevice;
  readonly own: boolean;
  readonly busy: boolean;
  readonly onRemove: () => void;
}

const keyOf = (item: Item): string => item.device.id;
const attributesOf = (item: Item) => deviceAttributes(item.device);
const lastAt = (item: Item) => item.device.lastUsedAt;

function DeviceRow({ item }: RowProps<Item>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 items-start gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <DeviceName device={item.device} own={item.own} />
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-600">
          <span>
            {t('pushview.col.added')}: <DeviceAdded device={item.device} />
          </span>
          <span>
            {t('pushview.col.last')}: <DeviceUsed device={item.device} />
          </span>
        </div>
      </div>
      <DeviceMenu device={item.device} busy={item.busy} onRemove={item.onRemove} />
    </div>
  );
}

/** `env`: the browser to work with (tests); the page's own by default. */
export function PushDevicesScreen({ env: given }: { readonly env?: PushEnv | undefined }) {
  const { t } = useI18n();
  const env = usePushEnv(given);
  const { devices, reload, remove, busy, notice } = usePushDevices(env, DEVICES_MAX);
  const list = devices.kind === 'ready' ? devices.list : null;
  const items = (list?.items ?? []).map((device): Item => {
    const mine = device.id === list?.own;
    return { device, own: mine, busy, onRemove: () => void remove(device, mine) };
  });
  const { service } = useDeviceWords();
  const nameOf = ({ device }: Item) => service(device.service);
  const others = [{ id: 'last', label: t('pushview.sort.last'), compare: byLatest(lastAt) }];
  const sorts = useListSorts(items, keyOf, { given: 'newest', back: true, name: nameOf, others });
  return (
    <FullListPage<Item>
      listId="settings.push"
      title={t('pushview.devices.title')}
      back={{ to: '/settings/preferences', label: t('shell.page.preferences') }}
      intro={
        <>
          <PushNotice notice={notice} />
          {devices.kind === 'error' && <DevicesFailed code={devices.code} onRetry={reload} />}
        </>
      }
      items={items}
      getKey={keyOf}
      Row={DeviceRow}
      rowAttributes={attributesOf}
      text={(item) => [nameOf(item), item.own ? t('pushview.this-device') : ''].join(' ')}
      sorts={sorts}
      ready={list !== null}
      empty={
        devices.kind === 'loading' ? (
          <p data-testid="push.devices.loading">{t('pushview.devices.loading')}</p>
        ) : (
          devices.kind === 'ready' && <p data-testid="push.devices.empty">{t('pushview.devices.empty')}</p>
        )
      }
      testId="push.all"
    />
  );
}
