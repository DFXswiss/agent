// Chat item `prompt` (06-web.md section 5.2): a right-aligned bubble with the author's name (the verified author of the
// event, named from the org's verified `member.profile`; a person of DFX support as "Support <Name>", ADR-096), plain
// text with its bare URLs as links (`LinkedText`, never Markdown), `CLIP_CHARS` characters at a time (HOT-05). A prompt the queue of the task names as withdrawn is marked
// "Withdrawn", "Being withdrawn" or "Could not be withdrawn" (it had already reached the AI; ADR-083 section 3). The
// files and images of the prompt follow the bubble (ADR-109, `attachments/PromptAttachments.tsx`). A prompt an agent
// signed whose body names the channel `telegram` (a Telegram text of the hosted orchestrator; `core/chat/channel.ts`)
// is marked "via Telegram" next to its author.
import '../../core/i18n/lazy/queue';
import '../../core/i18n/lazy/channel';
import { promptChannel } from '../../core/chat/channel';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import { selectWithdrawal } from '../../core/store/slices/queue';
import { selectDirectory } from '../../core/tasks/directory';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { EventTime } from '../task-tabs/chat/EventTime';
import { LinkedText } from '../task-tabs/chat/LinkedText';
import { useClipped } from '../lists/Clipped';
import { knownPersonName } from '../names/names';
import { useAuthorOverride, useSupportLabel } from '../names/support';
import { PromptAttachments } from '../attachments/PromptAttachments';
import { useTaskOrg } from '../task-org';

/** The name of a prompt's verified author: "You", the member's name, "Support <Name>" (ADR-096) or "Member". */
export function useAuthorName(author: string | null): string {
  const { app } = useAppEnv();
  const { t } = useI18n();
  // the org of the shown task (its page, also at `/orchestrator`), else the active one
  const org = useTaskOrg(useStore((state) => state.session.activeOrg ?? '', app.store));
  const directory = useStore(selectDirectory(org), app.store);
  const me = useStore((state) => state.me.userId, app.store);
  // the support area names authors from `support.info`; a member sees a support person as "Support <Name>" (ADR-096)
  const override = useAuthorOverride(author);
  const support = useSupportLabel(org, author);
  return author === me
    ? t('task.chat.author.you')
    : (override ?? knownPersonName(t, directory, author!) ?? support ?? t('task.chat.author.unknown'));
}

export function Prompt({ item }: ChatItemProps) {
  const { at, author, authorKind, body, eventId, seq } = item as TimelineItem;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const withdrawal = useStore(selectWithdrawal(eventId!), app.store);
  const name = useAuthorName(author);
  const channel = promptChannel(body, authorKind);
  const { shown, more } = useClipped(isRecord(body) && typeof body.text === 'string' ? body.text : '', {
    controls: 'chat',
  });
  return (
    <div
      className="ml-auto flex max-w-[85%] flex-col items-end gap-1"
      data-testid="chat.prompt"
      data-withdrawal={withdrawal ?? undefined}
    >
      <span className="text-xs text-gray-600">
        <span data-testid="chat.prompt.author">{name}</span>
        {channel !== null && (
          <>
            {' '}
            <span className="rounded bg-gray-100 px-1" data-testid="chat.prompt.channel" data-channel={channel}>
              {t(`channel.via.${channel}`)}
            </span>
          </>
        )}{' '}
        <EventTime at={at} />
      </span>
      <p className="whitespace-pre-wrap break-words rounded-lg bg-blue-50 px-4 py-2" data-testid="chat.prompt.text">
        <LinkedText text={shown} />
      </p>
      {more}
      <PromptAttachments seq={seq} body={body} />
      {withdrawal !== null && (
        <span className="text-xs text-gray-600" data-testid="chat.prompt.withdrawal">
          {t(`queue.prompt.${withdrawal}`)}
        </span>
      )}
    </div>
  );
}

export const chatItem: ChatItem = { kind: 'prompt', Component: Prompt };
