// The page of one automation rule (ADR-906 sections 8 and 10; work package WM-15a),
// `/o/:org/settings/automation/rules/:rule`, the one place of a rule: its name and description (a long one as its
// preview, the whole text on request: `Description`), what it applies to, its
// state, its trigger, its condition and its actions in words (`words.ts`), who saved it last - the person whose rights
// it acts with - and the first five of its runs (`RUNS_SHOWN`, as many as the task page shows, so the page stays within
// one screen height: calm page C2) on the tasks of one workgroup the reader reads, with the full list of those runs
// `/o/:org/settings/automation/rules/:rule/runs?workgroup=<wg>` (calm pages C3 and C4). A member reads. An
// admin of the organization renames the rule or changes its description and archives it; an archived rule is read
// only. The page writes no stored rule whole: switching a rule off and on follows with the version of a rule (#2277),
// and until the editor of WM-15c the agent tool changes what a rule does and switches it.
//
// Every read of the page is the hub's at this visit, all started at once side by side (`GET /v1/orgs/{org}/rules/{rule}`
// with the rule's name, the runs) and the names to the start - the topics', statuses', resolutions', members' and
// workgroups' it shows (`usePageNames`); a failed read is said with "Reload", a failed re-read above what the earlier
// read showed. A write is followed by a read of the rule, its names and its runs - the runs read before stay meanwhile -,
// and the actions - the name too - wait for the rule's read (`held`); an
// open dialog closes when the rule is held or no longer editable. An archive the hub confirmed holds also when that
// read fails: the rule is shown archived and offers no action.
import { useId, useMemo, useState } from 'react';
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
} from '../../../core/work/automation';
import { ActionGroup } from '../../calm/ActionGroup';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info, InfoRow } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { TaskKey } from '../../work/TaskName';
import { FACT_LABEL, FACT_VALUE, FACTS, PRIMARY } from '../task/look';
import { workgroupLabel } from '../tasks/FirstTask';
import { useOrgView } from '../tasks/hooks';
import { type ConfigPage, readView, useConfigPage } from '../work-config/hooks';
import { INPUT, type Notice, NoticeLine, NotOpen, SECTION, SECTION_TITLE } from '../work-config/parts';
import { usePageNames, useReadableWorkgroups, useRuleProfiles, useRuns } from './hooks';
import { automationPath, HandsOnFocus, NamesFailure, ProfileDialog, rulePath, runsPath, useHandOnFocus } from './parts';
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

/** The most characters of each sentence of a rule's condition the page shows at once, as for the description: a query of
 *  up to 50 clauses of up to 100 values each, a topic or a status by its name, can be more than 10,000 characters
 *  (`MAX_LEAVES`, `MAX_VALUES` of `agent_hub.tasks.query`; ADR-796 C2). */
export const CONDITION_PREVIEW_CHARS = DESCRIPTION_PREVIEW_CHARS;

/** The preview of one sentence of a condition: null when it has at most `CONDITION_PREVIEW_CHARS` characters, shown as
 *  it is; else its first characters, ended by "…". */
export function conditionPreview(line: string): string | null {
  const chars = [...line];
  return chars.length > CONDITION_PREVIEW_CHARS ? `${chars.slice(0, CONDITION_PREVIEW_CHARS).join('')}…` : null;
}

/** The sentences of a condition, one paragraph each (a handful: the actor's and the query's). */
function ConditionLines({ lines, testId }: { readonly lines: readonly string[]; readonly testId?: string }) {
  return (
    <>
      {lines.map((line, index) => (
        <p key={index} className="[overflow-wrap:anywhere]" data-testid={testId}>
          {line}
        </p>
      ))}
    </>
  );
}

/** A rule's condition: each sentence as it is, a long one as its preview, and then the whole condition closed until it is
 *  asked for (C2, C6; the pattern of `Description`). */
function Condition({ lines }: { readonly lines: readonly string[] }) {
  const { t } = useI18n();
  const previews = lines.map(conditionPreview);
  return (
    <>
      <ConditionLines
        lines={lines.map((line, index) => previews[index] ?? line)}
        testId="automation.rule.condition.line"
      />
      {previews.some((preview) => preview !== null) && (
        <Disclosure summary={t('automation.rule.condition-all')} testId="automation.rule.condition.more">
          <ConditionLines lines={lines} />
        </Disclosure>
      )}
    </>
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
  wg,
  wgs,
  onChoose,
  testId,
}: {
  readonly org: string;
  readonly wg: string;
  readonly wgs: readonly string[];
  readonly onChoose: (wg: string) => void;
  readonly testId: string;
}) {
  if (wgs.length < 2) return null;
  return <WorkgroupSelect org={org} wg={wg} wgs={wgs} onChoose={onChoose} testId={testId} />;
}

/** The choice itself: it hands the focus on when it goes - the reader reads one workgroup or none any more. */
function WorkgroupSelect({
  org,
  wg,
  wgs,
  onChoose,
  testId,
}: {
  readonly org: string;
  readonly wg: string;
  readonly wgs: readonly string[];
  readonly onChoose: (wg: string) => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const words = useRuleWords(org);
  const ref = useHandOnFocus<HTMLDivElement>();
  const id = useId();
  // a reader of workgroups has the organization's verified log: its state names them as the start page's composer does
  const name = (wg: string) => workgroupLabel(t, words.directory, state!, wg);
  return (
    <div ref={ref} className="flex min-w-0 flex-col gap-1 text-sm text-theme-text md:max-w-sm">
      <label htmlFor={id}>{t('automation.runs.workgroup')}</label>
      <PickerSelect
        id={id}
        className={INPUT}
        options={wgs.map((wg) => ({ value: wg, label: name(wg) }))}
        value={wg}
        onChange={onChoose}
        testId={testId}
      />
    </div>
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
function RuleFacts({ org, rule }: { readonly org: string; readonly rule: Rule }) {
  const { t } = useI18n();
  const words = useRuleWords(org);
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
        <Condition lines={conditions} />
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

/** The first five runs of the rule on the tasks of the chosen workgroup (`runs`, read by the page beside the rule and again
 *  after every write): the runs read before stay while they are read again, and a failed re-read is said above them. */
function RunsSection({
  org,
  rule,
  wg,
  wgs,
  choose,
  runs,
}: {
  readonly org: string;
  readonly rule: string;
  readonly wg: string | null;
  readonly wgs: readonly string[];
  readonly choose: (wg: string) => void;
  readonly runs: ReturnType<typeof useRuns>;
}) {
  const { t, locale } = useI18n();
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
        : // the link once the hub holds more than the page shows (`RUNS_SHOWN`, not the overview's ten)
          { total: runs.total, limit: RUNS_SHOWN, allTo: to };
  return (
    <section className={SECTION} aria-labelledby="automation-runs" data-testid="automation.runs">
      <InfoRow
        info={
          <Info topic={t('automation.runs.title')} testId="automation.runs.info">
            {t('automation.runs.intro')}
          </Info>
        }
      >
        <h2 id="automation-runs" className={SECTION_TITLE}>
          {t('automation.runs.title')}
        </h2>
      </InfoRow>
      {wg !== null && (
        <p className="text-sm text-theme-text-body" data-testid="automation.runs.scope">
          {t('automation.runs.scope')}
        </p>
      )}
      {wg === null ? (
        <p className="text-sm text-theme-text-body" data-testid="automation.runs.no-workgroup">
          {t('automation.runs.no-workgroup')}
        </p>
      ) : (
        <>
          <WorkgroupChoice org={org} wg={wg} wgs={wgs} onChoose={choose} testId="automation.runs.workgroup" />
          {runs.read.page === null ? (
            <ReadState
              read={runs.view}
              failed="automation.runs.failed"
              loading="automation.runs.loading"
              testId="automation.runs"
            />
          ) : (
            <>
              <StaleFailure
                read={runs.view}
                failed="automation.runs.stale"
                loading="automation.runs.loading"
                testId="automation.runs.stale"
              />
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
            </>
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
  // every read of the page starts at once, side by side, at every visit and after every write (06-web.md sections 12.1g
  // and 12.2a): the rule with its name, the names it shows, and the runs of the chosen workgroup
  const page: ConfigPage<Rule> = useConfigPage(org, RULE_KIND, (session) => readRule(session.tasks, org, rule));
  const readable = page.scope === 'readable';
  // the writes of the page: each reads the rule, its names and its runs again
  const [written, setWritten] = useState(0);
  const readAgain = () => {
    setWritten((count) => count + 1);
    page.reload();
  };
  const names = usePageNames(org, readable, written, 'rule');
  const chosen = useChosenWorkgroup(org);
  // only a reader of the organization's scope reads runs (invariant 16): another reader reads nothing
  const runsWg = readable ? chosen.wg : null;
  const runs = useRuns(org, rule, runsWg, RUNS_SHOWN, written);
  // an archive the hub confirmed - its answer to the archive - holds while the read after it has not shown it: an archive
  // is never undone, so a failed re-read never makes the last read rule editable again
  const [archived, setArchived] = useState<Rule | null>(null);
  const read = page.read.value;
  const value = useMemo<Rule | null>(() => {
    if (read === null || read.state === 'archived' || archived === null) return read;
    return archived;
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
    readAgain();
  };
  const notFound = page.read.status === 'error' && page.read.code === 'not_found' && value === null;
  // the name and description in the menu, the archive - it cannot be undone - in its destructive group (calm pages C13,
  // ADR-796: a destructive action never stands side by side with a harmless one); no switch: a switch sends the rule
  // whole, which without the version of a rule could undo another admin's save, so it follows with that version (#2277)
  const tools =
    editable && value !== null ? (
      // the actions go once the rule is archived or no longer editable: a focus in them is handed on (`HandsOnFocus`)
      <HandsOnFocus>
        <ActionGroup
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
      </HandsOnFocus>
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
      // read once the rule and the names it shows answered (the names may have failed: then said above the page)
      data={{
        'data-read': String(
          page.read.status === 'ready' && (names.read.status === 'ready' || names.read.status === 'error'),
        ),
      }}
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
          <NamesFailure read={names.read} reload={names.reload} />
          <NoticeLine notice={notice} testId="automation.rule.notice" settled={page.read.status !== 'loading'} />
          {profile?.kind === 'named' && profile.description !== null && <Description text={profile.description} />}
          {profile?.kind !== 'named' && (
            <p className="text-sm text-theme-text-body" data-testid="automation.rule.no-name">
              {t(profile?.kind === 'locked' ? 'automation.rule.locked-text' : 'automation.rule.unnamed-text')}
            </p>
          )}
          <RuleFacts org={org} rule={value} />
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
          <RunsSection org={org} rule={rule} wg={runsWg} wgs={chosen.wgs} choose={chosen.choose} runs={runs} />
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
            readAgain();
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
  // every read of the page starts at once, side by side (06-web.md section 12.2a): the rule with its name, the names of
  // the members and the workgroups and the key prefixes, and the runs of the chosen workgroup; each says its own failure
  // with "Reload" (the calm read state)
  const page: ConfigPage<Rule> = useConfigPage(org, RULE_KIND, (session) => readRule(session.tasks, org, rule));
  const readable = page.scope === 'readable';
  const names = usePageNames(org, readable, 0, 'runs');
  const value = page.read.value;
  const shown = useMemo(() => (value === null ? [] : [value]), [value]);
  const label = ruleLabel(t, useRuleProfiles(org, shown).get(rule));
  const chosen = useChosenWorkgroup(org);
  // a reader without the organization's scope - a support person of a released workgroup - reads no runs and is
  // offered no workgroup (invariant 16; ADR-906 section 8, 06-web.md 12.1g)
  const wg = readable ? chosen.wg : null;
  const { wgs, choose } = chosen;
  const runs = useRuns(org, rule, wg, 50);
  const runsPage = runs.read.page;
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
      ready={runsPage !== null}
      hasMore={runs.hasMore}
      loading={runs.loading}
      failed={runs.moreFailed !== null}
      onLoadMore={runs.loadMore}
      testId="automation.runs.page"
      intro={
        <>
          <span hidden data-testid="automation.runs.page.read" data-read={runs.read.status === 'ready'} />
          {/* the rule's read failed: said with "Reload" while its runs, read on their own, stay */}
          {page.read.status === 'error' &&
            (value === null ? (
              <ReadState
                read={readView(page)}
                failed="automation.rule.failed"
                loading="automation.rule.loading"
                testId="automation.runs.page.rule"
              />
            ) : (
              <StaleFailure
                read={readView(page)}
                failed="automation.rule.stale"
                loading="automation.rule.loading"
                testId="automation.runs.page.rule"
              />
            ))}
          <NamesFailure read={names.read} reload={names.reload} />
          {runsPage !== null && (
            <StaleFailure
              read={runs.view}
              failed="automation.runs.stale"
              loading="automation.runs.loading"
              testId="automation.runs.stale"
            />
          )}
          {wg !== null && (
            <WorkgroupChoice org={org} wg={wg} wgs={wgs} onChoose={choose} testId="automation.runs.page.workgroup" />
          )}
          {/* a failed further page: said above the runs read before, with "Reload" reading it again */}
          <StaleFailure
            read={{ answer: runsPage, error: runs.moreFailed, reload: runs.loadMore }}
            failed="automation.runs.more-failed"
            loading="automation.runs.loading"
            testId="automation.runs.more"
          />
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': 'automation.runs.item', 'data-run': item.id })}
      empty={
        page.scope === 'none' ? (
          <NotOpen testId="automation.runs.not-open" />
        ) : page.scope !== 'unknown' && wg === null ? (
          <p className="text-sm text-theme-text-body" data-testid="automation.runs.no-workgroup">
            {t('automation.runs.no-workgroup')}
          </p>
        ) : runsPage === null ? (
          // the first page is not read: "Loading" (also while the reader's scope is not known), or its failure with
          // "Reload", which hands the focus on to the heading when it goes
          <ReadState
            read={runs.view}
            failed="automation.runs.failed"
            loading="automation.runs.loading"
            testId="automation.runs"
          />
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
