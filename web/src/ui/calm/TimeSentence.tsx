// A time inside a sentence of the catalog on a calm page (ADR-796, 06-web.md section 12.4): the sentence as the catalog
// words it ("Last seen {time}"), its time the kit's `TimeLabel` - the design's look of a time, the exact local time on
// hover and on demand -, never a time the page formats on its own.
import { TimeLabel, type TimeLabelProps } from './TimeLabel';

/** The stand-in a sentence of the catalog gets for its time. */
const TIME_MARK = '\u0000time\u0000';

/** A sentence of the catalog whose time is a `TimeLabel`: `text` renders the sentence with the given stand-in for its
 *  time. A sentence without it stays text alone. */
export function TimeSentence({ text, ...label }: TimeLabelProps & { readonly text: (time: string) => string }) {
  const [before, ...rest] = text(TIME_MARK).split(TIME_MARK);
  if (rest.length === 0) return <>{before}</>;
  return (
    <>
      {before}
      <TimeLabel {...label} />
      {rest.join('')}
    </>
  );
}
