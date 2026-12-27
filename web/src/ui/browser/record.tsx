// The action record of a session's platform browser as its two places show it: the tab "Browser" of the session with
// the newest entries (`BrowserTab.tsx`) and the list page of the whole record (`screens/task/BrowserRecordScreen.tsx`).
// One row says time, tool and action, target, typed text, page, title, result or error and notice, or that the entry
// could not be read. `useWatch` watches the session's browser while the place is shown (`core/browser/watch.ts`), so a
// new action appears in both by itself.
import { useEffect, useState, useSyncExternalStore } from 'react';
import { bandwidthOf, kbpsOf } from '../../core/browser/bandwidth';
import type { RecordEntry } from '../../core/browser/record';
import { BrowserWatch } from '../../core/browser/watch';
import { logTime } from '../../core/calm/time';
import { localTimeZone } from '../../core/i18n';
import { useSeconds } from '../countdown/parts';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import type { RowAttributes, RowProps } from '../lists/WindowedList';
import { useAppEnv } from '../shell/context';
import './texts';

/** The entries of one page of the tab, and of one page of the list page. */
export const RECORD_FIRST = 10;
export const RECORD_READ = 100;

export interface BrowserTabProps {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly session: string;
}

/** The address of the list page of a session's record. */
export const recordPath = (org: string, task: string, session: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/sessions/${encodeURIComponent(session)}/record`;

/** The entries of the record (ascending) with the newest one first. */
export const newestFirst = (entries: readonly RecordEntry[]): readonly RecordEntry[] => [...entries].reverse();

export const recordKey = (entry: RecordEntry): string => String(entry.scopeSeq);

export const recordAttributes = (entry: RecordEntry): RowAttributes => ({
  'data-testid': 'browser.record.row',
  'data-seq': entry.action?.seq ?? entry.scopeSeq,
  ...(entry.action !== null && { 'data-tool': entry.action.tool, 'data-ok': entry.action.ok }),
});

function useTime(): (at: number) => string {
  const { locale } = useI18n();
  const now = useNow(false);
  return (at) => logTime(at, { locale, timeZone: localTimeZone(), now });
}

function Field({ label, value, testId }: { readonly label: string; readonly value: string; readonly testId: string }) {
  return (
    <div className="flex min-w-0 gap-1">
      <dt className="shrink-0 text-gray-600">{label}:</dt>
      <dd className="min-w-0 break-all" data-testid={testId}>
        {value}
      </dd>
    </div>
  );
}

export function RecordRow({ item: entry }: RowProps<RecordEntry>) {
  const { t } = useI18n();
  const time = useTime();
  const seconds = useSeconds();
  const action = entry.action;
  if (action === null) {
    return (
      <p className="text-sm text-gray-500">{t('browser.record.unreadable', { code: entry.code! })}</p>
    );
  }
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm">
      <p className="flex flex-wrap items-baseline gap-x-2">
        <time className="text-xs tabular-nums text-gray-600" dateTime={action.at}>
          {time(entry.at)}
        </time>
        <span className="font-mono font-medium" data-testid="browser.record.action">
          {action.tool} · {action.action}
        </span>
        <span className={action.ok ? 'text-green-800' : 'text-red-800'} data-testid="browser.record.result">
          {action.ok
            ? t('browser.record.ok')
            : action.error === null
              ? t('browser.record.error.plain')
              : t('browser.record.error', { error: action.error })}
        </span>
        <span className="text-xs text-gray-600">
          {t('browser.record.duration', { seconds: seconds(action.duration_ms) })}
        </span>
      </p>
      <dl className="flex flex-col gap-0.5">
        {action.target !== null && (
          <Field label={t('browser.record.target')} value={action.target} testId="browser.record.target" />
        )}
        {action.text !== null && (
          <Field label={t('browser.record.text')} value={action.text} testId="browser.record.text" />
        )}
        <Field label={t('browser.record.url')} value={action.url} testId="browser.record.url" />
        {action.title !== '' && (
          <Field label={t('browser.record.title')} value={action.title} testId="browser.record.title" />
        )}
        {action.notice !== null && (
          <Field label={t('browser.record.notice')} value={action.notice} testId="browser.record.notice" />
        )}
      </dl>
    </div>
  );
}

/** The watch the effect started (an external store, so the effect does not set React state). */
class Running {
  #watch: BrowserWatch | null = null;
  readonly #listeners = new Set<() => void>();

  get = (): BrowserWatch | null => this.#watch;

  set(watch: BrowserWatch | null): void {
    this.#watch = watch;
    for (const listener of [...this.#listeners]) listener();
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };
}

/** The watch of the session's browser while the caller is shown, null before it started; one read of its record brings
 *  `page` entries. */
export function useWatch({ org, wg, task, session }: BrowserTabProps, page: number): BrowserWatch | null {
  const { app } = useAppEnv();
  const [running] = useState(() => new Running());
  const watch = useSyncExternalStore(running.subscribe, running.get);
  useEffect(() => {
    // the stored choice of the bandwidth is the current one: a later choice changes the running watch
    const kbps = kbpsOf(bandwidthOf(app.prefs.browserBandwidth()));
    const started = new BrowserWatch(app.browser, { org, wg, task, session }, kbps, page);
    started.start();
    running.set(started);
    return () => {
      running.set(null);
      started.stop();
    };
  }, [app, running, org, wg, task, session, page]);
  return watch;
}
