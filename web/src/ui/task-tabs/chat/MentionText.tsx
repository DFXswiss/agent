// The text of a prompt with its mentions (ADR-906 section 9; work package WM-17): while the hub has work management on, a
// mention `@[<name>](user:<id>)` reads as `@<name>`, marked for the eye and named the same for a screen reader; every
// other part keeps its links (`LinkedText`). While the switch is off the text renders exactly as before: with its links
// where the place linked them before (`off` `linked`, the chat's prompt), else as plain text (`off` `plain`, the queue).
import { workManagementOn } from '../../../core/work/features';
import { mentionParts } from '../../../core/work/watchers';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { LinkedText } from './LinkedText';

export function MentionText({
  text,
  off = 'linked',
}: {
  readonly text: string;
  /** How the place rendered the text before work management: with its bare URLs as links, or as plain text. */
  readonly off?: 'linked' | 'plain';
}) {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  if (!on) return off === 'plain' ? <>{text}</> : <LinkedText text={text} />;
  return (
    <>
      {mentionParts(text).map((part, index) =>
        part.kind === 'text' ? (
          <LinkedText key={index} text={part.text} />
        ) : (
          <span
            key={index}
            className="font-medium text-theme-accent-text"
            data-testid="chat.mention.inline"
            data-user={part.user}
          >
            @{part.name}
          </span>
        ),
      )}
    </>
  );
}
