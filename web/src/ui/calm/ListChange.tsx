// What a screen reader hears when a search, a filter or an order changed a full list (06-web.md section 12.3c, C4): one
// polite live region that stays mounted and says, without a number, that the list was updated, or in the words of the
// page that no row is left. Each change is a round of its own of the shared `LiveRegion`, so two searches in a row with
// the same words are both heard. The first list of a page is no change, and while a list is read nothing is said: its
// answer is.
import '../../core/i18n/lazy/calm';
import { useState } from 'react';
import { LiveRegion } from '../a11y/LiveRegion';
import { useI18n } from '../i18n';

export interface ListChangeProps {
  /** The chosen view (the search, the filters and the order) as one text: another text is another view. */
  readonly view: string;
  /** The key of the sentence that no row is left for the view, null while there are rows. */
  readonly none: string | null;
  /** False while the list is not read: nothing is said until it is. */
  readonly ready: boolean;
  /** True while a typed text waits to be asked for (default false): nothing is said until it was, or until the typing
   *  is back at the view shown. */
  readonly resting?: boolean;
  readonly testId: string;
}

interface Said {
  readonly view: string;
  readonly text: string;
  /** The list was read again since: its answer is said, also for the same view. */
  readonly away: boolean;
  readonly round: number;
}

export function ListChange({ view, none, ready, resting = false, testId }: ListChangeProps) {
  const { t } = useI18n();
  const text = none ?? 'calm.list.changed';
  // what the region said last, null before the first list (state derived during render, no effect)
  const [said, setSaid] = useState<Said | null>(null);
  if (!ready) {
    if (said !== null && !said.away) setSaid({ ...said, away: true });
  } else if (said === null) {
    setSaid({ view, text, away: false, round: 0 });
  } else if (!resting && (said.away || said.view !== view || said.text !== text)) {
    setSaid({ view, text, away: false, round: said.round + 1 });
  }
  return <LiveRegion text={said === null ? '' : t(said.text)} round={said?.round ?? 0} testId={testId} />;
}
