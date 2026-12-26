// The issue types of an organization (ADR-906 sections 2 and 10; work package WM-19a): the page
// `/o/:org/settings/issue-types` of the category "Organization" with the five built-in types and the first ten live own
// types by name, and its full list `/o/:org/settings/issue-types/all` with every own type, the archived ones too, in the
// shared sub-page shell with a search (calm pages C3 and C4, ADR-796). An admin of the organization adds a type ("New
// type"), changes its name, icon and colour ("Edit"; its level is set once) and archives or restores it; a member reads.
// An archived type stays on the tasks that hold it (ADR-906 section 2, "Archived, not deleted"); nothing is deleted.
//
// The hub holds the level, the icon code and the colour name (`GET /v1/orgs/{org}/issue-types`); the name is the sealed
// `type.profile` (`core/work/config.ts`). Both are read again at every visit and after every write. A name the store
// does not hold (a row whose name could not be stored) or cannot open (a locked event) is said in words, never as an ID.
import { useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { uuid7 } from '../../../core/encoding/ids';
import { requestErrorCode } from '../../../core/requests/client';
import { COLORS, type ColorName, type IconCode, ICONS, LEVELS, type Level } from '../../../core/work/codes';
import {
  archiveConfig,
  type BuiltInRow,
  checkedName,
  type ConfigName,
  type IssueTypes,
  type OwnTypeRow,
  putIssueType,
  readIssueTypes,
  TYPES_LIVE_MAX,
  writeConfigName,
} from '../../../core/work/config';
import { TYPE_KIND } from '../../../core/work/names';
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
import { COLOR_TEXT, IconOfCode, TypeIcon } from '../../work/TypeIcon';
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
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/work';
import '../../../core/i18n/lazy/workconfig';

/** The landing page and its full list. */
const typesPath = (org: string) => `/o/${encodeURIComponent(org)}/settings/issue-types`;
const allPath = (org: string) => `${typesPath(org)}/all`;

/** An own type as a row shows it, with what its menu does. */
interface TypeItem {
  readonly row: OwnTypeRow;
  readonly name: ConfigName | undefined;
  readonly label: string;
  /** The row's menu (an admin's), else null. */
  readonly actions: readonly RowMenuItem[] | null;
}

/** Two items by their labels in code-point order, a type without a readable name last. */
function byLabel(a: TypeItem, b: TypeItem): number {
  const named = Number(b.name?.kind === 'named') - Number(a.name?.kind === 'named');
  if (named !== 0) return named;
  if (a.label === b.label) return a.row.id < b.row.id ? -1 : 1;
  return a.label < b.label ? -1 : 1;
}

/** One own type: its icon in its colour, its name, its level and colour, "Archived", and an admin's menu. */
function TypeRow({ item }: RowProps<TypeItem>) {
  const { t } = useI18n();
  const { row } = item;
  return (
    <div className="flex min-w-0 items-center gap-3" data-testid="workconfig.type" data-type={row.id}>
      <span
        className={`inline-flex shrink-0 ${row.color === null ? 'text-theme-work-type-task' : COLOR_TEXT[row.color]}`}
      >
        <IconOfCode code={row.icon} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col">
        <span
          className={`min-w-0 [overflow-wrap:anywhere] ${item.name?.kind === 'named' ? 'text-theme-text' : 'italic text-theme-text-muted'}`}
          data-testid="workconfig.type.name"
        >
          {item.label}
        </span>
        <span className="text-xs text-theme-text-muted" data-testid="workconfig.type.facts">
          {t('workconfig.types.level', { level: t(`workconfig.level.${row.level}`) })}
          {' · '}
          {row.color === null
            ? t('workconfig.types.no-color')
            : t('workconfig.types.color', { color: t(`ticketing.color.${row.color}`) })}
          {row.archived && (
            <>
              {' · '}
              <span data-testid="workconfig.type.archived">{t('workconfig.types.archived')}</span>
            </>
          )}
        </span>
      </div>
      {item.actions !== null && <RowMenu name={item.label} items={item.actions} testId="workconfig.type.menu" flipUp />}
    </div>
  );
}

const keyOf = (item: TypeItem): string => item.row.id;

/** One built-in type: its icon, its name and its level (it cannot be changed). */
function BuiltInTypeRow({ item }: RowProps<BuiltInRow>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 items-center gap-3" data-type={item.type}>
      <TypeIcon type={{ builtIn: item.type, icon: item.icon, name: null, color: null, level: item.level }} />
      <span className="min-w-0 text-theme-text">{t(`work.type.${item.type}`)}</span>
      <span className="text-xs text-theme-text-muted">{t(`workconfig.level.${item.level}`)}</span>
    </div>
  );
}

/** The dialog of a new or a stored type (module comment). */
function TypeDialog({
  org,
  row,
  name,
  onClose,
  onSaved,
}: {
  readonly org: string;
  /** The stored type; absent: a new one. */
  readonly row?: OwnTypeRow;
  readonly name: ConfigName | undefined;
  /** Closed without a finished save; `wrote`: the dialog stored something (a row whose name then failed), so the
   *  page reads again. */
  readonly onClose: (wrote: boolean) => void;
  readonly onSaved: (label: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [wrote, setWrote] = useState(false);
  // the ID of a new type, chosen once: a save repeated after a lost answer is the same type
  const [id] = useState(() => row?.id ?? uuid7(app.tasks.now()));
  const known = name?.kind === 'named' ? name.name : '';
  const [text, setText] = useState(known);
  const [level, setLevel] = useState<Level>(row?.level ?? 'standard');
  const [icon, setIcon] = useState<IconCode>(row?.icon ?? 'task');
  const [color, setColor] = useState<ColorName | null>(row?.color ?? null);
  // what the hub and the log hold as far as this dialog knows: the row's fields and the name stored last
  const [stored, setStored] = useState(row === undefined ? null : { icon: row.icon, color: row.color });
  const [storedName, setStoredName] = useState(name?.kind === 'named' ? known : null);
  const [busy, setBusy] = useState(false);
  const [invalid, setInvalid] = useState(false);
  const [failure, setFailure] = useState<{ readonly code: string; readonly rowStored: boolean } | null>(null);
  // a name this browser cannot open is kept unless the admin types a new one
  const keepLocked = name?.kind === 'locked' && text.trim() === '';
  const save = async () => {
    const checked = keepLocked ? null : checkedName(text);
    if (!keepLocked && checked === null) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setBusy(true);
    setFailure(null);
    let rowStored = stored !== null && stored.icon === icon && stored.color === color;
    try {
      if (!rowStored) {
        const answer = await putIssueType(app.tasks, org, id, { level: row?.level ?? level, icon, color });
        setStored({ icon: answer.icon, color: answer.color });
        setWrote(true);
        rowStored = true;
      }
      if (checked !== null && checked !== storedName) {
        await writeConfigName(app.tasks, org, TYPE_KIND, id, checked);
        setStoredName(checked);
        setWrote(true);
      }
      onSaved(checked ?? nameText(name, t, 'types'));
    } catch (error) {
      setFailure({ code: writeCode(error), rowStored });
      setBusy(false);
    }
  };
  const title =
    row === undefined
      ? t('workconfig.type.dialog.new')
      : t('workconfig.type.dialog.edit', { name: nameText(name, t, 'types') });
  return (
    <Sheet title={title} testId="workconfig.type.dialog" busy={busy} onClose={() => onClose(wrote)}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="workconfig.type.form"
      >
        <div className="flex min-w-0 flex-col gap-1">
          <label htmlFor={`${id}-name`} className="text-sm font-medium text-theme-text">
            {t('workconfig.type.name')}
          </label>
          <input
            id={`${id}-name`}
            className={INPUT}
            value={text}
            maxLength={200}
            disabled={busy}
            aria-invalid={invalid ? true : undefined}
            aria-describedby={invalid ? `${id}-name-invalid` : undefined}
            placeholder={name?.kind === 'locked' ? t('workconfig.types.locked') : undefined}
            onChange={(event) => setText(event.target.value)}
            data-testid="workconfig.type.name-field"
          />
          {invalid && (
            <p
              id={`${id}-name-invalid`}
              className="text-xs text-theme-danger-text"
              data-testid="workconfig.type.invalid"
            >
              {t('workconfig.type.name.invalid')}
            </p>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <label htmlFor={`${id}-level`} className="text-sm font-medium text-theme-text">
            {t('workconfig.type.level')}
          </label>
          {/* a choice only while the type's row is not stored: once stored (also when its name failed after it) the
              level is the hub's and set once */}
          {row === undefined && stored === null ? (
            <select
              id={`${id}-level`}
              className={INPUT}
              value={level}
              disabled={busy}
              onChange={(event) => setLevel(event.target.value as Level)}
              data-testid="workconfig.type.level"
            >
              {LEVELS.map((value) => (
                <option key={value} value={value}>
                  {t(`workconfig.level.${value}`)}
                </option>
              ))}
            </select>
          ) : (
            <InfoRow
              info={
                <Info topic={t('workconfig.type.level')} testId="workconfig.type.level.info">
                  {t('workconfig.type.level.fixed')}
                </Info>
              }
            >
              <output id={`${id}-level`} className="text-sm text-theme-text" data-testid="workconfig.type.level-fixed">
                {t(`workconfig.level.${row?.level ?? level}`)}
              </output>
            </InfoRow>
          )}
        </div>
        <fieldset className="flex min-w-0 flex-col gap-2" disabled={busy} data-testid="workconfig.type.icons">
          <legend className="mb-2 text-sm font-medium text-theme-text">{t('workconfig.type.icon')}</legend>
          <div className="grid min-w-0 grid-cols-1 gap-1 min-[420px]:grid-cols-2">
            {ICONS.map((code) => (
              <label
                key={code}
                className="flex min-h-11 min-w-0 cursor-pointer items-center gap-2 rounded border border-transparent px-2 has-[:checked]:border-theme-accent-border-strong has-[:checked]:font-semibold"
              >
                <input
                  type="radio"
                  name={`${id}-icon`}
                  value={code}
                  checked={icon === code}
                  onChange={() => setIcon(code)}
                  data-testid="workconfig.type.icon"
                />
                <span
                  className={`inline-flex shrink-0 ${color === null ? 'text-theme-work-type-task' : COLOR_TEXT[color]}`}
                >
                  <IconOfCode code={code} />
                </span>
                <span className="min-w-0 text-sm text-theme-text">{t(`workconfig.icon.${code}`)}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="flex min-w-0 flex-col gap-1">
          <label htmlFor={`${id}-color`} className="text-sm font-medium text-theme-text">
            {t('workconfig.type.color')}
          </label>
          <select
            id={`${id}-color`}
            className={INPUT}
            value={color ?? ''}
            disabled={busy}
            onChange={(event) => setColor(event.target.value === '' ? null : (event.target.value as ColorName))}
            data-testid="workconfig.type.color"
          >
            <option value="">{t('workconfig.types.no-color')}</option>
            {COLORS.map((value) => (
              <option key={value} value={value}>
                {t(`ticketing.color.${value}`)}
              </option>
            ))}
          </select>
        </div>
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" tabIndex={-1} data-testid="workconfig.type.saving">
            {t('workconfig.type.saving')}
          </p>
        )}
        {failure !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="workconfig.type.failed"
            data-code={failure.code}
          >
            {failure.code === NAME_LOCKED
              ? t('workconfig.type.name-locked')
              : t(failure.rowStored ? 'workconfig.type.name-failed' : 'workconfig.type.failed', {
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
            data-testid="workconfig.type.cancel"
          >
            {t('workconfig.type.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="workconfig.type.save">
            {t('workconfig.type.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** What both pages share: the read, the items, the notice and the dialog (module comment). */
function useTypes(org: string) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const page: ConfigPage<IssueTypes> = useConfigPage(org, TYPE_KIND, (session) => readIssueTypes(session.tasks, org));
  const rows = useMemo(() => page.read.value?.types ?? [], [page.read.value]);
  const names = useConfigNames(
    org,
    TYPE_KIND,
    rows.map((row) => row.id),
  );
  const [notice, setNotice] = useState<Notice | null>(null);
  const [dialog, setDialog] = useState<{ readonly row?: OwnTypeRow } | null>(null);
  const [acting, setActing] = useState(false);
  // an archive or a restore is on its way, or its re-read has not answered: the rows are the old read, so a row's
  // archive or restore is not offered again until the hub's rows are read again
  const held = acting || page.read.status === 'loading';
  const say = (tone: Notice['tone'], text: string, focus = false) =>
    setNotice((before) => ({ tone, text, focus, seq: (before?.seq ?? 0) + 1 }));
  const archive = async (row: OwnTypeRow, label: string, archived: boolean, leaves: boolean) => {
    setActing(true);
    try {
      await archiveConfig(app.tasks, org, 'issue-types', row.id, archived);
      say(
        'done',
        t(archived ? 'workconfig.types.archived-done' : 'workconfig.types.restored-done', { name: label }),
        leaves,
      );
    } catch (error) {
      say('failed', t('workconfig.types.action-failed', { name: label, reason: reason(requestErrorCode(error)) }));
    }
    setActing(false);
    page.reload();
  };
  /** The items of the rows; `leaves` says whether a row leaves the shown list when it is archived (the landing page
   *  shows the live ones only). */
  const items = (leaves: boolean): TypeItem[] =>
    rows
      .map((row): TypeItem => {
        const name = names.get(row.id);
        const label = nameText(name, t, 'types');
        const actions: RowMenuItem[] = [
          {
            id: 'edit',
            label: t('workconfig.types.edit'),
            onSelect: () => setDialog({ row }),
            testId: 'workconfig.type.edit',
          },
          row.archived
            ? {
                id: 'restore',
                label: t('workconfig.types.restore'),
                disabled: held,
                onSelect: () => void archive(row, label, false, false),
                testId: 'workconfig.type.restore',
              }
            : {
                id: 'archive',
                label: t('workconfig.types.archive'),
                disabled: held,
                onSelect: () => void archive(row, label, true, leaves),
                testId: 'workconfig.type.archive',
              },
        ];
        return { row, name, label, actions: page.admin ? actions : null };
      })
      .sort(byLabel);
  const dialogElement =
    dialog === null ? null : (
      <TypeDialog
        org={org}
        {...(dialog.row !== undefined && { row: dialog.row })}
        name={dialog.row === undefined ? undefined : names.get(dialog.row.id)}
        onClose={(wrote) => {
          setDialog(null);
          // a half-done save (the row stored, its name not): the page shows the row to name and the counts again
          if (wrote) page.reload();
        }}
        onSaved={(label) => {
          setDialog(null);
          say('done', t('workconfig.type.saved', { name: label }));
          page.reload();
        }}
      />
    );
  return { page, items, notice, dialogElement, openNew: () => setDialog({}) };
}

/** The landing page `/o/:org/settings/issue-types` (module comment). */
export function IssueTypesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { page, items, notice, dialogElement, openNew } = useTypes(org);
  const all = items(true);
  const live = all.filter((item) => !item.row.archived);
  const archived = all.length - live.length;
  const value = page.read.value;
  // the hub's live bound: a new type would be refused, so the page says it instead of offering one
  const full = live.length >= TYPES_LIVE_MAX;
  const head = (
    <PageHead
      title={t('workconfig.types.title')}
      info={
        <Info topic={t('workconfig.types.title')} testId="workconfig.types.info">
          {t('workconfig.types.intro')}
        </Info>
      }
      testId="workconfig.types.head"
      tools={
        page.admin && page.scope === 'readable' && value !== null && !full ? (
          <button type="button" className={PRIMARY} onClick={openNew} data-testid="workconfig.types.new">
            {t('workconfig.types.new')}
          </button>
        ) : undefined
      }
    />
  );
  return (
    <Page head={head} testId="workconfig.types" data={{ 'data-read': String(page.read.status === 'ready') }}>
      {page.scope === 'none' ? (
        <NotOpen testId="workconfig.types.not-open" />
      ) : value === null ? (
        <ReadState
          read={readView(page)}
          failed="workconfig.types.failed"
          loading="workconfig.types.loading"
          testId="workconfig.types.read"
        />
      ) : (
        <>
          <StaleFailure
            read={readView(page)}
            failed="workconfig.types.stale"
            loading="workconfig.types.loading"
            testId="workconfig.types.stale"
          />
          <NoticeLine notice={notice} testId="workconfig.types.notice" settled={page.read.status !== 'loading'} />
          <section className={SECTION} aria-labelledby="workconfig-built-in" data-testid="workconfig.types.built-in">
            <InfoRow
              info={
                <Info topic={t('workconfig.types.built-in')} testId="workconfig.types.built-in.info">
                  {t('workconfig.types.built-in.intro')}
                </Info>
              }
            >
              <h2 id="workconfig-built-in" className={SECTION_TITLE}>
                {t('workconfig.types.built-in')}
              </h2>
            </InfoRow>
            <OverviewList<BuiltInRow>
              items={value.builtIn}
              getKey={(type) => type.type}
              Row={BuiltInTypeRow}
              label={t('workconfig.types.built-in')}
              testId="workconfig.built-in"
            />
          </section>
          <section className={SECTION} aria-labelledby="workconfig-own" data-testid="workconfig.types.own">
            <h2 id="workconfig-own" className={SECTION_TITLE}>
              {t('workconfig.types.own')}
            </h2>
            <Overview
              total={live.length}
              allTo={allPath(org)}
              {...(archived > 0 && {
                remainder: { label: t('workconfig.types.archived-link', { count: archived }), to: allPath(org) },
              })}
              testId="workconfig.types.overview"
            >
              {live.length === 0 ? (
                <p className="text-sm text-theme-text-body" data-testid="workconfig.types.empty">
                  {t(page.admin ? 'workconfig.types.own.empty-admin' : 'workconfig.types.own.empty')}
                </p>
              ) : (
                <OverviewList<TypeItem>
                  items={live}
                  getKey={keyOf}
                  Row={TypeRow}
                  label={t('workconfig.types.own')}
                  testId="workconfig.types.list"
                />
              )}
            </Overview>
            {page.admin && full && (
              <p className="text-sm text-theme-text-body" data-testid="workconfig.types.full">
                {t('workconfig.types.full', { count: TYPES_LIVE_MAX })}
              </p>
            )}
          </section>
          {!page.admin && (
            <p className="text-sm text-theme-text-body" data-testid="workconfig.types.readonly">
              {t('workconfig.types.readonly')}
            </p>
          )}
        </>
      )}
      {dialogElement}
    </Page>
  );
}

/** The full list `/o/:org/settings/issue-types/all` (module comment). */
export function IssueTypesAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { page, items, notice, dialogElement } = useTypes(org);
  const all = items(false);
  const sorts = useMemo<readonly SortDef<TypeItem>[]>(
    // by name: the order the items come in (`byLabel`)
    () => [{ id: 'name', label: t('workconfig.sort.name'), compare: () => 0 }],
    [t],
  );
  return (
    <>
      <FullListPage<TypeItem>
        title={t('workconfig.types.all')}
        back={{ to: typesPath(org), label: t('workconfig.types.back') }}
        searchLabel={t('workconfig.types.search')}
        searchPlaceholder={t('workconfig.types.search')}
        listId="work.types"
        items={all}
        getKey={keyOf}
        Row={TypeRow}
        text={(item) => item.label}
        sorts={sorts}
        ready={page.read.value !== null}
        testId="workconfig.types.page"
        intro={
          <>
            <span hidden data-testid="workconfig.types.page.read" data-read={page.read.status === 'ready'} />
            {page.read.value !== null && (
              <StaleFailure
                read={readView(page)}
                failed="workconfig.types.stale"
                loading="workconfig.types.loading"
                testId="workconfig.types.stale"
              />
            )}
            <NoticeLine notice={notice} testId="workconfig.types.notice" settled={page.read.status !== 'loading'} />
          </>
        }
        rowAttributes={(item) => ({ 'data-testid': 'workconfig.types.item', 'data-type': item.row.id })}
        empty={
          page.scope === 'none' ? (
            <NotOpen testId="workconfig.types.not-open" />
          ) : page.read.value === null ? (
            <ReadState
              read={readView(page)}
              failed="workconfig.types.failed"
              loading="workconfig.types.loading"
              testId="workconfig.types.read"
            />
          ) : (
            <p className="text-sm text-theme-text-body" data-testid="workconfig.types.empty">
              {t('workconfig.types.own.empty')}
            </p>
          )
        }
      />
      {dialogElement}
    </>
  );
}
