// The (i) of every figure of "My subscriptions" (2026-12-02): a button next to "net x% free" of a total (a category or
// a provider), of a subscription and next to "x% free" of each of its windows; a click or a tap opens the responsive
// sheet (`responsive/Explain.tsx`) with how exactly that figure is computed from the measurements, with the numbers of
// that line. The numbers are the hub's (`core/subscriptions/summary.ts`, ADR-091 sections 3b-3d as of 2026-12-04): the
// factors of a subscription (`factors`; the windows that are no factor, `uncounted`) and its figure, the part of every
// subscription in the mean of a total (`parts`: its figure, or why it is left out) – so the sheet shows the same
// numbers the line shows.
import type { ReactNode } from 'react';
import { isFable, type SubscriptionRow, unverifiable } from '../../core/subscriptions/subscriptions';
import {
  type Account,
  type Entry,
  type Factor,
  type Figure,
  LEFT_OUT,
  type LeftOut,
  type Totals,
} from '../../core/subscriptions/summary';
import { NameWithId } from '../calm/NameWithId';
import { Explain as ExplainSheet } from '../responsive/Explain';
import { useTexts } from './texts';

/** A subscription a total counts: the hub's figures and, on the list, the row that names it (`Entry`); on the overview,
 *  which reads no list, null. */
export interface Listed {
  readonly account: Account;
  readonly row: SubscriptionRow | null;
}

/** The (i) of a figure of this page: the shared (i) (`responsive/Explain.tsx`) with the texts of this page. */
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
  return (
    <ExplainSheet
      label={t('subscriptions.why.open', { figure })}
      closeLabel={t('subscriptions.why.close')}
      title={title}
      testId={testId}
    >
      {children}
    </ExplainSheet>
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

/** A line of the sheet that names a subscription (`title`): of another owner's one the ID is handed out by the copy
 *  control beside the line, never shown (ADR-796, C9). */
function Named({ row, children }: { readonly row: SubscriptionRow; readonly children: string }) {
  const { title } = useTexts();
  if (row.source !== 'shared' || unverifiable(row)) return children;
  return (
    <NameWithId name={title(row)} id={row.key} testId="subscriptions.why.shared">
      {children}
    </NameWithId>
  );
}

/** The measurement behind a figure: its age and where it comes from. */
function Measured({
  row,
  account,
  now,
}: {
  readonly row: SubscriptionRow;
  readonly account: Account;
  readonly now: number;
}) {
  const { t, age } = useTexts();
  if (account.measuredAt === null) return null;
  return (
    <p className="text-gray-700" data-testid="subscriptions.why.measured">
      {t('subscriptions.why.measured', {
        age: age(account.measuredAt, now),
        source: t(row.source === 'operator' ? 'subscriptions.by.file' : 'subscriptions.by.device'),
      })}
    </p>
  );
}

/** A counted window as a factor: what was used and what is left (free again once its reset passed). */
function useFactorText() {
  const { t, windowName, clock, percent } = useTexts();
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
 * The (i) of "net x% free" of a subscription (the hub's figure): usable, the product of what is left of its counted
 * windows (`factors`) with the windows that are no factor (`uncounted`); used up by the hub's state, 0 % until its
 * release; a token file the hub counts as neither, 0 %.
 */
export function WhyAccount({
  entry,
  figure,
  fable,
  now,
}: {
  readonly entry: Entry;
  readonly figure: Figure;
  /** The switch "Fable": which windows the figure combines. */
  readonly fable: boolean;
  readonly now: number;
}) {
  const { t, title, netText, windowName, release, percent } = useTexts();
  const factorText = useFactorText();
  const { row, account } = entry;
  const counted = account.factors;
  const uncounted = account.uncounted;
  const state = account.state;
  const shown = netText(figure.freePercent);
  return (
    <Explain
      figure={shown}
      // of another owner's subscription the sentence alone: its ID is copied in its row menu (ADR-796, C9)
      title={t('subscriptions.why.title', { figure: shown, name: title(row) })}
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
        <ul className="list-disc pl-6">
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
      {/* which windows this view combines (the switch "Fable", ADR-091 section 3a): measured by a token file (the hub's
          `by_file`: the file itself or a record of its name, also when the file names no window) – its one fullest
          window; else a reading's windows */}
      {account.byFile ? (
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
      {account.category === 'view' && <p data-testid="subscriptions.why.view">{t('subscriptions.why.view')}</p>}
      <Measured row={row} account={account} now={now} />
    </Explain>
  );
}

/** The (i) of "x% free" of one counted window of a subscription: 100 % less the used share, at least 0 %, free again
 *  once its reset passed (the hub's `free` of the factor); a factor of the subscription's figure. */
export function WhyWindow({
  entry,
  factor,
  now,
}: {
  readonly entry: Entry;
  readonly factor: Factor;
  readonly now: number;
}) {
  const { t, title, freeText, windowName, clock, percent } = useTexts();
  const { row, account } = entry;
  const shown = freeText(factor.free);
  return (
    <Explain
      figure={shown}
      title={t('subscriptions.why.window.title', {
        figure: shown,
        window: windowName(factor.window),
        name: title(row),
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
      <Measured row={row} account={account} now={now} />
    </Explain>
  );
}

/**
 * The (i) of "net x% free" of a total – a category of the page or a provider: the mean of the figures of the
 * subscriptions it counts, each weighted equally, with every figure, the sum and the count, and the subscriptions left
 * out and why (`parts` of the hub's totals). `view`: the total of the subscriptions only to look at. On the overview,
 * which has no rows (`Listed.row` null), without a line per subscription: nothing there names one.
 */
export function WhyTotal({
  name,
  totals,
  entries,
  free,
  view,
  fable,
  testId,
}: {
  readonly name: string;
  readonly totals: Totals;
  /** The subscriptions of the page by key. */
  readonly entries: ReadonlyMap<string, Listed>;
  /** The total as the line shows it. */
  readonly free: number;
  readonly view: boolean;
  /** The switch "Fable": which windows every figure combines. */
  readonly fable: boolean;
  readonly testId: string;
}) {
  const { t, title, netText, percent, statusText } = useTexts();
  // every part of a subscription the page lists (a key the browser has not listed yet has nothing to name it by)
  const parts = totals.parts.flatMap((part) => {
    const entry = entries.get(part.key);
    return entry === undefined ? [] : [{ ...part, entry }];
  });
  const counted = parts.flatMap((part) => (part.left === null ? [{ ...part, free: part.freePercent! }] : []));
  // the subscriptions the page can name, for the two lists
  const named = parts.flatMap((part) => (part.entry.row === null ? [] : [{ ...part, row: part.entry.row }]));
  const left = (reason: LeftOut) => named.filter((part) => part.left === reason);
  const shown = netText(free);
  // which windows the figures combine: a reading's figure is a product, a token file's its one fullest window – each
  // rule named only for the figures it made (a total stands only when it counts a figure)
  const files = counted.some((part) => part.entry.account.byFile);
  const readings = counted.some((part) => !part.entry.account.byFile);
  return (
    <Explain figure={shown} title={t('subscriptions.why.title', { figure: shown, name })} testId={testId}>
      {readings && (
        <p data-testid="subscriptions.why.mode">
          {t(fable ? 'subscriptions.why.mode.fable' : 'subscriptions.why.mode.general')}
        </p>
      )}
      {files && (
        <p data-testid="subscriptions.why.mode.file">
          {t(fable ? 'subscriptions.why.mode.file.fable' : 'subscriptions.why.mode.file')}
        </p>
      )}
      <p>{t('subscriptions.why.mean')}</p>
      {named.length > 0 && (
        <ul className="list-disc pl-6">
          {named
            .filter((part) => part.left === null)
            .map((part) => (
              <Item key={part.key} testId="subscriptions.why.item">
                <Named row={part.row}>
                  {t('subscriptions.why.item', { name: title(part.row), p: percent(part.freePercent!) })}
                </Named>
              </Item>
            ))}
        </ul>
      )}
      <p className="font-semibold tabular-nums [overflow-wrap:anywhere]" data-testid="subscriptions.why.sum">
        {t('subscriptions.why.sum', {
          terms: counted.map((part) => percent(part.free)).join(' + '),
          n: counted.length,
          p: percent(free),
        })}
      </p>
      {named.some((part) => part.left !== null) && (
        <>
          <p>{t('subscriptions.why.left')}</p>
          <ul className="list-disc pl-6">
            {LEFT_OUT.flatMap((reason) =>
              left(reason).map((part) => (
                <Item key={part.key} testId="subscriptions.why.left">
                  {/* never "not readable" (2026-12-01): one without a measurement says what it needs */}
                  <Named row={part.row}>
                    {t(`subscriptions.why.left.${reason}`, { name: title(part.row), status: statusText(part.row) })}
                  </Named>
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
