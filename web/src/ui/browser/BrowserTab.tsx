// The Browser tab of the session detail (06-web.md section 5.4b, ADR-085 sections 6 and 7). While it is open the
// session's platform browser is watched (`core/browser/watch.ts`):
//
// - the **live picture**: the live frame of the session's newest open browser session, labelled "Live" (with its age
//   once it is older than 30 s), scaled to the width (phones included); without a live frame a short note. Watch only:
//   the picture has no input handler, nothing reaches the page;
// - the button **"Take over the screen"** for the task's owner while the browser is open (`TakeOver.tsx`): it opens the
//   screen in the VNC viewer of the person's own computer;
// - the **bandwidth choice** (Economical, Standard, Sharp), kept in this browser and sent as `browser_kbps`;
// - the **action record** (`record.tsx`): its newest `RECORD_FIRST` entries - time, tool and action, target, typed text
//   (as stored: passwords are masked by the runner), page, title, result or error and notice, without a picture, since
//   the hub stores no images - with "Show all" to its list page (`screens/task/BrowserRecordScreen.tsx`);
// - the note that the work VM's own browser is neither recorded nor live (E-09).
//
// The live picture is shown as a `data:` URL of the decrypted JPEG bytes (the hub's CSP allows `img-src 'self' data:`,
// not `blob:`).
import './texts';
import { type ChangeEvent, useMemo, useState, useSyncExternalStore } from 'react';
import { type Bandwidth, BANDWIDTH_IDS, bandwidthOf, kbpsOf } from '../../core/browser/bandwidth';
import { frameAge, showsAge } from '../../core/browser/live';
import type { RecordEntry } from '../../core/browser/record';
import { currentStates, newestOpen, selectBrowserStates } from '../../core/browser/sessions';
import type { BrowserWatch } from '../../core/browser/watch';
import { formatRuntime } from '../../core/chat/workvm';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { useNow } from '../countdown/useNow';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import {
  type BrowserTabProps,
  newestFirst,
  RECORD_FIRST,
  recordAttributes,
  recordKey,
  recordPath,
  RecordRow,
  useWatch,
} from './record';
import { TakeOver } from './TakeOver';

/** The `data:` URL of JPEG bytes (base64 in pieces: a picture is up to 512 KiB). */
export function jpegUrl(bytes: Uint8Array): string {
  let binary = '';
  for (let at = 0; at < bytes.length; at += 0x8000) binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return `data:image/jpeg;base64,${btoa(binary)}`;
}

/** The `data:` URL of JPEG bytes while they are shown. */
export function useJpegUrl(bytes: Uint8Array | null): string | null {
  return useMemo(() => (bytes === null ? null : jpegUrl(bytes)), [bytes]);
}

/** The live picture of the newest open browser session. */
function Picture({ watch, current }: { readonly watch: BrowserWatch; readonly current: string | null }) {
  const { t, error } = useI18n();
  const view = useSyncExternalStore(watch.subscribe, () => watch.view);
  const frame = view.live.frame !== null && view.live.frame.browser === current ? view.live.frame : null;
  const now = useNow(frame !== null, 1000);
  const url = useJpegUrl(frame?.jpeg ?? null);
  const age = frame === null ? 0 : frameAge(frame.ts, now);
  return (
    <figure className="flex flex-col gap-1" data-testid="browser.picture">
      {frame !== null ? (
        <>
          <figcaption className="flex flex-wrap items-center gap-2 text-sm">
            <span className="rounded bg-red-700 px-2 py-0.5 font-semibold text-white" data-testid="browser.live.badge">
              {t('browser.live.badge')}
            </span>
            {/* always rendered, hidden while the frame is fresh */}
            <span className="text-amber-800" data-testid="browser.live.age" hidden={!showsAge(age)}>
              {t('browser.live.age', { age: formatRuntime(age) })}
            </span>
          </figcaption>
          <img
            className="h-auto w-full max-w-full rounded border border-gray-300"
            src={url!}
            alt={t('browser.live.alt')}
            draggable={false}
            data-testid="browser.live"
            data-seq={frame.seq}
            data-browser={frame.browser}
          />
        </>
      ) : (
        <p className="text-sm text-gray-600" data-testid="browser.picture.none">
          {t('browser.picture.none')}
        </p>
      )}
      {view.live.error !== null && (
        <p className="text-xs text-gray-600" data-testid="browser.live.failed">
          {t('browser.live.failed', { reason: error(view.live.error).title })}
        </p>
      )}
    </figure>
  );
}

/** The newest entries of the record beside the live picture, with the link to its list page. The hub names no number of
 *  the entries of one session, so the link names none. */
function Record({ watch, to }: { readonly watch: BrowserWatch; readonly to: string }) {
  const { t, error } = useI18n();
  const view = useSyncExternalStore(watch.subscribe, () => watch.view);
  const { entries, loading, more, error: failed } = view.record;
  const newest = useMemo(() => newestFirst(entries).slice(0, OVERVIEW_LIMIT), [entries]);
  return (
    <section
      className="flex flex-col gap-2"
      aria-labelledby="browser-record-title"
      data-testid="browser.record.section"
    >
      <h2 id="browser-record-title" className="text-base font-semibold">
        {t('browser.record.heading')}
      </h2>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="browser.record.failed">
          {t('browser.record.failed', { reason: error(failed).title })}
        </p>
      )}
      {loading && (
        <p className="text-sm text-gray-600" data-testid="browser.record.loading">
          {t('browser.record.loading')}
        </p>
      )}
      {newest.length === 0 && !loading && (
        <p className="text-sm text-gray-600" data-testid="browser.record.empty">
          {t('browser.record.empty')}
        </p>
      )}
      {newest.length > 0 && (
        <Overview
          total={null}
          more={more || entries.length > OVERVIEW_LIMIT}
          limit={OVERVIEW_LIMIT}
          allTo={to}
          testId="browser.record"
        >
          <OverviewList<RecordEntry>
            items={newest}
            getKey={recordKey}
            Row={RecordRow}
            label={t('browser.record.heading')}
            rowAttributes={recordAttributes}
            testId="browser.record"
          />
        </Overview>
      )}
    </section>
  );
}

export default function BrowserTab({ org, wg, task, session }: BrowserTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [bandwidth, setBandwidth] = useState<Bandwidth>(() => bandwidthOf(app.prefs.browserBandwidth()));
  const states = useStore(
    useMemo(() => selectBrowserStates(wg, task, session), [wg, task, session]),
    app.store,
  );
  const current = newestOpen(states);
  const watch = useWatch({ org, wg, task, session }, RECORD_FIRST);
  const refused = useSyncExternalStore(
    (listener) => watch?.subscribe(listener) ?? (() => undefined),
    () => watch?.view.refused ?? false,
  );
  const choose = (event: ChangeEvent<HTMLSelectElement>) => {
    const next = bandwidthOf(event.target.value);
    setBandwidth(next);
    app.prefs.setBrowserBandwidth(next);
    watch?.setKbps(kbpsOf(next));
  };
  return (
    <section className="flex flex-col gap-4" aria-labelledby="browser-tab-title" data-testid="browser.tab">
      <h2 id="browser-tab-title" className="sr-only">
        {t('browser.tab.title')}
      </h2>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-gray-700" data-testid="browser.watch-only">
          {t('browser.tab.watch-only')}
        </p>
        <label className="flex items-center gap-2 text-sm">
          {t('browser.kbps.label')}
          <select
            className="min-h-11 rounded border border-gray-300 px-2"
            value={bandwidth}
            onChange={choose}
            data-testid="browser.kbps"
          >
            {BANDWIDTH_IDS.map((id) => (
              <option key={id} value={id}>
                {t(`browser.kbps.${id}`)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <TakeOver
        session={session}
        browser={current}
        open={current !== null && currentStates(states).get(current)!.state !== 'starting'}
      />
      {refused && (
        <p role="alert" className="text-sm text-red-800" data-testid="browser.refused">
          {t('browser.tab.refused')}
        </p>
      )}
      {states.length === 0 && (
        <p className="text-sm text-gray-600" data-testid="browser.none">
          {t('browser.tab.none')}
        </p>
      )}
      {watch !== null && <Picture watch={watch} current={current} />}
      {watch !== null && <Record watch={watch} to={recordPath(org, task, session)} />}
      <p className="text-xs text-gray-600" data-testid="browser.note.workvm">
        {t('browser.note.workvm')}
      </p>
    </section>
  );
}
