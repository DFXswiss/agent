// The explanation of a heading, field or control on demand (ADR-796 C6, REVIEW.md "Calm pages"): a calm page shows no
// sentence under a heading, and what such a sentence said - a rule, a consequence - stays reachable behind the (i)
// beside the heading, field or control it explains. `Info` is that (i): the shared `Explain` button and sheet, named
// "About “<topic>”", the sheet titled by the topic, one paragraph per text. `InfoRow` sets a heading, legend or label
// and its (i) on one line, so neither the heading's nor the label's name takes in the button's; `InfoField` sets the
// (i) beside a field's control. `PageHead` and `Card` take the (i) of their heading as `info`.
import '../../core/i18n/lazy/calm';
import { Children, type ReactNode } from 'react';
import { Explain } from '../responsive/Explain';
import { useI18n } from '../i18n';

export interface InfoProps {
  /** What the (i) explains, as the heading, field or control names it: the button's name and the sheet's title. */
  readonly topic: string;
  /** The test id of the button; its sheet is `<testId>.sheet`, its text `<testId>.text`. */
  readonly testId: string;
  /** The texts of the explanation: each string a paragraph of its own. */
  readonly children: ReactNode;
}

export function Info({ topic, testId, children }: InfoProps) {
  const { t } = useI18n();
  return (
    <Explain label={t('calm.info.label', { topic })} closeLabel={t('calm.info.close')} title={topic} testId={testId}>
      {Children.map(children, (child) => (typeof child === 'string' ? <p>{child}</p> : child))}
    </Explain>
  );
}

/** A field (its label above its control) with its (i) beside the control, at the height of a 44 px control. */
export function InfoField({ children, info }: { readonly children: ReactNode; readonly info: ReactNode }) {
  return (
    <div className="flex min-w-0 items-end gap-x-1">
      <div className="min-w-0 flex-1">{children}</div>
      <span className="flex h-11 shrink-0 items-center">{info}</span>
    </div>
  );
}

/** A heading, legend or label with its (i) beside it, on one line that wraps where it is too narrow. */
export function InfoRow({ children, info }: { readonly children: ReactNode; readonly info: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-1">
      {children}
      {info}
    </div>
  );
}
