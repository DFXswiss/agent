// When the hub merges a finished pull request (ADR-1153, amendment of 2026-12-26): the organization's setting per
// repository and base as the hub answers it (`GET /v1/orgs/{org}/merge-rules`, read with every visit and after every
// save, never kept). A repository and base without a rule merge after both reviews; that default is a rule an admin can
// store as well, so nothing is removed here. Two calm pages (06-web.md section 12.3c):
//
// - `/o/:org/settings/merge-rules`, the landing page: the first ten rules, read as these ten alone (C3), "Show all {n}"
//   and, for an admin, "Set a rule", both to the full list. Below them the organization's release branches
//   (`ReleaseBranches.tsx`, ADR-3800).
// - `/o/:org/settings/merge-rules/all`, the full list (C4) with search and order and, for an admin, the form that adds
//   to it: one rule at a time (`PUT`), which counts with the hub's next decision. The form shows the stored values of the
//   chosen repository and base, so it stands where every rule is read.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import '../../../core/i18n/lazy/repos';
import {
  loadMergeRules,
  type MergeAfter,
  mergeAfterOf,
  type MergeRule,
  type MergeRules,
  type Pulls,
  PULLS,
  saveMergeRule,
  type StoredRule,
} from '../../../core/repos/mergeRules';
import { requestErrorCode } from '../../../core/requests/client';
import { Card, CARD_BODY, CARD_FORM, FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { useOrgView } from '../tasks/hooks';
import { ReleaseBranchesCard } from './ReleaseBranches';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly value: MergeRules }
  | { readonly status: 'error'; readonly code: string };

/** The base a new rule starts with, the branch pull requests are opened against. */
const BASE = 'develop';

const rulesPath = (org: string): string => `/o/${encodeURIComponent(org)}/settings/merge-rules`;

/** The organization's rules, or the first `limit` of them (read when the page opens, again with `reload`). */
function useRules(
  org: string,
  limit?: number,
): Read & { readonly reload: () => void; readonly put: (value: MergeRules) => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: Read } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadMergeRules(app.tasks, org, limit).then(
      (value) => live && setRead({ org, value: { status: 'ready', value } }),
      (error: unknown) => live && setRead({ org, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, limit, round]);
  const reload = useCallback(() => {
    setRead(null);
    setRound((n) => n + 1);
  }, []);
  // the answer of a save is the setting as the hub stored it
  const put = useCallback((value: MergeRules) => setRead({ org, value: { status: 'ready', value } }), [org]);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload, put };
}

/** What a rule says beside its repository and base. */
type Choice = Pick<
  MergeRule,
  'mergeAfter' | 'pulls' | 'repairIgnores' | 'verifiedRows' | 'databaseNotice' | 'mergeResult'
>;

/** A repository and base without a rule. */
const DEFAULT: Choice = {
  mergeAfter: 'both',
  pulls: 'all',
  repairIgnores: false,
  verifiedRows: false,
  databaseNotice: false,
  mergeResult: false,
};

const ignoresText = (rule: Choice) => `repos.rules.ignores.${rule.repairIgnores ? 'on' : 'off'}` as const;
const rowsText = (rule: Choice) => `repos.rules.rows.${rule.verifiedRows ? 'on' : 'off'}` as const;
const noticeText = (rule: Choice) => `repos.rules.notice.${rule.databaseNotice ? 'on' : 'off'}` as const;
const resultText = (rule: Choice) => `repos.rules.result.${rule.mergeResult ? 'on' : 'off'}` as const;

const ruleKey = (rule: StoredRule): string => `${rule.repo} ${rule.base}`;

/** Loading, or the failed read with "Reload". */
function Status({ read }: { readonly read: Exclude<Read, { status: 'ready' }> & { readonly reload: () => void } }) {
  const { t } = useI18n();
  const reason = useReason();
  if (read.status === 'loading')
    return (
      <p className="text-sm text-gray-600" data-testid="merge-rules.loading">
        {t('repos.setting.loading')}
      </p>
    );
  return (
    <div className="flex flex-col items-start gap-2">
      <p className="text-sm text-red-800" role="alert" data-testid="merge-rules.load-failed" data-code={read.code}>
        {t('repos.setting.load-failed', { error: reason(read.code) })}
      </p>
      <button type="button" className={BUTTON} onClick={read.reload} data-testid="merge-rules.reload">
        {t('repos.setting.reload')}
      </button>
    </div>
  );
}

/** The first rules in the card table, with "Show all {n}" to the full list. */
function FirstRules({ org, value }: { readonly org: string; readonly value: MergeRules }) {
  const { t } = useI18n();
  const columns: readonly Column<StoredRule>[] = [
    { id: 'repo', header: t('repos.rules.repo'), kind: 'title', cell: (rule) => rule.repo },
    { id: 'base', header: t('repos.rules.base'), cell: (rule) => rule.base },
    {
      id: 'merge',
      header: t('repos.rules.merge'),
      kind: 'status',
      cell: (rule) => t(`repos.rules.merge.${rule.mergeAfter}`),
    },
    { id: 'pulls', header: t('repos.rules.pulls'), cell: (rule) => t(`repos.rules.pulls.${rule.pulls}`) },
    { id: 'ignores', header: t('repos.rules.ignores'), cell: (rule) => t(ignoresText(rule)) },
    { id: 'rows', header: t('repos.rules.rows'), cell: (rule) => t(rowsText(rule)) },
    { id: 'notice', header: t('repos.rules.notice'), cell: (rule) => t(noticeText(rule)) },
    { id: 'result', header: t('repos.rules.result'), cell: (rule) => t(resultText(rule)) },
    {
      id: 'set-at',
      header: t('repos.setting.stored'),
      kind: 'time',
      cell: (rule) => <TimeLabel at={Date.parse(rule.setAt)} testId="merge-rules.set-at" />,
    },
  ];
  return (
    <Overview total={value.total} allTo={`${rulesPath(org)}/all`} testId="merge-rules.overview">
      <ResponsiveTable
        card
        label={t('repos.rules.list')}
        title={t('repos.rules.list')}
        count={value.total}
        columns={columns}
        rows={value.rules}
        getKey={ruleKey}
        empty={t('repos.rules.none')}
        testId="merge-rules.table"
      />
    </Overview>
  );
}

const GRID =
  'md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_minmax(0,3fr)_minmax(0,2fr)_minmax(0,2fr)_minmax(0,2fr)_minmax(0,2fr)_minmax(0,2fr)_minmax(0,2fr)]';

/** The column names of the full list, from `md`. */
function RuleHead() {
  const { t } = useI18n();
  return (
    <div
      className={`hidden min-w-0 gap-4 border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 md:grid ${GRID}`}
      data-testid="merge-rules.head-row"
    >
      <span>{t('repos.rules.repo')}</span>
      <span>{t('repos.rules.base')}</span>
      <span>{t('repos.rules.merge')}</span>
      <span>{t('repos.rules.pulls')}</span>
      <span>{t('repos.rules.ignores')}</span>
      <span>{t('repos.rules.rows')}</span>
      <span>{t('repos.rules.notice')}</span>
      <span>{t('repos.rules.result')}</span>
      <span>{t('repos.setting.stored')}</span>
    </div>
  );
}

/** One rule of the full list. */
function RuleRow({ item }: RowProps<StoredRule>) {
  const { t } = useI18n();
  return (
    <div
      className={`grid min-w-0 grid-cols-1 gap-x-4 gap-y-1 text-sm text-gray-700 md:items-center ${GRID}`}
      data-testid="merge-rules.row"
    >
      <span className="min-w-0 font-medium text-gray-900 [overflow-wrap:anywhere]">{item.repo}</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.base}</span>
      <span>{t(`repos.rules.merge.${item.mergeAfter}`)}</span>
      <span>{t(`repos.rules.pulls.${item.pulls}`)}</span>
      <span>{t(ignoresText(item))}</span>
      <span>{t(rowsText(item))}</span>
      <span>{t(noticeText(item))}</span>
      <span>{t(resultText(item))}</span>
      <span>
        <TimeLabel at={Date.parse(item.setAt)} testId="merge-rules.set-at" />
      </span>
    </div>
  );
}

interface FormProps {
  readonly org: string;
  readonly value: MergeRules;
  readonly put: (value: MergeRules) => void;
}

/** The form of one rule: the repository and the base choose the rule, whose stored values stand in the choices
 *  until the admin changes them. */
function RuleForm({ org, value, put }: FormProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  // the page shows the form only with a repository to choose
  const [repo, setRepo] = useState(value.repos[0]!);
  const [base, setBase] = useState(BASE);
  // the choices of the admin; null: as stored for this repository and base
  const [choice, setChoice] = useState<Choice | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const stored = value.rules.find((rule) => rule.repo === repo && rule.base === base);
  const { mergeAfter, pulls, repairIgnores, verifiedRows, databaseNotice, mergeResult } = choice ?? stored ?? DEFAULT;
  const target = (change: () => void) => {
    change();
    setChoice(null);
    setSaved(false);
  };
  const choose = (change: Partial<Choice>) => {
    const next = { mergeAfter, pulls, repairIgnores, verifiedRows, databaseNotice, mergeResult, ...change };
    // both reviews and the release gate hold for every pull request
    setChoice(next.mergeAfter === 'review1' ? next : { ...next, pulls: 'all' });
    setSaved(false);
  };
  const save = async () => {
    setBusy(true);
    setFailed(null);
    setSaved(false);
    try {
      const rule = { repo, base, mergeAfter, pulls, repairIgnores, verifiedRows, databaseNotice, mergeResult };
      put(await saveMergeRule(app.tasks, org, rule));
      setChoice(null);
      setSaved(true);
    } catch (error) {
      setFailed(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className={CARD_FORM}
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="merge-rules.form"
    >
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-repo`}>{t('repos.rules.repo')}</label>
        <PickerSelect
          id={`${id}-repo`}
          className={FORM_FIELD}
          options={value.repos.map((name) => ({ value: name, label: name }))}
          value={repo}
          disabled={busy}
          onChange={(next) => target(() => setRepo(next))}
          testId="merge-rules.repo"
        />
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-base`}>{t('repos.rules.base')}</label>
        <input
          id={`${id}-base`}
          className={FORM_FIELD}
          value={base}
          required
          maxLength={255}
          disabled={busy}
          onChange={(event) => target(() => setBase(event.target.value))}
          data-testid="merge-rules.base"
        />
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-merge`}>{t('repos.rules.merge')}</label>
        <select
          id={`${id}-merge`}
          className={FORM_FIELD}
          value={mergeAfter}
          disabled={busy}
          onChange={(event) => choose({ mergeAfter: event.target.value as MergeAfter })}
          data-testid="merge-rules.merge"
        >
          {mergeAfterOf(base).map((item) => (
            <option key={item} value={item}>
              {t(`repos.rules.merge.${item}`)}
            </option>
          ))}
        </select>
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-pulls`}>{t('repos.rules.pulls')}</label>
        <select
          id={`${id}-pulls`}
          className={FORM_FIELD}
          value={pulls}
          disabled={busy || mergeAfter !== 'review1'}
          onChange={(event) => choose({ pulls: event.target.value as Pulls })}
          data-testid="merge-rules.pulls"
        >
          {PULLS.map((item) => (
            <option key={item} value={item}>
              {t(`repos.rules.pulls.${item}`)}
            </option>
          ))}
        </select>
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-ignores`}>{t('repos.rules.ignores')}</label>
        <select
          id={`${id}-ignores`}
          className={FORM_FIELD}
          value={repairIgnores ? 'on' : 'off'}
          // a release carries what its source took: a rule of `main` asks for no repair
          disabled={busy || base === 'main'}
          onChange={(event) => choose({ repairIgnores: event.target.value === 'on' })}
          data-testid="merge-rules.ignores"
        >
          <option value="off">{t('repos.rules.ignores.off')}</option>
          <option value="on">{t('repos.rules.ignores.on')}</option>
        </select>
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-rows`}>{t('repos.rules.rows')}</label>
        <select
          id={`${id}-rows`}
          className={FORM_FIELD}
          value={verifiedRows ? 'on' : 'off'}
          // the rule of any other branch holds for every pull request of the repository, so `main` takes none
          disabled={busy || base === 'main'}
          onChange={(event) => choose({ verifiedRows: event.target.value === 'on' })}
          data-testid="merge-rules.rows"
        >
          <option value="off">{t('repos.rules.rows.off')}</option>
          <option value="on">{t('repos.rules.rows.on')}</option>
        </select>
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-notice`}>{t('repos.rules.notice')}</label>
        <select
          id={`${id}-notice`}
          className={FORM_FIELD}
          value={databaseNotice ? 'on' : 'off'}
          // a release carries what its source took: a rule of `main` judges no notice
          disabled={busy || base === 'main'}
          onChange={(event) => choose({ databaseNotice: event.target.value === 'on' })}
          data-testid="merge-rules.notice"
        >
          <option value="off">{t('repos.rules.notice.off')}</option>
          <option value="on">{t('repos.rules.notice.on')}</option>
        </select>
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-result`}>{t('repos.rules.result')}</label>
        <select
          id={`${id}-result`}
          className={FORM_FIELD}
          value={mergeResult ? 'on' : 'off'}
          // the hub never holds a release here: a rule of `main` checks no merge result
          disabled={busy || base === 'main'}
          onChange={(event) => choose({ mergeResult: event.target.value === 'on' })}
          data-testid="merge-rules.result"
        >
          <option value="off">{t('repos.rules.result.off')}</option>
          <option value="on">{t('repos.rules.result.on')}</option>
        </select>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={PRIMARY} disabled={busy} data-testid="merge-rules.save">
          {t('repos.setting.save')}
        </button>
      </div>
      {saved && (
        <p className="text-sm text-gray-700" role="status" data-testid="merge-rules.saved">
          {t('repos.rules.saved')}
        </p>
      )}
      {failed !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="merge-rules.failed" data-code={failed}>
          {t('repos.setting.failed', { error: reason(failed) })}
        </p>
      )}
    </form>
  );
}

/** Whether the reader is an admin of the organization. */
function useAdmin(org: string): boolean {
  const { state, userId } = useOrgView(org);
  return state !== null && userId !== null && state.isAdmin(userId);
}

export function MergeRulesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const admin = useAdmin(org);
  const read = useRules(org, OVERVIEW_LIMIT);
  return (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.rules.title')} testId="merge-rules.info">
              {t('repos.rules.intro')}
            </Info>
          }
          title={t('repos.rules.title')}
          {...(admin && {
            tools: (
              <Link
                className={`${BUTTON} inline-flex items-center`}
                to={`${rulesPath(org)}/all`}
                data-testid="merge-rules.set"
              >
                {t('repos.rules.set')}
              </Link>
            ),
          })}
          testId="merge-rules"
        />
      }
      testId="merge-rules.screen"
    >
      {read.status !== 'ready' ? (
        <Status read={read} />
      ) : (
        <>
          <FirstRules org={org} value={read.value} />
          {!admin && (
            <p className="text-sm text-gray-700" data-testid="merge-rules.readonly">
              {t('repos.rules.readonly')}
            </p>
          )}
        </>
      )}
      <ReleaseBranchesCard org={org} admin={admin} />
    </Page>
  );
}

const NONE: readonly StoredRule[] = [];

/** The full list (module comment). */
export function MergeRulesAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const admin = useAdmin(org);
  const read = useRules(org);
  const sorts = useMemo<readonly SortDef<StoredRule>[]>(
    () => [
      // the hub's order, by repository and base: a stable sort keeps it
      { id: 'repo', label: t('repos.rules.sort.repo'), compare: () => 0 },
      {
        id: 'newest',
        label: t('repos.rules.sort.newest'),
        compare: (a, b) => Date.parse(b.setAt) - Date.parse(a.setAt),
      },
    ],
    [t],
  );
  // the search finds a rule by every word of its row
  const text = useCallback(
    (rule: StoredRule): string =>
      [
        rule.repo,
        rule.base,
        t(`repos.rules.merge.${rule.mergeAfter}`),
        t(`repos.rules.pulls.${rule.pulls}`),
        t(ignoresText(rule)),
        t(rowsText(rule)),
        t(noticeText(rule)),
        t(resultText(rule)),
      ].join(' '),
    [t],
  );
  return (
    <FullListPage<StoredRule>
      title={t('repos.rules.all')}
      back={{ to: rulesPath(org), label: t('repos.rules.title') }}
      listId="merge-rules"
      items={read.status === 'ready' ? read.value.rules : NONE}
      getKey={ruleKey}
      Row={RuleRow}
      text={text}
      sorts={sorts}
      tableHead={<RuleHead />}
      {...(admin &&
        read.status === 'ready' &&
        read.value.repos.length > 0 && {
          intro: (
            <Card title={t('repos.rules.set')} headBelow={16} testId="merge-rules.card">
              <div className={CARD_BODY}>
                <RuleForm key={org} org={org} value={read.value} put={read.put} />
              </div>
            </Card>
          ),
        })}
      ready={read.status === 'ready'}
      empty={
        read.status === 'ready' ? (
          <p className="px-4 py-2 text-sm text-gray-600" data-testid="merge-rules.none">
            {t('repos.rules.none')}
          </p>
        ) : (
          <Status read={read} />
        )
      }
      testId="merge-rules.all"
    />
  );
}
