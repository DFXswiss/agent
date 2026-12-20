// A failed read of the topics at a visit (WM-18; as the full list of a task's children says a failed page,
// `ChildrenScreen.tsx`): the reason in words with "Try again". With `kept` the page still shows the topics read before -
// they stay, and the words say that they are those of an earlier read, never the current state; without it the page has
// nothing to show. "Try again" stays in place while the topics are read again (focusable, ignoring activation), so its
// focus never falls to the page's body; once a read is back the words go, and a focus inside them moves to the page's
// heading. The page's mark `data-read` stays false until a read is back.
import { useLayoutEffect, useRef } from 'react';
import { useI18n } from '../../i18n';
import type { TopicList } from './hooks';
import '../../../core/i18n/lazy/worknav';

/** The failure a page shows: the code of the read that failed (also while "Try again" reads anew), null for none. */
export interface Failure {
  readonly failed: string | null;
  readonly busy: boolean;
  readonly retry: () => void;
}

const noRetry = (): void => undefined;

/** The failure of `list` (module comment). */
export function useFailure(list: TopicList & { readonly retry: () => void }): Failure {
  return list.status === 'error'
    ? // a press while the read runs starts no second one
      { failed: list.code, busy: list.busy, retry: list.busy ? noRetry : list.retry }
    : { failed: null, busy: false, retry: noRetry };
}

export function ReadFailed({
  failure,
  kept,
  testId,
}: {
  readonly failure: Failure;
  /** The page shows the topics of an earlier read. */
  readonly kept: boolean;
  readonly testId: string;
}) {
  if (failure.failed === null) return null;
  return <Said failure={failure} code={failure.failed} kept={kept} testId={testId} />;
}

/** The heading of the page around `node`, made focusable: where the focus goes when the failure it held is answered. */
function headingOf(node: HTMLElement): HTMLElement | null {
  const heading = node.closest('main, [data-testid="topic.shell"]')!.querySelector<HTMLElement>('h1');
  heading?.setAttribute('tabindex', '-1');
  return heading;
}

function Said({
  failure,
  code,
  kept,
  testId,
}: {
  readonly failure: Failure;
  /** The code of the read that failed. */
  readonly code: string;
  readonly kept: boolean;
  readonly testId: string;
}) {
  const { t, error } = useI18n();
  const box = useRef<HTMLParagraphElement>(null);
  // the read is back and the failure goes: a focus inside it moves to the page's heading, never to the body
  useLayoutEffect(() => {
    const node = box.current!;
    return () => {
      if (!node.contains(document.activeElement)) return;
      headingOf(node)?.focus({ preventScroll: true });
    };
  }, []);
  return (
    <p
      ref={box}
      className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
      role="alert"
      data-code={code}
      data-kept={kept}
      data-testid={testId}
    >
      <span data-testid={`${testId}.text`}>
        {t(kept ? 'worknav.topics.stale' : 'worknav.topics.failed', { reason: error(code).title })}
      </span>
      <button
        type="button"
        className="min-h-11 rounded border border-theme-border px-4 text-theme-text aria-disabled:cursor-progress"
        aria-disabled={failure.busy || undefined}
        onClick={failure.retry}
        data-testid={`${testId}.retry`}
      >
        {t('worknav.retry')}
      </button>
    </p>
  );
}
