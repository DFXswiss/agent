// The measuring runs of an organization (ADR-2852): `/o/:org/repos/measuring`, a calm page below the repository
// overview. The repositories a run can be started for with the setting of the runs, beside them the newest nights without
// a run when there are some (`measuringNights.tsx`), then the rows of develop that need a person when there are
// some (`measuringGivenUp.tsx`), then the newest runs; every run is on the list page the link below them leads to
// (`AllMeasuringScreen.tsx`). An administrator of the organization starts one or all, stops a run and changes the
// setting; everyone else reads. The way of the agent tool: `agent-platform measure`.
import '../../../core/i18n/lazy/measuring';
import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import {
  type Bound,
  BOUND_NAMES,
  BOUNDS,
  FREE_PERCENT,
  FREE_PERCENT_MAX,
  type Measured,
  nameOf,
  type Numbers,
  type RunPage,
  saveSetting,
  type Setting,
  type Start,
  startRuns,
  taskIn,
  UNDER_WAY,
} from '../../../core/measuring/runs';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ActionDialog, BUTTON, FIELD, LABEL, PRIMARY } from '../members/ActionDialog';
import { GivenUpRows } from './measuringGivenUp';
import { Nights } from './measuringNights';
import { Code, type DialogProps, Failure, type Item, RunLine, useMeasuring } from './measuringRuns';
import { measuringPath, repoPath } from './parts';

/** The newest runs the page shows: one of each repository in a night. */
const RUNS_SHOWN = 5;
/** The repositories and the nights side by side on the desktop: so the nights keep the page within the height of C2. */
const BESIDE = 'grid min-w-0 items-start gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]';
/** The reasons of a start that gave no run, with a sentence of their own. */
const START_REASONS: ReadonlySet<string> = new Set(['no_task', 'not_read']);

/** The open dialog: the start of a repository (null: every one), or the setting. */
type Asked = { readonly kind: 'start'; readonly repo: string | null } | { readonly kind: 'setting' };

const taskPath = (org: string, task: string): string => `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;

/** What the last start gave, one sentence per repository. */
function Outcome({ starts }: { readonly starts: readonly Start[] }) {
  const { t } = useI18n();
  const said = (start: Start) => {
    const repo = nameOf(start);
    if (start.id !== null) return t(start.joined ? 'measuring.start.joined' : 'measuring.start.began', { repo });
    const reason = start.reason ?? '';
    if (START_REASONS.has(reason)) return t(`measuring.start.reason.${reason}`, { repo });
    return (
      <>
        {t('measuring.start.reason.other', { repo })}
        {reason !== '' && <Code code={reason} />}
      </>
    );
  };
  return (
    <div role="status" className="flex flex-col gap-1 text-sm text-gray-900" data-testid="measuring.outcome">
      {starts.map((start) => (
        <div key={nameOf(start)}>{said(start)}</div>
      ))}
    </div>
  );
}

function SettingLine({ org, setting }: { readonly org: string; readonly setting: Setting | null }) {
  const { t, locale } = useI18n();
  if (setting === null)
    return (
      <p className="text-sm text-gray-900" data-testid="measuring.setting.none">
        {t('measuring.setting.none')}
      </p>
    );
  const named = BOUND_NAMES.flatMap((name) => {
    const value = setting.bounds[name];
    return value === null ? [] : [[name, formatNumber(value, locale)] as const];
  });
  const bounds = Object.fromEntries(named);
  return (
    <div className="flex flex-wrap items-center gap-x-4 text-sm text-gray-700" data-testid="measuring.setting">
      <Link className="text-blue-800 underline" to={taskPath(org, setting.taskId)}>
        {t('measuring.setting.task')}
      </Link>
      <span>{t('measuring.setting.free', { percent: formatNumber(setting.freePercent, locale) })}</span>
      <span data-testid="measuring.setting.bounds">{t('measuring.setting.bounds', bounds)}</span>
      <Info topic={t('measuring.setting.bounds.topic')} testId="measuring.setting.bounds.info">
        {t('measuring.setting.bounds.info')}
      </Info>
      {setting.bounds.renew_hours !== null && (
        <span data-testid="measuring.setting.renew">{t('measuring.setting.renew', bounds)}</span>
      )}
    </div>
  );
}

interface RepositoriesProps {
  readonly org: string;
  readonly page: RunPage;
  readonly admin: boolean;
  readonly starts: readonly Start[];
  readonly onAsk: (asked: Asked) => void;
}

/** The repositories a run can be started for, and the setting of the runs. */
function Repositories({ org, page, admin, starts, onAsk }: RepositoriesProps) {
  const { t } = useI18n();
  const ready = page.setting !== null;
  const line = (repo: Measured) => {
    const name = nameOf(repo);
    return (
      <li key={name} className="flex min-w-0 flex-wrap items-center justify-between gap-x-4">
        <span className="min-w-0 [overflow-wrap:anywhere]">{name}</span>
        {admin && (
          <button
            type="button"
            className={BUTTON}
            disabled={!ready}
            onClick={() => onAsk({ kind: 'start', repo: name })}
            aria-label={t('measuring.start.named', { repo: name })}
            data-testid="measuring.start"
            data-repo={name}
          >
            {t('measuring.start')}
          </button>
        )}
      </li>
    );
  };
  return (
    <Card
      title={t('measuring.repositories')}
      tools={
        admin && page.repositories.length > 1 ? (
          <button
            type="button"
            className={PRIMARY}
            disabled={!ready}
            onClick={() => onAsk({ kind: 'start', repo: null })}
            data-testid="measuring.start.all"
          >
            {t('measuring.start.all')}
          </button>
        ) : undefined
      }
      testId="measuring.repositories"
    >
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        {starts.length > 0 && <Outcome starts={starts} />}
        {page.repositories.length === 0 ? (
          <p className="text-sm text-gray-600" data-testid="measuring.repositories.none">
            {t('measuring.repositories.none')}
          </p>
        ) : (
          <ul className="grid min-w-0 gap-x-8 gap-y-2 lg:grid-cols-2">{page.repositories.map(line)}</ul>
        )}
        <SettingLine org={org} setting={page.setting} />
        {admin && (
          <button
            type="button"
            className={`${BUTTON} self-start`}
            onClick={() => onAsk({ kind: 'setting' })}
            data-testid="measuring.setting.edit"
          >
            {t('measuring.setting.edit')}
          </button>
        )}
      </div>
    </Card>
  );
}

/** The number a person wrote, null when it is none from `min` to `max`. */
function within(text: string, min: number, max: number): number | null {
  const value = /^\d{1,2}$/.test(text.trim()) ? Number(text) : null;
  return value !== null && value >= min && value <= max ? value : null;
}

/** The numbers the dialog begins with: those of the setting, or the ones the hub gives a first setting by itself. */
function numbersOf(setting: Setting | null): Numbers {
  const bounds = BOUND_NAMES.map((name) => [name, setting?.bounds[name] ?? BOUNDS[name].first]);
  return { free_percent: setting?.freePercent ?? FREE_PERCENT, ...Object.fromEntries(bounds) } as Numbers;
}

interface SettingDialogProps extends Omit<DialogProps, 'onDone'> {
  readonly setting: Setting | null;
  /** Whether the hub takes the lead time of the renewal (`RunPage.renews`). */
  readonly renews: boolean;
  /** Takes the setting as the hub has it after the change. */
  readonly onDone: (setting: Setting) => void;
}

function SettingDialog({ org, setting, renews, onClose, onDone }: SettingDialogProps) {
  const { t, error } = useI18n();
  const { app } = useAppEnv();
  // the numbers of the moment the dialog opened: the page reads the setting again below it, and a number the person did
  // not touch is no change of theirs
  const [opened] = useState(() => numbersOf(setting));
  const [names] = useState(() => BOUND_NAMES.filter((name) => renews || name !== 'renew_hours'));
  const [task, setTask] = useState(setting?.taskId ?? '');
  const [free, setFree] = useState(String(opened.free_percent));
  const [typed, setTyped] = useState(
    () => Object.fromEntries(names.map((name) => [name, String(opened[name])])) as Record<Bound, string>,
  );
  const taskId = taskIn(task);
  const numbers = [
    ['free_percent', within(free, 0, FREE_PERCENT_MAX)] as const,
    ...names.map((name) => [name, within(typed[name], BOUNDS[name].min, BOUNDS[name].max)] as const),
  ];
  const changed = Object.fromEntries(numbers.filter(([name, value]) => value !== opened[name])) as Partial<Numbers>;
  return (
    <ActionDialog
      title={t('measuring.setting.title')}
      testId="measuring.setting.dialog"
      confirmLabel={t('measuring.setting.save')}
      ready={taskId !== null && numbers.every(([, value]) => value !== null)}
      // the dialog asks only while it is ready
      run={() => saveSetting(app.tasks, org, taskId!, changed)}
      onDone={onDone}
      onClose={onClose}
      errorText={(code) => (code === 'not_found' ? t('measuring.setting.no-task') : error(code).title)}
    >
      <p className="text-sm text-gray-900" data-testid="measuring.setting.dialog.cost">
        {t('measuring.setting.hint')}
      </p>
      <label className={LABEL}>
        {t('measuring.setting.field.task')}
        <input
          className={FIELD}
          value={task}
          onChange={(event) => setTask(event.target.value)}
          data-testid="measuring.setting.dialog.task"
        />
      </label>
      <label className={LABEL}>
        {t('measuring.setting.field.free')}
        <input
          className={FIELD}
          inputMode="numeric"
          value={free}
          onChange={(event) => setFree(event.target.value)}
          data-testid="measuring.setting.dialog.free"
        />
      </label>
      {names.map((name) => (
        <label key={name} className={LABEL}>
          {t(`measuring.setting.field.${name}`, { min: BOUNDS[name].min, max: BOUNDS[name].max })}
          <input
            className={FIELD}
            inputMode="numeric"
            value={typed[name]}
            onChange={(event) => setTyped({ ...typed, [name]: event.target.value })}
            data-testid={`measuring.setting.dialog.${name}`}
          />
        </label>
      ))}
    </ActionDialog>
  );
}

/** The dialog that is open: each change is confirmed once. */
function Asking(
  props: DialogProps & {
    asked: Asked;
    setting: Setting | null;
    renews: boolean;
    onStarted: (starts: readonly Start[]) => void;
    onSet: (setting: Setting) => void;
  },
) {
  const { org, asked, setting, renews, onStarted, onSet, onDone, onClose } = props;
  const { t } = useI18n();
  const { app } = useAppEnv();
  if (asked.kind === 'setting')
    return <SettingDialog org={org} setting={setting} renews={renews} onDone={onSet} onClose={onClose} />;
  const { repo } = asked;
  return (
    <ActionDialog
      title={repo === null ? t('measuring.start.title.all') : t('measuring.start.title', { repo })}
      testId="measuring.start.dialog"
      confirmLabel={t('measuring.start')}
      run={() => startRuns(app.tasks, org, repo).then(onStarted)}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-sm text-gray-700">{t('measuring.start.text')}</p>
    </ActionDialog>
  );
}

/** The newest runs and the way to every one. The hub names no total of the runs, so the link names none. */
function Newest({
  org,
  items,
  more,
}: {
  readonly org: string;
  readonly items: readonly Item[];
  readonly more: boolean;
}) {
  const { t } = useI18n();
  const wayOn = more ? { remainder: { label: t('measuring.all.open'), to: `${measuringPath(org)}/runs/all` } } : {};
  return (
    <Card title={t('measuring.newest')} testId="measuring.newest">
      {items.length === 0 ? (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid="measuring.empty">
          {t('measuring.empty')}
        </p>
      ) : (
        <div className="border-t border-gray-200 pb-2 [&_[data-testid='measuring.runs.more']]:px-4">
          <Overview {...wayOn} testId="measuring.runs">
            <OverviewList<Item>
              items={items}
              getKey={(item) => item.id}
              Row={RunLine}
              label={t('measuring.newest')}
              limit={RUNS_SHOWN}
              framed={false}
              testId="measuring.runs.list"
            />
          </Overview>
        </div>
      )}
    </Card>
  );
}

function Measuring({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { runs, items, admin, dialog } = useMeasuring(org, false);
  const { page } = runs;
  const [asked, setAsked] = useState<Asked | null>(null);
  const [starts, setStarts] = useState<readonly Start[]>([]);
  // that a run began or is under way is said until the runs show its end; why none began stays
  const ended = new Set(page?.runs.filter((run) => !UNDER_WAY.has(run.state)).map((run) => run.id));
  const said = starts.filter((start) => start.id === null || !ended.has(start.id));
  // dropped for good: once newer runs push the ended one out of the page, it would be said again
  if (said.length < starts.length) setStarts(said);
  const close = () => setAsked(null);
  const done = () => {
    close();
    runs.reload();
  };
  const head = (
    <PageHead
      title={t('measuring.title')}
      info={
        <Info topic={t('measuring.title')} testId="measuring.info">
          {t('measuring.intro')}
        </Info>
      }
      tools={
        <Link className={BUTTON} to={repoPath(org)} data-testid="measuring.back">
          {t('measuring.back')}
        </Link>
      }
      testId="measuring.head"
    />
  );
  return (
    <Page head={head} testId="measuring">
      <Failure runs={runs} old={page !== null} />
      {page === null && runs.code === null && (
        <p className="text-sm text-gray-600" data-testid="measuring.loading">
          {t('measuring.loading')}
        </p>
      )}
      {page !== null && (
        <>
          <div className={page.nights.length > 0 ? BESIDE : 'min-w-0'}>
            <Repositories org={org} page={page} admin={admin} starts={said} onAsk={setAsked} />
            {page.nights.length > 0 && (
              <Nights nights={page.nights} more={page.moreNights} allTo={`${measuringPath(org)}/nights/all`} />
            )}
          </div>
          {page.givenUp.total > 0 && <GivenUpRows given={page.givenUp} allTo={`${measuringPath(org)}/given/all`} />}
          <Newest org={org} items={items} more={items.length > RUNS_SHOWN || page.next !== null} />
        </>
      )}
      {dialog}
      {asked !== null && (
        <Asking
          org={org}
          asked={asked}
          setting={page?.setting ?? null}
          renews={page?.renews ?? false}
          onStarted={setStarts}
          onSet={(setting) => {
            runs.showSetting(setting);
            done();
          }}
          onDone={done}
          onClose={close}
        />
      )}
    </Page>
  );
}

export function MeasuringScreen() {
  const { org } = useParams() as { readonly org: string };
  return <Measuring key={org} org={org} />;
}
