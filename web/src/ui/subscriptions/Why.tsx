// The (i) of every figure of "My subscriptions" (2026-12-02): a button next to "net x% free" of a total (a category or
// a provider), of a subscription and next to "x% free" of each of its windows; a click or a tap opens the responsive
// sheet (`Sheet`: a modal dialog, full screen on a phone, keyboard operable, focus back on the button when it closes)
// with how exactly that figure is computed from the measurements, with the numbers of that line. The texts follow the
// functions that compute the figure – `factors` and `windowProduct` (`accountFree`) for a subscription and its windows,
// `headlineParts` (`headlineOf`) for a total – so they show the same numbers the line shows.
import { type ReactNode, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  type AccountFree,
  factors,
  type Factor,
  headlineParts,
  type HeadlinePart,
  isFable,
  type LeftOut,
  type SubscriptionRow,
  uncountedWindows,
  viewOnly,
} from '../../core/subscriptions/subscriptions';
import { Sheet } from '../responsive/Sheet';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { percent, useTexts } from './texts';

/** The (i) button and, opened, its sheet titled `title` with `children`. The sheet is rendered into the document body:
 *  a dialog is not part of the markup of the line the button stands in (no line handles its clicks or keys). */
export function Explain({
  figure,
  title,
  testId,
  children,
}: {
  /** The figure it explains, as shown: the button is named by it ("How “net 40% free” is computed"). */
  readonly figure: string;
  readonly title: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t } = useTexts();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        aria-label={t('subscriptions.why.open', { figure })}
        aria-haspopup="dialog"
        // a full touch target (44 × 44) around an icon of the size of the text: the negative margin keeps the line as
        // high as the text
        className="-my-3 -mr-3 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-blue-800"
        onClick={() => setOpen(true)}
        data-testid={testId}
      >
        <svg viewBox="0 0 20 20" className="h-4 w-4" aria-hidden="true" focusable="false">
          <circle cx="10" cy="10" r="8.75" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <circle cx="10" cy="6" r="1.25" fill="currentColor" />
          <path d="M10 9v6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
      </button>
      {open &&
        createPortal(
          <Sheet title={title} testId={`${testId}.sheet`} onClose={() => setOpen(false)}>
            <div className="flex flex-col gap-2 text-sm" data-testid={`${testId}.text`}>
              {children}
            </div>
            <button
              type="button"
              className={`${BUTTON} self-start`}
              onClick={() => setOpen(false)}
              data-testid={`${testId}.close`}
            >
              {t('subscriptions.why.close')}
            </button>
          </Sheet>,
          document.body,
        )}
    </>
  );
}

/** One line of a list of the sheet. */
function Item({ children, testId }: { readonly children: ReactNode; readonly testId: string }) {
  return (
    <li className="tabular-nums" data-testid={testId}>
      {children}
    </li>
  );
}

/** The measurement behind a figure: its age and where it comes from. */
function Measured({ row, now }: { readonly row: SubscriptionRow; readonly now: number }) {
  const { t, age } = useTexts();
  if (row.reading === null) return null;
  return (
    <p className="text-gray-700" data-testid="subscriptions.why.measured">
      {t('subscriptions.why.measured', {
        age: age(row.reading.fetchedAt, now),
        source: t(row.source === 'operator' ? 'subscriptions.by.file' : 'subscriptions.by.device'),
      })}
    </p>
  );
}

/** A counted window as a factor: what was used and what is left (free again once its reset passed). */
function useFactorText() {
  const { t, windowName, clock } = useTexts();
  return (factor: Factor): string =>
    factor.reset
      ? t('subscriptions.why.factor.reset', {
          window: windowName(factor.window),
          used: percent(factor.usedPercent),
          at: clock(factor.resetsAt!),
          free: percent(factor.free),
        })
      : t('subscriptions.why.factor', {
          window: windowName(factor.window),
          used: percent(factor.usedPercent),
          free: percent(factor.free),
        });
}

/**
 * The (i) of "net x% free" of a subscription (`accountFree`): usable, the product of what is left of its counted
 * windows (`factors`, `windowProduct`) with the windows that are no factor (`uncountedWindows`); used up by the hub's
 * state, 0 % until its release; a token file the hub counts as neither, 0 %.
 */
export function WhyAccount({
  row,
  figure,
  fable,
  now,
}: {
  readonly row: SubscriptionRow;
  readonly figure: AccountFree;
  /** The switch "Fable": which windows the figure combines. */
  readonly fable: boolean;
  readonly now: number;
}) {
  const { t, rowName, netText, windowName, release } = useTexts();
  const factorText = useFactorText();
  const windows = row.reading?.windows ?? [];
  const counted = factors(windows, now);
  const uncounted = uncountedWindows(windows);
  const state = row.usage?.state;
  const shown = netText(figure.freePercent);
  return (
    <Explain
      figure={shown}
      title={t('subscriptions.why.title', { figure: shown, name: rowName(row) })}
      testId="subscriptions.account.why"
    >
      {state === 'usable' ? (
        <p>{t('subscriptions.why.product')}</p>
      ) : state === 'exhausted' ? (
        <>
          <p data-testid="subscriptions.why.exhausted">{t('subscriptions.why.exhausted')}</p>
          <p data-testid="subscriptions.why.release">
            {figure.at === null ? t('subscriptions.again.open') : release('subscriptions.again', figure.at, now)}
          </p>
        </>
      ) : (
        // a token file names its state; a record measured by a token file of its name has none of its own
        <p data-testid="subscriptions.why.other">
          {row.state === null
            ? t('subscriptions.why.other.record')
            : t('subscriptions.why.other', { state: row.state })}
        </p>
      )}
      {state !== 'usable' && counted.length > 0 && <p>{t('subscriptions.why.windows')}</p>}
      {counted.length > 0 && (
        <ul className="list-disc pl-5">
          {counted.map((factor) => (
            <Item key={factor.window} testId="subscriptions.why.factor">
              {factor.binds ? factorText(factor) : t('subscriptions.why.factor.within', { factor: factorText(factor) })}
            </Item>
          ))}
        </ul>
      )}
      {state === 'usable' && (
        <p className="font-semibold tabular-nums" data-testid="subscriptions.why.formula">
          {t('subscriptions.why.formula', {
            formula: counted
              .filter((factor) => factor.binds)
              .map((factor) => percent(factor.free))
              .join(' × '),
            p: percent(figure.freePercent),
          })}
        </p>
      )}
      {/* which windows this view combines (the switch "Fable", ADR-091 section 3a): a token file – also the one a
          record of its name is measured by (it brings its windows for Fable, `fileFable`), also without a window –
          names its one fullest window */}
      {row.source === 'operator' || row.fableWindows !== null ? (
        <p data-testid="subscriptions.why.file">
          {t(fable ? 'subscriptions.why.file.fable' : 'subscriptions.why.file')}
        </p>
      ) : !fable ? (
        <p data-testid="subscriptions.why.general">{t('subscriptions.why.general')}</p>
      ) : counted.some((factor) => isFable(factor.window)) ? (
        <p data-testid="subscriptions.why.fable">{t('subscriptions.why.fable')}</p>
      ) : (
        <p data-testid="subscriptions.why.fable">{t('subscriptions.why.fable.none')}</p>
      )}
      {uncounted.length > 0 && (
        <p data-testid="subscriptions.why.uncounted">
          {t('subscriptions.why.uncounted', { windows: uncounted.map((found) => windowName(found.window)).join(', ') })}
        </p>
      )}
      {viewOnly(row) && <p data-testid="subscriptions.why.view">{t('subscriptions.why.view')}</p>}
      <Measured row={row} now={now} />
    </Explain>
  );
}

/** The (i) of "x% free" of one counted window of a subscription: 100 % less the used share, at least 0 %, free again
 *  once its reset passed (`freePercent`); a factor of the subscription's figure. */
export function WhyWindow({
  row,
  factor,
  now,
}: {
  readonly row: SubscriptionRow;
  readonly factor: Factor;
  readonly now: number;
}) {
  const { t, rowName, freeText, windowName, clock } = useTexts();
  const shown = freeText(factor.free);
  return (
    <Explain
      figure={shown}
      title={t('subscriptions.why.window.title', {
        figure: shown,
        window: windowName(factor.window),
        name: rowName(row),
      })}
      testId="subscriptions.account.window.why"
    >
      <p className="tabular-nums" data-testid="subscriptions.why.window">
        {factor.reset
          ? t('subscriptions.why.window.reset', {
              used: percent(factor.usedPercent),
              at: clock(factor.resetsAt!),
              free: percent(factor.free),
            })
          : t('subscriptions.why.window.used', { used: percent(factor.usedPercent), free: percent(factor.free) })}
      </p>
      <p data-testid="subscriptions.why.window.role">
        {t(factor.binds ? 'subscriptions.why.window.factor' : 'subscriptions.why.window.within')}
      </p>
      <Measured row={row} now={now} />
    </Explain>
  );
}

const LEFT: readonly LeftOut[] = ['category', 'unmeasured', 'unreadable', 'no-figure'];

/**
 * The (i) of "net x% free" of a total – a category of the page or a provider (`headlineOf`): the mean of the figures of
 * the subscriptions it counts, each weighted equally, with every figure, the sum and the count, and the subscriptions
 * left out and why (`headlineParts`). `view`: the total of the subscriptions only to look at.
 */
export function WhyTotal({
  name,
  rows,
  free,
  view,
  fable,
  now,
  testId,
}: {
  readonly name: string;
  readonly rows: readonly SubscriptionRow[];
  /** The total as the line shows it. */
  readonly free: number;
  readonly view: boolean;
  /** The switch "Fable": which windows every figure combines. */
  readonly fable: boolean;
  readonly now: number;
  readonly testId: string;
}) {
  const { t, rowName, netText } = useTexts();
  const parts = headlineParts(rows, now, view);
  const counted = parts.flatMap((part) => (part.left === null ? [part] : []));
  const left = (reason: LeftOut): HeadlinePart[] => parts.filter((part) => part.left === reason);
  const shown = netText(free);
  return (
    <Explain figure={shown} title={t('subscriptions.why.title', { figure: shown, name })} testId={testId}>
      <p data-testid="subscriptions.why.mode">
        {t(fable ? 'subscriptions.why.mode.fable' : 'subscriptions.why.mode.general')}
      </p>
      <p>{t('subscriptions.why.mean')}</p>
      <ul className="list-disc pl-5">
        {counted.map((part) => (
          <Item key={part.row.key} testId="subscriptions.why.item">
            {t('subscriptions.why.item', { name: rowName(part.row), p: percent(part.free) })}
          </Item>
        ))}
      </ul>
      <p className="font-semibold tabular-nums [overflow-wrap:anywhere]" data-testid="subscriptions.why.sum">
        {t('subscriptions.why.sum', {
          terms: counted.map((part) => percent(part.free)).join(' + '),
          n: counted.length,
          p: percent(free),
        })}
      </p>
      {parts.some((part) => part.left !== null) && (
        <>
          <p>{t('subscriptions.why.left')}</p>
          <ul className="list-disc pl-5">
            {LEFT.flatMap((reason) =>
              left(reason).map((part) => (
                <Item key={part.row.key} testId="subscriptions.why.left">
                  {/* never "not readable" (2026-12-01): one without a measurement says what it needs */}
                  {t(`subscriptions.why.left.${reason}`, {
                    name: rowName(part.row),
                    status: t(`subscriptions.status.${part.row.status}`, { code: part.row.code ?? '' }),
                  })}
                </Item>
              )),
            )}
          </ul>
        </>
      )}
      <p data-testid="subscriptions.why.scope">
        {t(view ? 'subscriptions.why.scope.view' : 'subscriptions.why.scope.workspace')}
      </p>
    </Explain>
  );
}
