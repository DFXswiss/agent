// Chat item `mac.state` (17-dedicated-mac.md section 8, ADR-325): the dedicated Mac of a session – waiting for a free
// box (its place and why), assigned (box, model, chip, until when) or released (with the reason and its runtime in
// h/min/s) – and the purpose the session gave. A body that does not follow the contract is a neutral row with a code,
// never content.
import type { TimelineItem } from '../../core/chat/timeline';
import { formatRuntime } from '../../core/chat/workvm';
import { parseTime } from '../../core/encoding/time';
import { macTitleKey, parseMacState } from '../../core/mac/state';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { Invalid } from './workvm.run';
import '../../core/i18n/lazy/mac';

function State({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t } = useI18n();
  const mac = parseMacState(body);
  if (mac === null) return <Invalid />;
  const reason = mac.reason === null ? '' : t(`mac.reason.${mac.reason}`);
  return (
    <div
      className="flex flex-col gap-1 rounded-lg border border-gray-200 p-4 text-sm"
      data-testid="chat.mac.state"
      data-state={mac.state}
      data-mac={mac.mac_id}
    >
      <p className="flex flex-wrap items-center gap-x-2">
        <span className="font-medium" data-testid="chat.mac.state.title">
          {t(`mac.${macTitleKey(mac)}`, { reason, position: mac.position ?? 0 })}
        </span>
        <EventTime at={at} />
      </p>
      <p className="text-gray-700" data-testid="chat.mac.state.purpose">
        {mac.purpose}
      </p>
      {mac.box !== null && (
        <p className="text-gray-700" data-testid="chat.mac.state.box">
          {t('mac.box', { box: mac.box, model: mac.model ?? '', chip: mac.chip ?? '' })}
        </p>
      )}
      {mac.state === 'assigned' && mac.until !== null && (
        <p className="flex items-baseline gap-1 text-gray-700" data-testid="chat.mac.state.until">
          {t('mac.until')} <EventTime at={parseTime(mac.until)} />
        </p>
      )}
      {mac.state === 'released' && mac.box !== null && (
        <p className="text-gray-700" data-testid="chat.mac.state.runtime">
          {t('mac.runtime', { runtime: formatRuntime(mac.runtime_ms) })}
        </p>
      )}
      {mac.state === 'released' && mac.box !== null && (
        <p className="text-xs text-gray-600" data-testid="chat.mac.state.erase">
          {t('mac.erase')}
        </p>
      )}
    </div>
  );
}

export const chatItem: ChatItem = { kind: 'mac.state', Component: State };
