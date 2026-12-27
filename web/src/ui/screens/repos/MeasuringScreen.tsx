// The measuring runs of an organization (ADR-2852): `/o/:org/repos/measuring`, a full-list sub-page of the repository
// overview. Above the list the repositories a run can be started for and the setting of the runs, below it every run,
// the newest first, with its state, the counts of its VMs and values and its pull request, all as the hub has them
// (rule E-58). An administrator of the organization starts one or all, stops a run and changes the setting; everyone
// else reads. The way of the agent tool: `agent-platform measure`.
import '../../../core/i18n/lazy/measuring';
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  FREE_PERCENT,
  FREE_PERCENT_MAX,
  type Measured,
  nameOf,
  type Run,
  type RunPage,
  type RunState,
  saveSetting,
  type Setting,
  type Start,
  startRuns,
  stopRun,
  taskIn,
  UNDER_WAY,
} from '../../../core/measuring/runs';
import { Card } from '../../calm/Card';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { ActionDialog, BUTTON, FIELD, LABEL, PRIMARY } from '../members/ActionDialog';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { repoPath } from './parts';
import { type Runs, useRuns } from './useRuns';

const TONE: Readonly<Record<RunState, Tone>> = {
  listing: 'busy',
  measuring: 'busy',
  entering: 'busy',
  publishing: 'busy',
  done: 'good',
  failed: 'bad',
  stopped: 'neutral',
};
/** The reasons of a run and of a start with a sentence of their own; another one is named as it is. */
const RUN_REASONS: ReadonlySet<string> = new Set([
  'nothing_measured',
  'lists_empty',
  'not_measured',
  'lists_not_read',
  'lists_moved',
  'nothing_changed',
]);
const START_REASONS: ReadonlySet<string> = new Set(['no_task', 'not_read']);

/** The open dialog: the start of a repository (null: every one), the stop of a run, or the setting. */
type Asked =
  | { readonly kind: 'start'; readonly repo: string | null }
  | { readonly kind: 'stop'; readonly run: Run }
  | { readonly kind: 'setting' };
type Item = Run & {
  readonly by: string | undefined;
  readonly stopper: string | undefined;
  /** Opens the stop of this run, null for a reader who may not or a run that ended. */
  readonly onStop: (() => void) | null;
};

const taskPath = (org: string, task: string): string => `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;

function Facts({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const time = (key: string, at: string) => (
    <span className="inline-flex items-center gap-x-1">
      {t(key)} <TimeLabel at={Date.parse(at)} />
    </span>
  );
  const start = item.night !== null ? t('measuring.run.night') : t('measuring.run.hand');
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
      <span>{item.by === undefined ? start : t('measuring.run.hand.by', { name: item.by })}</span>
      {time('measuring.run.started', item.createdAt)}
      {item.endedAt !== null && time('measuring.run.ended', item.endedAt)}
      <span title={item.head}>{t('measuring.run.head', { head: item.head.slice(0, 8) })}</span>
      {item.stopper !== undefined && <span>{t('measuring.run.stopped.by', { name: item.stopper })}</span>}
    </div>
  );
}

function Counts({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const texts = (counts: Readonly<Record<string, number>>) =>
    Object.fromEntries(Object.entries(counts).map(([name, value]) => [name, String(value)]));
  const vms = Object.values(item.vms).some((value) => value > 0);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
      {vms && <span data-testid="measuring.run.vms">{t('measuring.run.vms', texts(item.vms))}</span>}
      {item.rows.total > 0 && <span data-testid="measuring.run.rows">{t('measuring.run.rows', texts(item.rows))}</span>}
    </div>
  );
}

function RunLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const pull = item.number === null ? null : t('measuring.run.pull', { number: String(item.number) });
  return (
    <div className="flex min-w-0 flex-col gap-1 py-2" data-testid="measuring.run" data-state={item.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <StateLabel label={t(`measuring.state.${item.state}`)} tone={TONE[item.state]} code={item.state} />
        {pull !== null &&
          (item.repo === null ? (
            <span className="text-sm">{pull}</span>
          ) : (
            <a
              className="text-sm text-blue-800 underline"
              href={`https://github.com/${item.repo}/pull/${item.number}`}
              target="_blank"
              rel="noreferrer"
              data-testid="measuring.run.pull"
            >
              {pull}
            </a>
          ))}
        {item.onStop !== null && (
          <button
            type="button"
            className="min-h-11 text-sm text-blue-800 underline"
            onClick={item.onStop}
            // every row has this button: its name says which run it stops
            aria-label={t('measuring.stop.named', { repo: nameOf(item) })}
            data-testid="measuring.run.stop"
          >
            {t('measuring.stop')}
          </button>
        )}
      </div>
      {item.reason !== null && (
        <p className="text-sm text-gray-900" data-testid="measuring.run.reason" data-code={item.reason}>
          {RUN_REASONS.has(item.reason)
            ? t(`measuring.reason.${item.reason}`)
            : t('measuring.reason.other', { reason: item.reason })}
        </p>
      )}
      <Counts item={item} />
      <Facts item={item} />
    </div>
  );
}

/** What the last start gave, one sentence per repository. */
function Outcome({ starts }: { readonly starts: readonly Start[] }) {
  const { t } = useI18n();
  const said = (start: Start) => {
    const repo = nameOf(start);
    if (start.id !== null) return t(start.joined ? 'measuring.start.joined' : 'measuring.start.began', { repo });
    const reason = start.reason ?? '';
    return START_REASONS.has(reason)
      ? t(`measuring.start.reason.${reason}`, { repo })
      : t('measuring.start.reason.other', { repo, reason });
  };
  return (
    <div role="status" className="flex flex-col gap-1 text-sm text-gray-900" data-testid="measuring.outcome">
      {starts.map((start) => (
        <p key={nameOf(start)}>{said(start)}</p>
      ))}
    </div>
  );
}

function SettingLine({ org, setting }: { readonly org: string; readonly setting: Setting | null }) {
  const { t } = useI18n();
  if (setting === null)
    return (
      <p className="text-sm text-gray-900" data-testid="measuring.setting.none">
        {t('measuring.setting.none')}
      </p>
    );
  return (
    <p className="flex flex-wrap gap-x-4 text-sm text-gray-700" data-testid="measuring.setting">
      <Link className="text-blue-800 underline" to={taskPath(org, setting.taskId)}>
        {t('measuring.setting.task')}
      </Link>
      <span>{t('measuring.setting.free', { percent: String(setting.freePercent) })}</span>
    </p>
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
          <ul className="flex min-w-0 flex-col gap-2">{page.repositories.map(line)}</ul>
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

interface DialogProps {
  readonly org: string;
  readonly onClose: () => void;
  readonly onDone: () => void;
}

function SettingDialog({ org, setting, onClose, onDone }: DialogProps & { readonly setting: Setting | null }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const [task, setTask] = useState(setting?.taskId ?? '');
  const [free, setFree] = useState(String(setting?.freePercent ?? FREE_PERCENT));
  const taskId = taskIn(task);
  const freePercent = /^\d{1,2}$/.test(free.trim()) ? Number(free) : null;
  const ready = taskId !== null && freePercent !== null && freePercent <= FREE_PERCENT_MAX;
  return (
    <ActionDialog
      title={t('measuring.setting.title')}
      info={
        <Info topic={t('measuring.setting.title')} testId="measuring.setting.info">
          {t('measuring.setting.hint')}
        </Info>
      }
      testId="measuring.setting.dialog"
      confirmLabel={t('measuring.setting.save')}
      ready={ready}
      run={() => (ready ? saveSetting(app.tasks, org, { taskId, freePercent }) : Promise.resolve())}
      onDone={onDone}
      onClose={onClose}
    >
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
    </ActionDialog>
  );
}

/** The dialog that is open: each change is confirmed once. */
function Asking(
  props: DialogProps & { asked: Asked; setting: Setting | null; onStarted: (starts: readonly Start[]) => void },
) {
  const { org, asked, setting, onStarted, onDone, onClose } = props;
  const { t } = useI18n();
  const { app } = useAppEnv();
  if (asked.kind === 'setting') return <SettingDialog org={org} setting={setting} onDone={onDone} onClose={onClose} />;
  if (asked.kind === 'stop')
    return (
      <ActionDialog
        title={t('measuring.stop.title', { repo: nameOf(asked.run) })}
        testId="measuring.stop.dialog"
        confirmLabel={t('measuring.stop')}
        danger
        run={() => stopRun(app.tasks, org, asked.run.id)}
        onDone={onDone}
        onClose={onClose}
      >
        <p className="text-sm text-gray-700">{t('measuring.stop.text')}</p>
      </ActionDialog>
    );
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

/** The failed read of the newest page, with the runs of the read before below it when there are some. */
function Failure({ runs, old }: { readonly runs: Runs; readonly old: boolean }) {
  const { t, error } = useI18n();
  if (runs.code === null) return null;
  return (
    <div
      role="alert"
      className="flex flex-col items-start gap-2 text-sm text-red-800"
      data-testid="measuring.failed"
      data-code={runs.code}
    >
      <p>{t(old ? 'measuring.old' : 'measuring.failed', { error: error(runs.code).title })}</p>
      <button type="button" className={BUTTON} onClick={runs.reload} data-testid="measuring.retry">
        {t('measuring.retry')}
      </button>
    </div>
  );
}

function Measuring({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  const runs = useRuns(org);
  const { page } = runs;
  const [asked, setAsked] = useState<Asked | null>(null);
  const [starts, setStarts] = useState<readonly Start[]>([]);
  const items = useMemo<Item[]>(
    () =>
      (page?.runs ?? []).map((run) => ({
        ...run,
        by: knownPersonName(t, directory, run.startedBy),
        stopper: knownPersonName(t, directory, run.stoppedBy),
        // the hub is writing the pull request of a run that publishes: a stop could come too late for it
        onStop:
          admin && UNDER_WAY.has(run.state) && run.state !== 'publishing'
            ? () => setAsked({ kind: 'stop', run })
            : null,
      })),
    [page, directory, admin, t],
  );
  const close = () => setAsked(null);
  const done = () => {
    close();
    runs.reload();
  };
  return (
    <>
      <FullListPage<Item>
        title={t('measuring.title')}
        info={
          <Info topic={t('measuring.title')} testId="measuring.info">
            {t('measuring.intro')}
          </Info>
        }
        back={{ to: repoPath(org), label: t('measuring.back') }}
        listId="repos.measuring"
        items={items}
        getKey={(item) => item.id}
        Row={RunLine}
        ready={page !== null}
        hasMore={page !== null && page.next !== null}
        loading={runs.more === 'reading'}
        failed={runs.more === 'failed'}
        onLoadMore={runs.loadMore}
        byScroll
        intro={
          page !== null && (
            <div className="flex min-w-0 flex-col gap-4">
              <Failure runs={runs} old />
              <Repositories org={org} page={page} admin={admin} starts={starts} onAsk={setAsked} />
            </div>
          )
        }
        empty={
          page === null && runs.code !== null ? (
            <Failure runs={runs} old={false} />
          ) : (
            <p className="text-sm text-gray-600" data-testid="measuring.empty">
              {t(page === null ? 'measuring.loading' : 'measuring.empty')}
            </p>
          )
        }
        testId="measuring"
      />
      {asked !== null && (
        <Asking
          org={org}
          asked={asked}
          setting={page?.setting ?? null}
          onStarted={setStarts}
          onDone={done}
          onClose={close}
        />
      )}
    </>
  );
}

export function MeasuringScreen() {
  const { org } = useParams() as { readonly org: string };
  return <Measuring key={org} org={org} />;
}
