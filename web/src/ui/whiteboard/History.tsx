// The history drawer of an entry (06-web.md section 6.1): the versions (`GET /v1/whiteboards/{entry}/history`, read by
// the event reader) newest first, each with what happened, the author and the time (`HH:MM:SS.mmm`); the line diff to
// the previous version is collapsed and built only when the reader expands it. A dialog (focus trapped, Escape closes)
// shown as a full-screen sheet on phones.
//
// The dialog reads and shows the ten newest versions; with more, "Show all" with the hub's number leads to the page of
// the history (`VersionsPage.tsx`), which reads every version while it is scrolled. A diff needs the version right
// before: where that one is not read yet, the row says so instead of comparing with an older one.
import { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { COUNTED_MAX } from '../../core/org/pages';
import type { Load } from '../../core/store/slices/whiteboards';
import { BOARD_FIRST, loadHistory } from '../../core/whiteboards/actions';
import { type BoardLocation, versionsPath } from '../../core/whiteboards/location';
import { type BoardEntry, ENTRY, type Version } from '../../core/whiteboards/project';
import { Overview, OverviewList } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Dialog } from '../screens/members/Dialog';
import { useAppEnv } from '../shell/context';
import { LineDiff } from './LineDiff';
import { Time } from './Time';

export const ACTION: Readonly<Record<string, string>> = {
  'whiteboard.entry': 'whiteboard.history.created',
  'whiteboard.edit': 'whiteboard.history.edited',
  'whiteboard.delete': 'whiteboard.history.deleted',
};

/** A version with the text before it (the previous version's, empty for the first); null while the version right before
 *  it is not read. */
export interface VersionItem {
  readonly version: Version;
  readonly before: string | null;
}

/** From which `scope_seq` on every version is read: 0 all of them, `Infinity` none for certain. */
export function readFrom(load: Load | null): number {
  if (load === null) return Infinity;
  return load.next ?? (load.status === 'ready' ? 0 : Infinity);
}

/** The versions newest first, each with the text of the version before it; `from` as `readFrom` names it. Once a page
 *  is read, an older version known from elsewhere waits for its own page. */
export function versionItems(versions: readonly Version[], from = 0): VersionItem[] {
  const shown = from === Infinity ? versions : versions.filter((version) => version.seq >= from);
  return shown
    .map((version, index): VersionItem => {
      const last = shown[index - 1];
      if (version.kind === ENTRY || (last === undefined && from === 0)) return { version, before: '' };
      const next = last !== undefined && (from !== Infinity || last.eventId === version.base);
      return { version, before: next ? (last.text ?? '') : null };
    })
    .reverse();
}

export const versionKey = (item: VersionItem): string => item.version.eventId;

/** Whether two builds of a version render the same row. */
export function sameVersion(a: VersionItem, b: VersionItem): boolean {
  const x = a.version;
  const y = b.version;
  return (
    a.before === b.before &&
    x.eventId === y.eventId &&
    x.kind === y.kind &&
    x.author === y.author &&
    x.at === y.at &&
    x.text === y.text
  );
}

export const versionAttributes = () => ({
  className: 'flex flex-col gap-1',
  'data-testid': 'whiteboard.history.version',
});

/** How the rows name an author (provided by the dialog and the page). */
export const NameContext = createContext<((principal: string) => string) | null>(null);

export function VersionRow({ item }: { readonly item: VersionItem }) {
  const { t } = useI18n();
  const name = useContext(NameContext)!;
  const [open, setOpen] = useState(false);
  const { version } = item;
  return (
    <>
      <div className="flex flex-wrap items-baseline gap-2 text-sm">
        <span className="font-medium" data-testid="whiteboard.history.action">
          {t(ACTION[version.kind]!)}
        </span>
        <span data-testid="whiteboard.history.author">{name(version.author)}</span>
        <Time at={version.at} testId="whiteboard.history.time" />
      </div>
      {item.before === null ? (
        <p className="text-sm text-gray-600" data-testid="whiteboard.history.diff.unread">
          {t('whiteboard.history.diff.unread')}
        </p>
      ) : (
        <button
          type="button"
          className="min-h-11 min-w-11 self-start text-sm text-blue-800 underline"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          data-testid="whiteboard.history.diff.toggle"
        >
          {t(open ? 'whiteboard.history.diff.hide' : 'whiteboard.history.diff.show')}
        </button>
      )}
      {open && item.before !== null && <LineDiff before={item.before} after={version.text ?? ''} />}
    </>
  );
}

export interface HistoryProps {
  readonly location: BoardLocation;
  readonly entry: BoardEntry;
  readonly name: (principal: string) => string;
  readonly onClose: () => void;
}

export function History({ location, entry, name, onClose }: HistoryProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const load = useStore((state) => state.whiteboards.histories[entry.id] ?? null, app.store);
  useEffect(() => {
    void loadHistory(app.tasks, location, entry.id, BOARD_FIRST);
  }, [app, location, entry.id]);
  const from = readFrom(load);
  const items = useMemo(() => versionItems(entry.versions, from), [entry.versions, from]);
  return (
    // a read-only dialog: the one dialog pattern with its single closing button
    <Dialog
      title={t('whiteboard.history.title')}
      testId="whiteboard.history"
      onClose={onClose}
      dismiss={t('whiteboard.history.close')}
      dismissTestId="whiteboard.history.close"
    >
      {load?.status === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="whiteboard.history.error">
          {error(load.code!).title}
        </p>
      )}
      <NameContext.Provider value={name}>
        <Overview
          total={load?.total ?? null}
          bound={COUNTED_MAX}
          more={items.length > BOARD_FIRST || (load !== null && load.next !== null)}
          allTo={versionsPath(location, entry.id)}
          testId="whiteboard.history.overview"
        >
          <OverviewList
            items={items}
            getKey={versionKey}
            Row={VersionRow}
            rowAttributes={versionAttributes}
            label={t('whiteboard.history.title')}
            framed={false}
            testId="whiteboard.history.list"
          />
        </Overview>
      </NameContext.Provider>
    </Dialog>
  );
}
