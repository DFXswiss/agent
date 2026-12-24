// The page of one automation rule (ADR-906 sections 8 and 10; work package WM-15a),
// `/o/:org/settings/automation/rules/:rule`, the one place of a rule: its name and description (a long one as its
// preview, the whole text on request: `Description`), what it applies to, its
// state, its trigger, its condition and its actions in words (`words.ts`), who saved it last - the person whose rights
// it acts with - and the first ten of its runs on the tasks of one workgroup the reader reads, with the full list of
// those runs `/o/:org/settings/automation/rules/:rule/runs?workgroup=<wg>` (calm pages C3 and C4). A member reads. An
// admin of the organization renames the rule or changes its description, switches it off or on and archives it; an
// archived rule is read only. Changing what a rule does is left to the agent tool until the editor of WM-15c.
//
// Every read of the page is the hub's at this visit (`GET /v1/orgs/{org}/rules/{rule}`, the runs) and the names to the
// start. A write is followed by a read of the page, and the actions - the name too - wait for that read (`held`); an
// open dialog closes when the rule is held or no longer editable. An archive the hub confirmed - its answer, or the
// switch's read that found the rule archived - holds also when that read fails: the rule is shown archived and offers
// no action. A switch reads the rule right before its write and sends it whole with only the switch changed
// (`switchRule`).
import { useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { requestErrorCode } from '../../../core/requests/client';
import { selectTitle } from '../../../core/tasks/directory';
import {
  archiveRule,
  readRule,
  type Rule,
  RULE_KIND,
  RUNS_SHOWN,
  RUNS_TOTAL_MAX,
  type Run,
  switchRule,
} from '../../../core/work/automation';
import { ActionGroup } from '../../calm/ActionGroup';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { TaskKey } from '../../work/TaskName';
import { BUTTON, FACT_LABEL, FACT_VALUE, FACTS, PRIMARY } from '../task/look';
import { workgroupLabel } from '../tasks/FirstTask';
import { useOrgView } from '../tasks/hooks';
import { type ConfigPage, readView, useConfigPage } from '../work-config/hooks';
import { INPUT, type Notice, NoticeLine, NotOpen, SECTION, SECTION_TITLE } from '../work-config/parts';
import { useActionNames, useReadableWorkgroups, useRuleProfiles, useRuns } from './hooks';
import { automationPath, ProfileDialog, rulePath, runsPath } from './parts';
import { outcomeWord, ruleLabel, stateWord, useRuleWords } from './words';
import '../../../core/i18n/lazy/automation';

const LINK = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';

/** The most characters of the preview of a rule's description: up to three lines on a phone, however long and in however
 *  many lines the description is (up to `RULE_DESCRIPTION_MAX`; ADR-796 C2). */
export const DESCRIPTION_PREVIEW_CHARS = 160;

/**
 * The preview of a description (the pattern of `previewOf` of the conversation page): null when the description is one
 * line of at most `DESCRIPTION_PREVIEW_CHARS` characters, shown as it is; else its first characters on one line,
 * ended by "…", with the whole text on request.
 */
export function descriptionPreview(text: string): string | null {
  const line = text.replace(/\s+/g, ' ');
  const chars = [...line];
  if (chars.length > DESCRIPTION_PREVIEW_CHARS) return `${chars.slice(0, DESCRIPTION_PREVIEW_CHARS).join('')}…`;
  return line === text ? null : line;
}

/** A rule's description: one short line as it is, a longer one as its preview with the whole text closed until it is
 *  asked for (C2, C6). */
function Description({ text }: { readonly text: string }) {
  const { t } = useI18n();
  const preview = descriptionPreview(text);
  return (
    <div className="flex min-w-0 flex-col">
      <p className="text-sm text-theme-text-body [overflow-wrap:anywhere]" data-testid="automation.rule.description">
        {preview ?? text}
      </p>
      {preview !== null && (
        <Disclosure summary={t('automation.rule.description-all')} testId="automation.rule.description.more">
          <p className="whitespace-pre-line text-sm text-theme-text-body [overflow-wrap:anywhere]">{text}</p>
        </Disclosure>
      )}
    </div>
  );
}

/** The workgroup whose runs a page shows: the one of the address while the reader reads it, else the first. */
function useChosenWorkgroup(org: string): {
  readonly wg: string | null;
  readonly wgs: readonly string[];
  readonly choose: (wg: string) => void;
} {
  const wgs = useReadableWorkgroups(org);
  const [params, setParams] = useSearchParams();
  const asked = params.get('workgroup');
  const wg = asked !== null && wgs.includes(asked) ? asked : (wgs[0] ?? null);
  const choose = (next: string) =>
    setParams(
      (before) => {
        const after = new URLSearchParams(before);
        after.set('workgroup', next);
        return after;
      },
      { replace: true },
    );
  return { wg, wgs, choose };
}

/** The choice of the workgroup whose runs are shown (only with more than one). */
function WorkgroupChoice({
  org,
  readable,
  wg,
  wgs,
  onChoose,
  testId,
}: {
  readonly org: string;
  readonly readable: boolean;
  readonly wg: string;
  readonly wgs: readonly string[];
  readonly onChoose: (wg: string) => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const words = useRuleWords(org, readable);
  if (wgs.length < 2) return null;
  // a reader of workgroups has the organization's verified log: its state names them as the start page's composer does
  const name = (wg: string) => workgroupLabel(t, words.directory, state!, wg);
  return (
    <label className="flex min-w-0 flex-col gap-1 text-sm text-theme-text md:max-w-sm">
      {t('automation.runs.workgroup')}
      <select className={INPUT} value={wg} onChange={(event) => onChoose(event.target.value)} data-testid={testId}>
        {wgs.map((id) => (
          <option key={id} value={id}>
            {name(id)}
          </option>
        ))}
      </select>
    </label>
  );
}

/** One run: the task it ran on (its key and title where the store holds it), its outcome and its time. */
function RunRow({ item }: RowProps<Run & { readonly org: string }>) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const row = useStore((state) => state.tasks.tasks[item.task] ?? null, app.store);
  const title = useStore(
    useMemo(() => (row === null ? () => null : selectTitle(row.wg_id, row.task_id, row.title_event_id)), [row]),
    app.store,
  );
  const to = `/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.task)}`;
  return (
    <div
      className="flex min-w-0 flex-col gap-1 py-1"
      data-testid="automation.run"
      data-run={item.id}
      data-outcome={item.outcome}
    >
      <Link
        to={to}
        className="inline-flex min-h-11 min-w-0 flex-wrap items-center gap-x-1 self-start text-blue-800 underline [overflow-wrap:anywhere]"
        data-testid="automation.run.task"
      >
        {row !== null && <TaskKey row={row} />}
        {title !== null && title.status === 'verified' ? title.text : t('automation.run.task')}
      </Link>
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-theme-text-muted">
        <span data-testid="automation.run.outcome">{outcomeWord(t, item.outcome)}</span>
        {item.depth > 0 && (
          <span data-testid="automation.run.depth">{t('automation.run.depth', { depth: item.depth })}</span>
        )}
        <TimeLabel at={Date.parse(item.at)} testId="automation.run.at" />
      </span>
    </div>
  );
}

const runKey = (run: Run): string => run.id;

/** The confirmation of an archive: an archived rule runs no more and cannot be switched on again. */
function ArchiveDialog({
  label,
  onClose,
  onArchive,
}: {
  readonly label: string;
  readonly onClose: () => void;
  readonly onArchive: () => void;
}) {
  const { t } = useI18n();
  return (
    <Sheet title={t('automation.archive.title', { name: label })} testId="automation.archive" onClose={onClose}>
      <div className="flex min-w-0 flex-col gap-6">
        <p className="text-sm text-theme-text-body">{t('automation.archive.text')}</p>
        <DialogActions>
          <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="automation.archive.cancel">
            {t('automation.dialog.cancel')}
          </button>
          <button type="button" className={PRIMARY} onClick={onArchive} data-testid="automation.archive.confirm">
            {t('automation.archive.confirm')}
          </button>
        </DialogActions>
      </div>
    </Sheet>
  );
}

/** The facts of a rule in words. */
function RuleFacts({ org, rule, readable }: { readonly org: string; readonly rule: Rule; readonly readable: boolean }) {
  const { t } = useI18n();
  const words = useRuleWords(org, readable);
  const conditions = words.condition(rule.condition);
  return (
    <dl className={FACTS} data-testid="automation.rule.facts">
      <dt className={FACT_LABEL}>{t('automation.fact.scope')}</dt>
      <dd className={FACT_VALUE} data-testid="automation.rule.scope">
        {words.scope(rule)}
      </dd>
      <dt className={FACT_LABEL}>{t('automation.fact.state')}</dt>
      <dd className={FACT_VALUE} data-testid="automation.rule.state" data-state={rule.state}>
        {stateWord(t, rule.state)}
      </dd>
      <dt className={FACT_LABEL}>{t('automation.fact.trigger')}</dt>
      <dd className={FACT_VALUE} data-testid="automation.rule.trigger">
        {words.trigger(rule.trigger)}
      </dd>
      <dt className={FACT_LABEL}>{t('automation.fact.condition')}</dt>
      <dd className={FACT_VALUE} data-testid="automation.rule.condition">
        {conditions.map((line) => (
          <p key={line} className="[overflow-wrap:anywhere]">
            {line}
          </p>
        ))}
      </dd>
      <dt className={FACT_LABEL}>{t('automation.fact.actions')}</dt>
      <dd className={FACT_VALUE}>
        <ol className="flex list-decimal flex-col gap-1 pl-5" data-testid="automation.rule.actions">
          {rule.actions.map((action, index) => (
            <li key={index}>{words.action(action)}</li>
          ))}
        </ol>
      </dd>
      <dt className={FACT_LABEL}>{t('automation.fact.saved')}</dt>
      <dd className={FACT_VALUE} data-testid="automation.rule.saved">
        <span className="flex min-w-0 flex-wrap items-center gap-x-2">
          <span>{t('automation.rule.saved-by', { person: words.person(rule.savedBy), version: rule.version })}</span>
          <TimeLabel at={Date.parse(rule.savedAt)} testId="automation.rule.saved-at" />
        </span>
      </dd>
    </dl>
  );
}

/** The first ten runs of the rule on the tasks of the chosen workgroup. */
function RunsSection({
  org,
  rule,
  readable,
}: {
  readonly org: string;
  readonly rule: string;
  readonly readable: boolean;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  const chosen = useChosenWorkgroup(org);
  // only a reader of the organization's scope reads runs (invariant 16): another reader reads nothing
  const wg = readable ? chosen.wg : null;
  const { wgs, choose } = chosen;
  const runs = useRuns(org, rule, wg, RUNS_SHOWN);
  const items = useMemo(() => runs.runs.map((run) => ({ ...run, org })), [runs.runs, org]);
  // the way to the full list (C3): "Show all {n}" with the hub's total of the runs, "more than" its bound when the hub
  // counted past it, and the link without a number from a hub of before the total (#2407) - never a count of the page's
  const to = wg === null ? '' : runsPath(org, rule, wg);
  const wayOn =
    runs.total === null
      ? runs.hasMore
        ? { remainder: { label: t('automation.runs.all'), to } }
        : {}
      : runs.total > RUNS_TOTAL_MAX
        ? {
            remainder: {
              label: t('automation.runs.all-more', { count: formatNumber(RUNS_TOTAL_MAX, locale) }),
              to,
            },
          }
        : { total: runs.total, allTo: to };
  return (
    <section className={SECTION} aria-labelledby="automation-runs" data-testid="automation.runs">
      <h2 id="automation-runs" className={SECTION_TITLE}>
        {t('automation.runs.title')}
      </h2>
      <p className="text-sm text-theme-text-body">{t('automation.runs.intro')}</p>
      {wg === null ? (
        <p className="text-sm text-theme-text-body" data-testid="automation.runs.no-workgroup">
          {t('automation.runs.no-workgroup')}
        </p>
      ) : (
        <>
          <WorkgroupChoice
            org={org}
            readable={readable}
            wg={wg}
            wgs={wgs}
            onChoose={choose}
            testId="automation.runs.workgroup"
          />
          {runs.read.status === 'loading' ? (
            <p role="status" className="text-sm text-theme-text-body" data-testid="automation.runs.loading">
              {t('automation.runs.loading')}
            </p>
          ) : runs.read.status === 'error' ? (
            <div className="flex min-w-0 flex-col gap-2" role="alert" data-testid="automation.runs.failed">
              <p className="text-sm text-theme-danger-text">
                {t('automation.runs.failed', { reason: reason(runs.read.code) })}
              </p>
              <button type="button" className={BUTTON} onClick={runs.reload} data-testid="automation.runs.retry">
                {t('automation.retry')}
              </button>
            </div>
          ) : (
            <Overview {...wayOn} testId="automation.runs.overview">
              {items.length === 0 ? (
                <p className="text-sm text-theme-text-body" data-testid="automation.runs.empty">
                  {t('automation.runs.empty')}
                </p>
              ) : (
                <OverviewList
                  items={items}
                  getKey={runKey}
                  Row={RunRow}
                  label={t('automation.runs.title')}
                  testId="automation.runs.list"
                />
              )}
            </Overview>
          )}
        </>
      )}
    </section>
  );
}

/** The page's body for one rule (keyed by the organization and the rule, so its state starts afresh for another). */
function RuleBody({ org, rule }: { readonly org: string; readonly rule: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const page: ConfigPage<Rule> = useConfigPage(org, RULE_KIND, (session) => readRule(session.tasks, org, rule));
  const readable = page.scope === 'readable';
  useActionNames(org, readable);
  // an archive the hub confirmed - its answer to the archive, or the switch's read that found the rule archived - holds
  // while the read after it has not shown it: an archive is never undone, so a failed re-read never makes the last read
  // rule editable again (`seen`: the switch's read found it archived; the page keeps that state, not that read's rule)
  const [archived, setArchived] = useState<Rule | 'seen' | null>(null);
  const read = page.read.value;
  const value = useMemo<Rule | null>(() => {
    if (read === null || read.state === 'archived' || archived === null) return read;
    return archived === 'seen' ? { ...read, state: 'archived' } : archived;
  }, [read, archived]);
  const shown = useMemo(() => (value === null ? [] : [value]), [value]);
  const profile = useRuleProfiles(org, shown).get(rule);
  const label = ruleLabel(t, profile);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [dialog, setDialog] = useState<'profile' | 'archive' | null>(null);
  const [acting, setActing] = useState(false);
  // a write is on its way or its re-read has not answered: the rule shown is the old read
  const held = acting || page.read.status === 'loading';
  // an admin changes a rule that is read and not archived; a dialog is open only while it is so and nothing is held
  const editable = page.admin && readable && value !== null && value.state !== 'archived';
  const open = editable && !held;
  if (!open && dialog !== null) setDialog(null);
  const say = (tone: Notice['tone'], text: string, focus = false) =>
    setNotice((before) => ({ tone, text, focus, seq: (before?.seq ?? 0) + 1 }));
  const switchTo = async (enabled: boolean) => {
    setActing(true);
    try {
      const done = await switchRule(app.tasks, org, rule, enabled);
      if (done === 'archived') {
        setArchived((before) => before ?? 'seen');
        say('failed', t('automation.switch.archived'), true);
      } else if (done === 'former-member') say('failed', t('automation.switch.former-member'), true);
      else if (done === 'already')
        say('done', t(enabled ? 'automation.switch.already-on' : 'automation.switch.already-off'), true);
      else say('done', t(enabled ? 'automation.switch.on-done' : 'automation.switch.off-done', { name: label }), true);
    } catch (error) {
      say('failed', t('automation.switch.failed', { reason: reason(requestErrorCode(error)) }), true);
    }
    setActing(false);
    page.reload();
  };
  const archive = async () => {
    setDialog(null);
    setActing(true);
    try {
      setArchived(await archiveRule(app.tasks, org, rule));
      say('done', t('automation.archive.done', { name: label }), true);
    } catch (error) {
      say('failed', t('automation.archive.failed', { reason: reason(requestErrorCode(error)) }), true);
    }
    setActing(false);
    page.reload();
  };
  const notFound = page.read.status === 'error' && page.read.code === 'not_found' && value === null;
  // the switch beside the menu, the name and description in it, the archive - it cannot be undone - in its destructive
  // group (calm pages C13, ADR-796: a destructive action never stands side by side with a harmless one)
  const tools =
    editable && value !== null ? (
      <ActionGroup
        primary={{
          id: 'switch',
          label: t(value.state === 'enabled' ? 'automation.rule.switch-off' : 'automation.rule.switch-on'),
          disabled: held,
          onSelect: () => void switchTo(value.state !== 'enabled'),
          testId: 'automation.rule.switch',
        }}
        more={[
          {
            id: 'rename',
            label: t('automation.rule.rename'),
            disabled: held,
            onSelect: () => setDialog('profile'),
            testId: 'automation.rule.rename',
          },
        ]}
        destructive={[
          {
            id: 'archive',
            label: t('automation.rule.archive'),
            disabled: held,
            onSelect: () => setDialog('archive'),
            testId: 'automation.rule.archive',
          },
        ]}
        label={t('automation.rule.more')}
        testId="automation.rule.tools"
        // on a phone the head's actions stand at the page's left edge: the menu opens from their start there
        flipStart
      />
    ) : undefined;
  return (
    <Page
      head={
        <PageHead
          title={value === null ? t('automation.rule.title') : label}
          tools={tools}
          testId="automation.rule.head"
        />
      }
      testId="automation.rule.page"
      data={{ 'data-read': String(page.read.status === 'ready') }}
    >
      <Link to={automationPath(org)} className={LINK} data-testid="automation.rule.back">
        {t('automation.rule.back')}
      </Link>
      {page.scope === 'none' ? (
        <NotOpen testId="automation.rule.not-open" />
      ) : notFound ? (
        <p className="text-sm text-theme-text-body" data-testid="automation.rule.unknown">
          {t('automation.rule.unknown')}
        </p>
      ) : value === null ? (
        <ReadState
          read={readView(page)}
          failed="automation.rule.failed"
          loading="automation.rule.loading"
          testId="automation.rule.read"
        />
      ) : (
        <>
          <StaleFailure
            read={readView(page)}
            failed="automation.rule.stale"
            loading="automation.rule.loading"
            testId="automation.rule.stale"
          />
          <NoticeLine notice={notice} testId="automation.rule.notice" settled={page.read.status !== 'loading'} />
          {profile?.kind === 'named' && profile.description !== null && <Description text={profile.description} />}
          {profile?.kind !== 'named' && (
            <p className="text-sm text-theme-text-body" data-testid="automation.rule.no-name">
              {t(profile?.kind === 'locked' ? 'automation.rule.locked-text' : 'automation.rule.unnamed-text')}
            </p>
          )}
          <RuleFacts org={org} rule={value} readable={readable} />
          {value.state === 'archived' && (
            <p className="text-sm text-theme-text-body" data-testid="automation.rule.archived">
              {t('automation.rule.archived-text')}
            </p>
          )}
          {page.admin && value.state !== 'archived' && (
            <p className="text-sm text-theme-text-body" data-testid="automation.rule.edit-later">
              {t('automation.rule.edit-later')}
            </p>
          )}
          <RunsSection org={org} rule={rule} readable={readable} />
        </>
      )}
      {open && dialog === 'profile' && (
        <ProfileDialog
          org={org}
          rule={rule}
          profile={profile}
          onClose={() => setDialog(null)}
          onSaved={(name) => {
            setDialog(null);
            say('done', t('automation.profile.saved', { name }));
            page.reload();
          }}
        />
      )}
      {open && dialog === 'archive' && (
        <ArchiveDialog label={label} onClose={() => setDialog(null)} onArchive={() => void archive()} />
      )}
    </Page>
  );
}

/** The page of a rule `/o/:org/settings/automation/rules/:rule` (module comment). */
export function RuleScreen() {
  const { org, rule } = useParams() as { readonly org: string; readonly rule: string };
  return <RuleBody key={`${org} ${rule}`} org={org} rule={rule} />;
}

/** The full list of a rule's runs on the tasks of one workgroup, page by page. */
function RunsBody({ org, rule }: { readonly org: string; readonly rule: string }) {
  const { t } = useI18n();
  const reason = useReason();
  const page: ConfigPage<Rule> = useConfigPage(org, RULE_KIND, (session) => readRule(session.tasks, org, rule));
  const readable = page.scope === 'readable';
  const value = page.read.value;
  const shown = useMemo(() => (value === null ? [] : [value]), [value]);
  const label = ruleLabel(t, useRuleProfiles(org, shown).get(rule));
  const chosen = useChosenWorkgroup(org);
  // a reader without the organization's scope - a support person of a released workgroup - reads no runs and is
  // offered no workgroup (invariant 16; ADR-906 section 8, 06-web.md 12.1g)
  const wg = readable ? chosen.wg : null;
  const { wgs, choose } = chosen;
  const runs = useRuns(org, rule, wg, 50);
  const items = useMemo(() => runs.runs.map((run) => ({ ...run, org })), [runs.runs, org]);
  const sorts = useMemo<readonly SortDef<Run & { readonly org: string }>[]>(
    () => [{ id: 'newest', label: t('automation.sort.newest'), compare: () => 0 }],
    [t],
  );
  return (
    <FullListPage<Run & { readonly org: string }>
      title={value === null ? t('automation.runs.all-title') : t('automation.runs.all-of', { name: label })}
      back={{ to: rulePath(org, rule), label: t('automation.runs.back') }}
      listId="work.rule-runs"
      items={items}
      getKey={runKey}
      Row={RunRow}
      text={(item) => outcomeWord(t, item.outcome)}
      searchLabel={t('automation.runs.search')}
      searchPlaceholder={t('automation.runs.search')}
      sorts={sorts}
      ready={runs.read.status === 'ready'}
      hasMore={runs.hasMore}
      loading={runs.loading}
      onLoadMore={runs.loadMore}
      testId="automation.runs.page"
      intro={
        <>
          <span hidden data-testid="automation.runs.page.read" data-read={runs.read.status === 'ready'} />
          {wg !== null && (
            <WorkgroupChoice
              org={org}
              readable={readable}
              wg={wg}
              wgs={wgs}
              onChoose={choose}
              testId="automation.runs.page.workgroup"
            />
          )}
          {runs.moreFailed !== null && (
            <p className="text-sm text-theme-danger-text" role="alert" data-testid="automation.runs.more-failed">
              {t('automation.runs.more-failed', { reason: reason(runs.moreFailed) })}
            </p>
          )}
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': 'automation.runs.item', 'data-run': item.id })}
      empty={
        page.scope === 'none' ? (
          <NotOpen testId="automation.runs.not-open" />
        ) : page.scope === 'unknown' ? (
          <p role="status" className="text-sm text-theme-text-body" data-testid="automation.runs.loading">
            {t('automation.runs.loading')}
          </p>
        ) : wg === null ? (
          <p className="text-sm text-theme-text-body" data-testid="automation.runs.no-workgroup">
            {t('automation.runs.no-workgroup')}
          </p>
        ) : runs.read.status === 'error' ? (
          <div className="flex min-w-0 flex-col gap-2" role="alert" data-testid="automation.runs.failed">
            <p className="text-sm text-theme-danger-text">
              {t('automation.runs.failed', { reason: reason(runs.read.code) })}
            </p>
            <button type="button" className={BUTTON} onClick={runs.reload} data-testid="automation.runs.retry">
              {t('automation.retry')}
            </button>
          </div>
        ) : runs.read.status === 'loading' ? (
          <p role="status" className="text-sm text-theme-text-body" data-testid="automation.runs.loading">
            {t('automation.runs.loading')}
          </p>
        ) : (
          <p className="text-sm text-theme-text-body" data-testid="automation.runs.empty">
            {t('automation.runs.empty')}
          </p>
        )
      }
    />
  );
}

/** The full list of a rule's runs `/o/:org/settings/automation/rules/:rule/runs` (module comment). */
export function RuleRunsScreen() {
  const { org, rule } = useParams() as { readonly org: string; readonly rule: string };
  return <RunsBody key={`${org} ${rule}`} org={org} rule={rule} />;
}
