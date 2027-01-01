// The state of a hub read while its answer is not there, and a failed re-read beside the answer a page still shows
// (06-web.md section 9): "Loading", or the failure with its reason in words (`useReason`, never the raw code) and the
// error page's "Reload". Shared by the pages that read one answer at a time - the cost monitoring and its AI value
// overview (`screens/costs/parts.tsx`, `screens/costs/value/parts.tsx`), the open pull requests
// (`screens/open-pulls/OpenPullsScreen.tsx`), the monitoring page's device capacity and runner charts
// (`screens/monitoring/CapacityCharts.tsx`, `RunnerUsageScreen.tsx`, `RunnerHoursChart.tsx`) and the topics of work
// management (`screens/topics/`, WM-18); each names the sentence of its failure, its loading text and the prefix of the
// test IDs (`<prefix>.failed`, `<prefix>.reload`, `<prefix>.loading`).
// `ListFailed` is the same line for a list read page by page (`usePagedList`), with "Try again".
// When "Reload" read again and the failure goes while the focus is in it, the focus moves to the heading of the page
// that replaced it (`focusHeadingAfter`), never to the body.
import '../../core/i18n/lazy/calm';
import { useLayoutEffect, useRef } from 'react';
import type { Params } from '../../core/i18n';
import { focusHeadingAfter } from '../a11y/focusHeading';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';

/** What a page knows of its read. */
export interface HubReadView {
  /** The answer, null until it is read. */
  readonly answer: unknown;
  /** The code of the newest failed read, null while none failed. */
  readonly error: string | null;
  readonly reload: () => void;
}

export interface ReadStateProps {
  readonly read: HubReadView;
  /** The catalog key of the failure's sentence (with `{reason}`). */
  readonly failed: string;
  /** The catalog key of the loading text. */
  readonly loading: string;
  /** The values of the loading text, for a read that says how far it is. */
  readonly loadingParams?: Params;
  /** The prefix of the test IDs. */
  readonly testId: string;
}

/** While the answer is not there: a failed read with its reason and "Reload", else "Loading"; with an answer, a failed
 *  re-read the same way (above what the page still shows), else nothing. */
export function ReadState({ read, failed, loading, loadingParams = {}, testId }: ReadStateProps) {
  const { t } = useI18n();
  const reason = useReason();
  if (read.error !== null)
    return (
      <FailedLine
        reload={read.reload}
        code={read.error}
        text={t(failed, { reason: reason(read.error), code: read.error })}
        again="app.error.reload"
        testId={`${testId}.failed`}
        againId={`${testId}.reload`}
      />
    );
  if (read.answer === null)
    return (
      <p role="status" className="text-sm text-gray-600" data-testid={`${testId}.loading`}>
        {t(loading, loadingParams)}
      </p>
    );
  return null;
}

/** Why something is not there, in words, and the button that reads again (module comment: the focus when it goes). */
export function FailedLine({
  reload,
  code,
  text,
  again,
  testId,
  againId,
}: {
  readonly reload: () => void;
  readonly code: string;
  /** The sentence as the page shows it, with its reason. */
  readonly text: string;
  /** The catalog key of the button. */
  readonly again: string;
  readonly testId: string;
  readonly againId: string;
}) {
  const { t } = useI18n();
  const box = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    const node = box.current!;
    return () => {
      if (node.contains(document.activeElement)) focusHeadingAfter();
    };
  }, []);
  return (
    <p ref={box} role="alert" className="text-sm text-red-800" data-testid={testId} data-code={code}>
      {text}{' '}
      <button type="button" className="min-h-11 underline" onClick={reload} data-testid={againId}>
        {t(again)}
      </button>
    </p>
  );
}

/** A list, or a further page of it, that could not be read: why, and "Try again" (`<testId>.retry`), beside the rows
 *  read before and never as an empty list. Nothing while no read failed. */
export function ListFailed(props: {
  /** The code of the last failed read, null while none failed. */
  readonly code: string | null;
  readonly reload: () => void;
  readonly testId: string;
  /** The catalog key of a sentence of the list's own (with `{reason}` or `{code}`). */
  readonly failed?: string;
}) {
  const { code, reload, testId, failed = 'calm.list.failed' } = props;
  const { t } = useI18n();
  const reason = useReason();
  if (code === null) return null;
  return (
    <FailedLine
      reload={reload}
      code={code}
      text={t(failed, { reason: reason(code), code })}
      again="calm.list.retry"
      testId={testId}
      againId={`${testId}.retry`}
    />
  );
}

/** A failed read beside the answer a page still shows (an automatic re-read, or a further page): its reason and
 *  "Reload" above the kept rows, so they never look current. Nothing without an answer: the page's empty state says
 *  the read then (`ReadState`). */
export function StaleFailure(props: ReadStateProps) {
  if (props.read.answer === null || props.read.error === null) return null;
  return <ReadState {...props} />;
}
