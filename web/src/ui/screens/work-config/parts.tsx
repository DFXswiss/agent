// Parts shared by the configuration pages of work management (WM-19a): the name of a configured object as the reader
// sees it, the line that says what an action did, and what a page shows to a reader who cannot open the organization's
// configuration (invariant 16).
import { useEffect, useRef } from 'react';
import { requestErrorCode } from '../../../core/requests/client';
import { SendError } from '../../../core/tasks/send';
import type { ConfigName } from '../../../core/work/config';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/workconfig';

/** The code of a failed save: the refusal of the sealed name's write (`SendError` of `changeOrgEvent`, among them
 *  `locked` for a name this browser cannot open) or of a hub request. */
export function writeCode(error: unknown): string {
  return error instanceof SendError ? error.code : requestErrorCode(error);
}

/** The code `changeOrgEvent` refuses a name with that this browser cannot open: it cannot be replaced here. */
export const NAME_LOCKED = 'locked';

/** A field of a dialog (the capture form's look). */
export const INPUT = 'min-h-11 w-full rounded border border-gray-300 px-2';

/** A section of a page with its heading. */
export const SECTION = 'flex min-w-0 flex-col gap-2';
export const SECTION_TITLE = 'text-lg font-semibold text-theme-text';

/** The text of a name: the sealed name, or the page's words for a row without one or one this browser cannot open. */
export function nameText(name: ConfigName | undefined, t: (key: string) => string, area: 'types' | 'resolutions') {
  if (name?.kind === 'named') return name.name;
  return t(name?.kind === 'locked' ? `workconfig.${area}.locked` : `workconfig.${area}.unnamed`);
}

/** What an action of the page did: said politely when it is done, as an alert when it failed. */
export interface Notice {
  readonly tone: 'done' | 'failed';
  readonly text: string;
  /** Take the focus: the control the action came from went (a row that left the list). */
  readonly focus?: boolean;
  /** A new notice of the same text is said again. */
  readonly seq: number;
}

/** The line of a notice (`Notice`). With `focus` it catches the focus when the focus fell to the page's body - the row
 *  whose menu was used left the list or moved -, at a render until the page's re-read of that action answered
 *  (`settled`); a render after it that finds the focus on another element disarms it for good, so a focus the person
 *  kept or moved elsewhere is never taken, also not by a later render (an event arriving). */
export function NoticeLine({
  notice,
  testId,
  settled,
}: {
  readonly notice: Notice | null;
  readonly testId: string;
  /** Whether the page's read after the action answered (the list shows what the action did). */
  readonly settled: boolean;
}) {
  const line = useRef<HTMLParagraphElement>(null);
  // the notice whose focus was caught or given up: a later render never takes it for it
  const done = useRef(0);
  useEffect(() => {
    if (notice?.focus !== true || done.current === notice.seq) return;
    const active = document.activeElement;
    if (active === null || active === document.body) {
      line.current?.focus();
      done.current = notice.seq;
    } else if (settled) {
      // the list shows what the action did and the focus is elsewhere: the person has it, never take it later
      done.current = notice.seq;
    }
  });
  if (notice === null) return null;
  return (
    <p
      ref={line}
      key={notice.seq}
      tabIndex={-1}
      className={`text-sm outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ${
        notice.tone === 'failed' ? 'text-theme-danger-text' : 'text-theme-text-body'
      }`}
      role={notice.tone === 'failed' ? 'alert' : 'status'}
      data-testid={testId}
      data-tone={notice.tone}
    >
      {notice.text}
    </p>
  );
}

/** What a page shows to a reader whose verified log gives no right on the organization's scope (invariant 16). */
export function NotOpen({ testId }: { readonly testId: string }) {
  const { t } = useI18n();
  return (
    <p className="text-sm text-theme-text-body" data-testid={testId}>
      {t('workconfig.not-open')}
    </p>
  );
}
