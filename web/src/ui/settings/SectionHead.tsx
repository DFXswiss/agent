// The head of a settings section's card that the section draws itself (`ownHead` of the settings registry): its title,
// which is the anchor of the section (`sectionAnchor`), and its tools at the right - the design's card head, whose
// tools act on the section's own state (the personal rules' "Remove rules" and "Save rules", push's "On this device").
import type { ReactNode } from 'react';
import { CARD_HEAD, CARD_TITLE, TOOLS } from '../screens/task/look';
import { sectionAnchor } from './pages';

export function SectionHead(props: {
  readonly id: string;
  readonly title: string;
  /** The (i) of the title (`calm/Info.tsx`), beside it. */
  readonly info?: ReactNode;
  readonly children?: ReactNode;
}) {
  return (
    <div className={CARD_HEAD}>
      <h2 id={sectionAnchor(props.id)} className={CARD_TITLE}>
        {props.title}
      </h2>
      {props.info}
      {props.children !== undefined && <div className={TOOLS}>{props.children}</div>}
    </div>
  );
}
