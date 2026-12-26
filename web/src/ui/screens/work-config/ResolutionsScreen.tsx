// The resolutions of an organization (ADR-906 sections 1 and 10; work package WM-19a): the page
// `/o/:org/settings/resolutions` of the category "Organization" with the built-in resolution and the first ten live
// resolutions in the hub's order, and its full list `/o/:org/settings/resolutions/all` with every resolution, the
// archived ones too, in the shared sub-page shell with a search (calm pages C3 and C4, ADR-796). Every workflow offers
// the live ones in this order (the status button of WM-08). An admin of the organization adds one ("New resolution"),
// renames it, moves it up or down and archives or restores it; a member reads. An archived resolution stays on the
// tasks that hold it; nothing is deleted.
//
// The hub holds the position (`GET /v1/orgs/{org}/resolutions`, ordered by position, then ID); the name is the sealed
// `resolution.profile` (`core/work/config.ts`). Both are read again at every visit and after every write. A move writes
// the positions of the new order (`moveWrites`), one request per resolution whose position changes; one that fails
// leaves the order the hub then holds, which the page reads and shows, and says so.
import { useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { uuid7 } from '../../../core/encoding/ids';
import { formatNumber } from '../../../core/i18n';
import { requestErrorCode } from '../../../core/requests/client';
import {
  archiveConfig,
  checkedName,
  type ConfigName,
  moveWrites,
  nextPosition,
  putResolution,
  readResolutions,
  type ResolutionRow,
  RESOLUTIONS_LIVE_MAX,
  writeConfigName,
} from '../../../core/work/config';
import { RESOLUTION_KIND } from '../../../core/work/names';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info, InfoRow } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { PRIMARY } from '../task/look';
import { type ConfigPage, readView, useConfigNames, useConfigPage } from './hooks';
import {
  INPUT,
  NAME_LOCKED,
  nameText,
  type Notice,
  NoticeLine,
  NotOpen,
  SECTION,
  SECTION_TITLE,
  writeCode,
} from './parts';
import '../../../core/i18n/lazy/workconfig';

/** The landing page and its full list. */
const resolutionsPath = (org: string) => `/o/${encodeURIComponent(org)}/settings/resolutions`;
const allPath = (org: string) => `${resolutionsPath(org)}/all`;

/** A resolution as a row shows it, with its place among the live ones and what its menu does. */
interface ResolutionItem {
  readonly row: ResolutionRow;
  readonly name: ConfigName | undefined;
  readonly label: string;
  /** The place among the live ones, counted from 1; null for an archived one. */
  readonly place: number | null;
  /** The row's menu (an admin's), else null. */
  readonly actions: readonly RowMenuItem[] | null;
}

/** One resolution: its place, its name, "Archived", and an admin's menu. */
function ResolutionRowView({ item }: RowProps<ResolutionItem>) {
  const { t, locale } = useI18n();
  return (
    <div className="flex min-w-0 items-center gap-3" data-testid="workconfig.resolution" data-resolution={item.row.id}>
      <span className="w-6 shrink-0 text-right font-mono text-xs text-theme-text-muted" aria-hidden="true">
        {item.place === null ? '' : formatNumber(item.place, locale)}
      </span>
      <span
        className={`min-w-0 flex-1 [overflow-wrap:anywhere] ${item.name?.kind === 'named' ? 'text-theme-text' : 'italic text-theme-text-muted'}`}
        data-testid="workconfig.resolution.name"
      >
        {item.label}
      </span>
      {item.row.archived && (
        <span className="shrink-0 text-xs text-theme-text-muted" data-testid="workconfig.resolution.archived">
          {t('workconfig.resolutions.archived')}
        </span>
      )}
      {item.actions !== null && (
        <RowMenu name={item.label} items={item.actions} testId="workconfig.resolution.menu" flipUp />
      )}
    </div>
  );
}

const keyOf = (item: ResolutionItem): string => item.row.id;

/** The dialog of a new resolution or of a rename (module comment). */
function ResolutionDialog({
  org,
  row,
  name,
  position,
  onClose,
  onSaved,
}: {
  readonly org: string;
  /** The stored resolution; absent: a new one. */
  readonly row?: ResolutionRow;
  readonly name: ConfigName | undefined;
  /** The position of a new resolution (`nextPosition`). */
  readonly position: number;
  /** Closed without a finished save; `wrote`: the dialog stored a row whose name then failed, so the page reads
   *  again. */
  readonly onClose: (wrote: boolean) => void;
  readonly onSaved: (label: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [wrote, setWrote] = useState(false);
  // the ID of a new resolution, chosen once: a save repeated after a lost answer is the same resolution
  const [id] = useState(() => row?.id ?? uuid7(app.tasks.now()));
  const [text, setText] = useState(name?.kind === 'named' ? name.name : '');
  const [rowStored, setRowStored] = useState(row !== undefined);
  const [busy, setBusy] = useState(false);
  const [invalid, setInvalid] = useState(false);
  const [failure, setFailure] = useState<{ readonly code: string; readonly rowStored: boolean } | null>(null);
  const save = async () => {
    const checked = checkedName(text);
    if (checked === null) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setBusy(true);
    setFailure(null);
    let stored = rowStored;
    try {
      if (!stored) {
        await putResolution(app.tasks, org, id, position);
        setRowStored(true);
        setWrote(true);
        stored = true;
      }
      await writeConfigName(app.tasks, org, RESOLUTION_KIND, id, checked);
      onSaved(checked);
    } catch (error) {
      // a rename of a stored resolution only writes the name: its failure is the plain one
      setFailure({ code: writeCode(error), rowStored: stored && row === undefined });
      setBusy(false);
    }
  };
  const title =
    row === undefined
      ? t('workconfig.resolution.dialog.new')
      : t('workconfig.resolution.dialog.edit', { name: nameText(name, t, 'resolutions') });
  return (
    <Sheet title={title} testId="workconfig.resolution.dialog" busy={busy} onClose={() => onClose(wrote)}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="workconfig.resolution.form"
      >
        <div className="flex min-w-0 flex-col gap-1">
          <label htmlFor={`${id}-name`} className="text-sm font-medium text-theme-text">
            {t('workconfig.resolution.name')}
          </label>
          <input
            id={`${id}-name`}
            className={INPUT}
            value={text}
            maxLength={200}
            disabled={busy}
            aria-invalid={invalid ? true : undefined}
            aria-describedby={invalid ? `${id}-name-invalid` : undefined}
            onChange={(event) => setText(event.target.value)}
            data-testid="workconfig.resolution.name-field"
          />
          {invalid && (
            <p
              id={`${id}-name-invalid`}
              className="text-xs text-theme-danger-text"
              data-testid="workconfig.resolution.invalid"
            >
              {t('workconfig.resolution.name.invalid')}
            </p>
          )}
        </div>
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="workconfig.resolution.saving">
            {t('workconfig.resolution.saving')}
          </p>
        )}
        {failure !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="workconfig.resolution.failed"
            data-code={failure.code}
          >
            {failure.code === NAME_LOCKED
              ? t('workconfig.resolution.name-locked')
              : t(failure.rowStored ? 'workconfig.resolution.name-failed' : 'workconfig.resolution.failed', {
                  reason: reason(failure.code),
                })}
          </p>
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={() => onClose(wrote)}
            data-testid="workconfig.resolution.cancel"
          >
            {t('workconfig.resolution.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="workconfig.resolution.save">
            {t('workconfig.resolution.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** What both pages share: the read, the items, the notice and the dialog (module comment). */
function useResolutions(org: string) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const page: ConfigPage<ResolutionRow[]> = useConfigPage(org, RESOLUTION_KIND, (session) =>
    readResolutions(session.tasks, org),
  );
  const rows = useMemo(() => page.read.value ?? [], [page.read.value]);
  const names = useConfigNames(
    org,
    RESOLUTION_KIND,
    rows.map((row) => row.id),
  );
  const [notice, setNotice] = useState<Notice | null>(null);
  const [dialog, setDialog] = useState<{ readonly row?: ResolutionRow } | null>(null);
  const [acting, setActing] = useState(false);
  // a move or an archive is on its way, or its re-read has not answered: the rows are the old read, so nothing that is
  // computed from them (a move's writes, a row's place) is offered until the hub's order is read again
  const held = acting || page.read.status === 'loading';
  const say = (tone: Notice['tone'], text: string, focus = false) =>
    setNotice((before) => ({ tone, text, focus, seq: (before?.seq ?? 0) + 1 }));
  const archive = async (row: ResolutionRow, label: string, archived: boolean, leaves: boolean) => {
    setActing(true);
    try {
      await archiveConfig(app.tasks, org, 'resolutions', row.id, archived);
      say(
        'done',
        t(archived ? 'workconfig.resolutions.archived-done' : 'workconfig.resolutions.restored-done', { name: label }),
        leaves,
      );
    } catch (error) {
      say(
        'failed',
        t('workconfig.resolutions.action-failed', { name: label, reason: reason(requestErrorCode(error)) }),
      );
    }
    setActing(false);
    page.reload();
  };
  const move = async (row: ResolutionRow, label: string, by: -1 | 1) => {
    const writes = moveWrites(rows, row.id, by);
    setActing(true);
    try {
      // one at a time, in the order of the new list: a failure leaves the order the hub then holds
      for (const write of writes) await putResolution(app.tasks, org, write.id, write.position);
      const place = rows.filter((found) => !found.archived).findIndex((found) => found.id === row.id) + 1 + by;
      say('done', t('workconfig.resolutions.moved-done', { name: label, place }), true);
    } catch (error) {
      say('failed', t('workconfig.resolutions.move-failed', { reason: reason(requestErrorCode(error)) }), true);
    }
    setActing(false);
    page.reload();
  };
  const live = rows.filter((row) => !row.archived);
  const items: ResolutionItem[] = rows.map((row) => {
    const name = names.get(row.id);
    const label = nameText(name, t, 'resolutions');
    const index = live.indexOf(row);
    const actions: RowMenuItem[] = row.archived
      ? [
          {
            id: 'restore',
            label: t('workconfig.resolutions.restore'),
            disabled: held,
            onSelect: () => void archive(row, label, false, false),
            testId: 'workconfig.resolution.restore',
          },
        ]
      : [
          {
            id: 'rename',
            label: t('workconfig.resolutions.rename'),
            onSelect: () => setDialog({ row }),
            testId: 'workconfig.resolution.rename',
          },
          {
            id: 'up',
            label: t('workconfig.resolutions.up'),
            disabled: index === 0 || held,
            onSelect: () => void move(row, label, -1),
            testId: 'workconfig.resolution.up',
          },
          {
            id: 'down',
            label: t('workconfig.resolutions.down'),
            disabled: index === live.length - 1 || held,
            onSelect: () => void move(row, label, 1),
            testId: 'workconfig.resolution.down',
          },
          {
            id: 'archive',
            label: t('workconfig.resolutions.archive'),
            disabled: held,
            onSelect: () => void archive(row, label, true, true),
            testId: 'workconfig.resolution.archive',
          },
        ];
    return { row, name, label, place: row.archived ? null : index + 1, actions: page.admin ? actions : null };
  });
  const dialogElement =
    dialog === null ? null : (
      <ResolutionDialog
        org={org}
        {...(dialog.row !== undefined && { row: dialog.row })}
        name={dialog.row === undefined ? undefined : names.get(dialog.row.id)}
        position={nextPosition(rows)}
        onClose={(wrote) => {
          setDialog(null);
          // a half-done save (the row stored, its name not): the page shows the row to name and the counts again
          if (wrote) page.reload();
        }}
        onSaved={(label) => {
          setDialog(null);
          say('done', t('workconfig.resolution.saved', { name: label }));
          page.reload();
        }}
      />
    );
  return { page, items, live: live.length, notice, dialogElement, openNew: () => setDialog({}) };
}

/** The landing page `/o/:org/settings/resolutions` (module comment). */
export function ResolutionsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { page, items, live, notice, dialogElement, openNew } = useResolutions(org);
  const shown = items.filter((item) => !item.row.archived);
  const archived = items.length - shown.length;
  const full = live >= RESOLUTIONS_LIVE_MAX;
  const value = page.read.value;
  const head = (
    <PageHead
      title={t('workconfig.resolutions.title')}
      info={
        <Info topic={t('workconfig.resolutions.title')} testId="workconfig.resolutions.info">
          {t('workconfig.resolutions.intro')}
        </Info>
      }
      testId="workconfig.resolutions.head"
      tools={
        page.admin && page.scope === 'readable' && value !== null && !full ? (
          <button type="button" className={PRIMARY} onClick={openNew} data-testid="workconfig.resolutions.new">
            {t('workconfig.resolutions.new')}
          </button>
        ) : undefined
      }
    />
  );
  return (
    <Page head={head} testId="workconfig.resolutions" data={{ 'data-read': String(page.read.status === 'ready') }}>
      {page.scope === 'none' ? (
        <NotOpen testId="workconfig.resolutions.not-open" />
      ) : value === null ? (
        <ReadState
          read={readView(page)}
          failed="workconfig.resolutions.failed"
          loading="workconfig.resolutions.loading"
          testId="workconfig.resolutions.read"
        />
      ) : (
        <>
          <StaleFailure
            read={readView(page)}
            failed="workconfig.resolutions.stale"
            loading="workconfig.resolutions.loading"
            testId="workconfig.resolutions.stale"
          />
          <NoticeLine notice={notice} testId="workconfig.resolutions.notice" settled={page.read.status !== 'loading'} />
          <section
            className={SECTION}
            aria-labelledby="workconfig-resolutions"
            data-testid="workconfig.resolutions.live"
          >
            <InfoRow
              info={
                <Info topic={t('workconfig.resolutions.live')} testId="workconfig.resolutions.built-in">
                  {t('workconfig.resolutions.built-in')}
                </Info>
              }
            >
              <h2 id="workconfig-resolutions" className={SECTION_TITLE}>
                {t('workconfig.resolutions.live')}
              </h2>
            </InfoRow>
            <Overview
              total={shown.length}
              allTo={allPath(org)}
              {...(archived > 0 && {
                remainder: { label: t('workconfig.resolutions.archived-link', { count: archived }), to: allPath(org) },
              })}
              testId="workconfig.resolutions.overview"
            >
              {shown.length === 0 ? (
                <p className="text-sm text-theme-text-body" data-testid="workconfig.resolutions.empty">
                  {t(page.admin ? 'workconfig.resolutions.empty-admin' : 'workconfig.resolutions.empty')}
                </p>
              ) : (
                <OverviewList<ResolutionItem>
                  items={shown}
                  getKey={keyOf}
                  Row={ResolutionRowView}
                  label={t('workconfig.resolutions.live')}
                  testId="workconfig.resolutions.list"
                />
              )}
            </Overview>
            {page.admin && full && (
              <p className="text-sm text-theme-text-body" data-testid="workconfig.resolutions.full">
                {t('workconfig.resolutions.full', { count: RESOLUTIONS_LIVE_MAX })}
              </p>
            )}
          </section>
          {!page.admin && (
            <p className="text-sm text-theme-text-body" data-testid="workconfig.resolutions.readonly">
              {t('workconfig.resolutions.readonly')}
            </p>
          )}
        </>
      )}
      {dialogElement}
    </Page>
  );
}

/** The full list `/o/:org/settings/resolutions/all` (module comment). */
export function ResolutionsAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { page, items, notice, dialogElement } = useResolutions(org);
  const sorts = useMemo<readonly SortDef<ResolutionItem>[]>(
    // the hub's order: the live ones by position, the archived ones after them
    () => [{ id: 'order', label: t('workconfig.sort.order'), compare: () => 0 }],
    [t],
  );
  const ordered = useMemo(
    () => [...items.filter((item) => !item.row.archived), ...items.filter((item) => item.row.archived)],
    [items],
  );
  return (
    <>
      <FullListPage<ResolutionItem>
        title={t('workconfig.resolutions.all')}
        back={{ to: resolutionsPath(org), label: t('workconfig.resolutions.back') }}
        searchLabel={t('workconfig.resolutions.search')}
        searchPlaceholder={t('workconfig.resolutions.search')}
        listId="work.resolutions"
        items={ordered}
        getKey={keyOf}
        Row={ResolutionRowView}
        text={(item) => item.label}
        sorts={sorts}
        ready={page.read.value !== null}
        testId="workconfig.resolutions.page"
        intro={
          <>
            <span hidden data-testid="workconfig.resolutions.page.read" data-read={page.read.status === 'ready'} />
            {page.read.value !== null && (
              <StaleFailure
                read={readView(page)}
                failed="workconfig.resolutions.stale"
                loading="workconfig.resolutions.loading"
                testId="workconfig.resolutions.stale"
              />
            )}
            <NoticeLine
              notice={notice}
              testId="workconfig.resolutions.notice"
              settled={page.read.status !== 'loading'}
            />
          </>
        }
        rowAttributes={(item) => ({ 'data-testid': 'workconfig.resolutions.item', 'data-resolution': item.row.id })}
        empty={
          page.scope === 'none' ? (
            <NotOpen testId="workconfig.resolutions.not-open" />
          ) : page.read.value === null ? (
            <ReadState
              read={readView(page)}
              failed="workconfig.resolutions.failed"
              loading="workconfig.resolutions.loading"
              testId="workconfig.resolutions.read"
            />
          ) : (
            <p className="text-sm text-theme-text-body" data-testid="workconfig.resolutions.empty">
              {t('workconfig.resolutions.empty')}
            </p>
          )
        }
      />
      {dialogElement}
    </>
  );
}
