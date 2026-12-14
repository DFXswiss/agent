// The type and priority icons of work management (ADR-906 section 10, "Lozenges, icons, avatars"; work package WM-06).
// They continue the client's own pattern of icon path data (`ui/shell/icons.tsx`: a 24 px grid, a 2 px stroke, no icon
// package): the type icons take their path data from Lucide (ISC licence; `LICENSE-Lucide.txt` beside this file), the
// priority signal is the client's own. The pairing of shape and colour is the platform's own (ADR-906 section 10): an
// epic is stacked layers, a story an open book, a task a circle with a dot, a bug a warning triangle, a sub-task a corner
// arrow; priority is a signal of one to four bars. No icon, name or colour of another product is used.
//
// `TYPE_PATHS` holds one drawing per code of the hub's closed list of icon codes (`ICONS` of `core/work/codes.ts`,
// `issue_icon` of `contracts/common.json`); `tests/ui/work/parts.test.tsx` fails for a code without a drawing and for a
// drawing without a code, so a new code is added in both places in one pull request.
import type { IconCode, UrgencyCode } from '../../core/work/codes';

/** The path data of each type icon code: one or more paths on the 24 px grid. */
export const TYPE_PATHS: Readonly<Record<IconCode, readonly string[]>> = {
  // layers
  epic: [
    'M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z',
    'M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12',
    'M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17',
  ],
  // book-open
  story: [
    'M12 5v16',
    'M20.001 19A2 2 0 0 0 22 17V5a2 2 0 0 0-1.999-2L16 3.002A5 5 0 0 0 12 5a5 5 0 0 0-4-2H4a2 2 0 0 0-2 2v12a2 2 0 0 0 1.999 2H8a5 5 0 0 1 4 2 5 5 0 0 1 4-2z',
  ],
  // circle-dot
  task: ['M11 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0', 'M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0'],
  // triangle-exclamation-point
  bug: ['m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3', 'M12 9v4', 'M12 17h.01'],
  // corner-down-right
  subtask: ['m15 10 5 5-5 5', 'M4 4v7a4 4 0 0 0 4 4h12'],
  // puzzle
  feature: [
    'M15.39 4.39a1 1 0 0 0 1.68-.474 2.5 2.5 0 1 1 3.014 3.015 1 1 0 0 0-.474 1.68l1.683 1.682a2.414 2.414 0 0 1 0 3.414L19.61 15.39a1 1 0 0 1-1.68-.474 2.5 2.5 0 1 0-3.014 3.015 1 1 0 0 1 .474 1.68l-1.683 1.682a2.414 2.414 0 0 1-3.414 0L8.61 19.61a1 1 0 0 0-1.68.474 2.5 2.5 0 1 1-3.014-3.015 1 1 0 0 0 .474-1.68l-1.683-1.682a2.414 2.414 0 0 1 0-3.414L4.39 8.61a1 1 0 0 1 1.68.474 2.5 2.5 0 1 0 3.014-3.015 1 1 0 0 1-.474-1.68l1.683-1.682a2.414 2.414 0 0 1 3.414 0z',
  ],
  // trending-up
  improvement: ['M16 7h6v6', 'm22 7-8.5 8.5-5-5L2 17'],
  // flask-conical
  spike: [
    'M14 2v6a2 2 0 0 0 .245.96l5.51 10.08A2 2 0 0 1 18 22H6a2 2 0 0 1-1.755-2.96l5.51-10.08A2 2 0 0 0 10 8V2',
    'M6.453 15h11.094',
    'M8.5 2h7',
  ],
  // search
  research: ['m21 21-4.34-4.34', 'M3 11a8 8 0 1 0 16 0a8 8 0 1 0-16 0'],
  // siren
  incident: [
    'M7 18v-6a5 5 0 1 1 10 0v6',
    'M5 21a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-1a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2z',
    'M21 12h1',
    'M18.5 4.5 18 5',
    'M2 12h1',
    'M12 2v1',
    'm4.929 4.929.707.707',
    'M12 12v6',
  ],
  // shield-exclamation-point
  risk: [
    'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z',
    'M12 8v4',
    'M12 16h.01',
  ],
  // circle-question-mark
  question: ['M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0', 'M9 9.5a3 2.5 0 0 1 6 0c0 2-2 2-3 3.5', 'M12 17h.01'],
  // wrench
  chore: [
    'M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.106-3.105c.32-.322.863-.22.983.218a6 6 0 0 1-8.259 7.057l-7.91 7.91a1 1 0 0 1-2.999-3l7.91-7.91a6 6 0 0 1 7.057-8.259c.438.12.54.662.219.984z',
  ],
  // test-tube
  test: ['M14.5 2v17.5c0 1.4-1.1 2.5-2.5 2.5s-2.5-1.1-2.5-2.5V2', 'M8.5 2h7', 'M14.5 16h-5'],
  // file-text
  documentation: [
    'M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z',
    'M14 2v5a1 1 0 0 0 1 1h5',
    'M10 9H8',
    'M16 13H8',
    'M16 17H8',
  ],
  // palette
  design: [
    'M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8z',
    'M13 6.5a.5 .5 0 1 0 1 0a.5 .5 0 1 0-1 0',
    'M17 10.5a.5 .5 0 1 0 1 0a.5 .5 0 1 0-1 0',
    'M6 12.5a.5 .5 0 1 0 1 0a.5 .5 0 1 0-1 0',
    'M8 7.5a.5 .5 0 1 0 1 0a.5 .5 0 1 0-1 0',
  ],
};

/** The number of lit bars of the priority signal of each urgency (low to urgent). */
export const PRIORITY_BARS: Readonly<Record<UrgencyCode, number>> = { low: 1, normal: 2, high: 3, urgent: 4 };

/** The four bars of the priority signal, from the shortest to the tallest, on the 24 px grid. */
export const BAR_PATHS: readonly string[] = ['M5 20v-3', 'M10 20v-7', 'M15 20v-11', 'M20 20v-15'];

/** A stroke icon of path data (the pattern of `ShellIcon`): decorative, its name is said by the part around it. */
export function PathIcon({
  paths,
  className,
  testId,
}: {
  readonly paths: readonly string[];
  readonly className: string;
  readonly testId?: string;
}) {
  return (
    <svg
      aria-hidden="true"
      className={`${className} shrink-0 fill-none stroke-current stroke-2`}
      strokeLinecap="round"
      strokeLinejoin="round"
      viewBox="0 0 24 24"
      data-testid={testId}
    >
      {paths.map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  );
}
