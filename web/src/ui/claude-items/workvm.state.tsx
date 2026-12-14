// Claude Code item `workvm.state` (13-work-vm.md sections 8 and 10): a work VM started, was created, stopped or
// deleted – a state of the platform, drawn as Claude Code draws its own status lines: a dim `✻` line with the title,
// the size and resources and, once stopped or deleted, the runtime. A body that does not follow the contract is a dim
// line with the code. The detailed transcript (Ctrl+O) puts the time above it.
import type { TimelineItem } from '../../core/chat/timeline';
import { formatRuntime, parseWorkvmState, sizeText } from '../../core/chat/workvm';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useStateTitle } from '../chat-items/workvm.state';
import { useI18n } from '../i18n';
import { ClaudeLine, Meta } from '../task-tabs/terminal/look';
import { ClaudeInvalid } from './workvm.run';
import '../../core/i18n/lazy/workvm';

function State({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t, locale } = useI18n();
  const stateTitle = useStateTitle();
  const vm = parseWorkvmState(body);
  if (vm === null) return <ClaudeInvalid />;
  const gib = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  const parts = [
    stateTitle(vm),
    t('workvm.state.resources', {
      size: t(sizeText(vm).key, sizeText(vm).values),
      cpus: vm.cpus,
      memory: gib.format(vm.memory_mib / 1024),
      disk: vm.disk_gib,
    }),
    ...(vm.state === 'deleted' || vm.state === 'stopped'
      ? [t('workvm.state.runtime', { runtime: formatRuntime(vm.runtime_ms) })]
      : []),
  ];
  return (
    <div data-testid="chat.workvm.state" data-state={vm.state} data-workvm={vm.workvm_id}>
      <Meta at={at} who={null} />
      <ClaudeLine dim>
        <span aria-hidden="true">{'✻ '}</span>
        {parts.join(' · ')}
      </ClaudeLine>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'workvm.state', Component: State };
