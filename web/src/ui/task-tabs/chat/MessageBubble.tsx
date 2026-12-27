// One message of the conversation in the DFX Work design (the prototype's `msgLine` of `pages/task.js`): a round mark
// of 32 px with the sender's short sign ("Ag" for the agent, "You" for the reader, "Su" for support, else the initials
// of the person), beside it the bubble - a card of radius 12 with a 1 px line - with the sender's name in bold and the
// time in the quiet monospace on its first line and the text below. The agent's bubble is the surface, a person's the
// quiet tint; both stand on the left, at most 760 px wide, as the prototype draws them. The task tab "Chat" and the
// session page render their prompts and the agent's messages with it (`chat-items/prompt.tsx`,
// `chat-items/session.output.tsx`); the other rows of the conversation stay quiet lines.
import type { ReactNode } from 'react';

export type Sender = 'agent' | 'me' | 'person';

/** The short sign of a person's name: the first letters of its first two words ("Ada Lovelace" -> "AL"). */
export function initials(name: string): string {
  const words = name.trim().split(/\s+/u).filter(Boolean);
  // no word is empty (`filter`)
  const letters = words.slice(0, 2).map((word) => Array.from(word)[0]!);
  return letters.join('').toLocaleUpperCase() || '?';
}

export function MessageBubble({
  sender,
  sign,
  name,
  time,
  extra,
  children,
  testId,
  attributes,
}: {
  readonly sender: Sender;
  /** The short sign in the round mark. */
  readonly sign: string;
  /** The sender's name, bold on the bubble's first line. */
  readonly name: ReactNode;
  /** The time of the message (`EventTime`), beside the name. */
  readonly time: ReactNode;
  /** Words beside the name and time (a channel, a withdrawal). */
  readonly extra?: ReactNode;
  readonly children: ReactNode;
  readonly testId: string;
  readonly attributes?: Readonly<Record<`data-${string}`, string | undefined>>;
}) {
  const agent = sender === 'agent';
  return (
    <article
      className="flex min-w-0 max-w-[760px] items-start gap-4"
      data-testid={testId}
      data-sender={sender}
      {...attributes}
    >
      <span
        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
          agent ? 'bg-gray-900 text-white' : 'border border-gray-200 bg-gray-100 text-gray-900'
        }`}
        aria-hidden="true"
        data-testid={`${testId}.mark`}
      >
        {sign}
      </span>
      <div
        className={`flex min-w-0 flex-1 flex-col gap-2 rounded-xl border border-gray-200 px-4 py-4 ${
          agent ? 'bg-white' : 'bg-gray-50'
        }`}
      >
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-xs">
          <b className="font-semibold text-gray-900">{name}</b>
          <span className="font-mono">{time}</span>
          {extra}
        </div>
        <div className="min-w-0 text-sm text-gray-900">{children}</div>
      </div>
    </article>
  );
}
