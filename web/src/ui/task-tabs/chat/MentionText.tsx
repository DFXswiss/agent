// The text of a prompt with its mentions (ADR-906 section 9; work package WM-17): while the hub has work management on, a
// mention `@[<name>](user:<id>)` reads as `@<name>`, marked for the eye and named the same for a screen reader; every
// other part keeps its links (`LinkedText`). While the switch is off the text renders exactly as before.
import { workManagementOn } from '../../../core/work/features';
import { mentionParts } from '../../../core/work/watchers';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { LinkedText } from './LinkedText';

export function MentionText({ text }: { readonly text: string }) {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  if (!on) return <LinkedText text={text} />;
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
