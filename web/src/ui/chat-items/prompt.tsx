// Chat item `prompt` (06-web.md section 5.2): the design's message (`MessageBubble`: the round mark "You", "Su" or the
// person's initials and the bubble in the quiet tint) with the author's name (the verified author of the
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
import { workManagementOn } from '../../core/work/features';
import { mentionClip } from '../../core/work/watchers';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { EventTime } from '../task-tabs/chat/EventTime';
import { MentionText } from '../task-tabs/chat/MentionText';
import { useClipped } from '../lists/Clipped';
import { knownPersonName } from '../names/names';
import { useAuthorOverride, useSupportLabel } from '../names/support';
import { PromptAttachments } from '../attachments/PromptAttachments';
import { useTaskOrg } from '../task-org';
import { initials, MessageBubble } from '../task-tabs/chat/MessageBubble';

/** A prompt's verified author: its name ("You", the member's name, "Support <Name>" (ADR-096) or "Member"), whether it
 *  is the reader and whether the name is the one of a person of DFX support. */
function useAuthor(author: string | null): { readonly name: string; readonly me: boolean; readonly support: boolean } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  // the org of the shown task (its page, also at `/orchestrator`), else the active one
  const org = useTaskOrg(useStore((state) => state.session.activeOrg ?? '', app.store));
  const directory = useStore(selectDirectory(org), app.store);
  const me = useStore((state) => state.me.userId, app.store);
  // the support area names authors from `support.info`; a member sees a support person as "Support <Name>" (ADR-096)
  const override = useAuthorOverride(author);
  const support = useSupportLabel(org, author);
  if (author === me) return { name: t('task.chat.author.you'), me: true, support: false };
  const known = override ?? knownPersonName(t, directory, author!);
  if (known !== null && known !== undefined) return { name: known, me: false, support: false };
  if (support !== null && support !== undefined) return { name: support, me: false, support: true };
  return { name: t('task.chat.author.unknown'), me: false, support: false };
}

/** The name of a prompt's verified author: "You", the member's name, "Support <Name>" (ADR-096) or "Member". */
export function useAuthorName(author: string | null): string {
  return useAuthor(author).name;
}

export function Prompt({ item }: ChatItemProps) {
  const { at, author, authorKind, body, eventId, seq } = item as TimelineItem;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const withdrawal = useStore(selectWithdrawal(eventId!), app.store);
  const { name, me, support } = useAuthor(author);
  const channel = promptChannel(body, authorKind);
  // while work management is on a clip never cuts a mention in half (`mentionClip`, WM-17); off, the clip of before
  const mentions = useStore(workManagementOn, app.store);
  const { shown, more } = useClipped(isRecord(body) && typeof body.text === 'string' ? body.text : '', {
    controls: 'chat',
    ...(mentions && { boundary: mentionClip }),
  });
  // the round mark of the design: "You" for the reader, "Su" for support, else the person's initials
  const sign = me ? t('task.chat.mark.you') : support ? t('task.chat.mark.support') : initials(name);
  return (
    <MessageBubble
      sender={me ? 'me' : 'person'}
      sign={sign}
      name={<span data-testid="chat.prompt.author">{name}</span>}
      time={<EventTime at={at} />}
      extra={
        channel !== null && (
          <span className="text-gray-600" data-testid="chat.prompt.channel" data-channel={channel}>
            {t(`channel.via.${channel}`)}
          </span>
        )
      }
      testId="chat.prompt"
      attributes={{ 'data-withdrawal': withdrawal ?? undefined }}
    >
      <p className="whitespace-pre-wrap break-words" data-testid="chat.prompt.text">
        <MentionText text={shown} />
      </p>
      {more}
      <PromptAttachments seq={seq} body={body} />
      {withdrawal !== null && (
        <span className="text-xs text-gray-600" data-testid="chat.prompt.withdrawal">
          {t(`queue.prompt.${withdrawal}`)}
        </span>
      )}
    </MessageBubble>
  );
}

export const chatItem: ChatItem = { kind: 'prompt', Component: Prompt };
