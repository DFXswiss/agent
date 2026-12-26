// When the hub merges a finished pull request (ADR-1153, amendment of 2026-12-26), route
// `/o/:org/settings/merge-rules`: the organization's setting per repository and base as the hub answers it
// (`GET /v1/orgs/{org}/merge-rules`, read with every visit and after every save, never kept). A member reads the stored
// rules; an admin sets one rule at a time (`PUT`), which counts with the hub's next decision. A repository and base
// without a rule merge after both reviews; that default is a rule an admin can store as well, so nothing is removed
// here. A calm page (06-web.md section 12.3c) like the setting of the open pull request overview beside it: one card
// with the rules and, for an admin, one card with the form.
import { useCallback, useEffect, useId, useState, type ReactNode } from 'react';
import { useParams } from 'react-router-dom';
import '../../../core/i18n/lazy/repos';
import {
  loadMergeRules,
  MERGE_AFTER,
  type MergeAfter,
  type MergeRules,
  type Pulls,
  PULLS,
  saveMergeRule,
  type StoredRule,
} from '../../../core/repos/mergeRules';
import { requestErrorCode } from '../../../core/requests/client';
import { Card, CARD_BODY, CARD_FORM, FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { useOrgView } from '../tasks/hooks';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly value: MergeRules }
  | { readonly status: 'error'; readonly code: string };

/** The base a new rule starts with, the branch pull requests are opened against. */
const BASE = 'develop';

/** The organization's rules (read when the page opens, again with `reload`). */
function useRules(org: string): Read & { readonly reload: () => void; readonly put: (value: MergeRules) => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: Read } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadMergeRules(app.tasks, org).then(
      (value) => live && setRead({ org, value: { status: 'ready', value } }),
      (error: unknown) => live && setRead({ org, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  const reload = useCallback(() => {
    setRead(null);
    setRound((n) => n + 1);
  }, []);
  // the answer of a save is the setting as the hub stored it
  const put = useCallback((value: MergeRules) => setRead({ org, value: { status: 'ready', value } }), [org]);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload, put };
}

const ruleKey = (rule: StoredRule): string => `${rule.repo} ${rule.base}`;

/** The first ten rules in the card table, the rest in place on request (calm pages C3). */
function Rules({ rules }: { readonly rules: readonly StoredRule[] }) {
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
    {
      id: 'set-at',
      header: t('repos.setting.stored'),
      kind: 'time',
      cell: (rule) => <TimeLabel at={Date.parse(rule.setAt)} testId="merge-rules.set-at" />,
    },
  ];
  const rest = rules.slice(OVERVIEW_LIMIT);
  return (
    <>
      <ResponsiveTable
        card
        label={t('repos.rules.list')}
        title={t('repos.rules.list')}
        count={rules.length}
        columns={columns}
        rows={rules}
        getKey={ruleKey}
        empty={t('repos.rules.none')}
        testId="merge-rules.table"
      />
      {rest.length > 0 && (
        <Disclosure summary={t('repos.rules.all', { count: String(rules.length) })} testId="merge-rules.all">
          <ResponsiveTable
            card
            label={t('repos.rules.list')}
            columns={columns}
            rows={rest}
            limit={rest.length}
            getKey={ruleKey}
            testId="merge-rules.rest"
          />
        </Disclosure>
      )}
    </>
  );
}

interface FormProps {
  readonly org: string;
  readonly value: MergeRules;
  readonly put: (value: MergeRules) => void;
}

/** The form of one rule: the repository and the base choose the rule, whose stored values stand in the two choices
 *  until the admin changes them. */
function RuleForm({ org, value, put }: FormProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  const [repo, setRepo] = useState(value.repos[0] ?? '');
  const [base, setBase] = useState(BASE);
  // the choices of the admin; null: as stored for this repository and base
  const [choice, setChoice] = useState<{ readonly mergeAfter: MergeAfter; readonly pulls: Pulls } | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const stored = value.rules.find((rule) => rule.repo === repo && rule.base === base);
  const { mergeAfter, pulls } = choice ?? stored ?? { mergeAfter: 'both', pulls: 'all' };
  const target = (change: () => void) => {
    change();
    setChoice(null);
    setSaved(false);
  };
  const choose = (next: { readonly mergeAfter: MergeAfter; readonly pulls: Pulls }) => {
    // both reviews hold for every pull request
    setChoice(next.mergeAfter === 'both' ? { mergeAfter: 'both', pulls: 'all' } : next);
    setSaved(false);
  };
  const save = async () => {
    setBusy(true);
    setFailed(null);
    setSaved(false);
    try {
      put(await saveMergeRule(app.tasks, org, { repo, base, mergeAfter, pulls }));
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
        <select
          id={`${id}-repo`}
          className={FORM_FIELD}
          value={repo}
          disabled={busy}
          onChange={(event) => target(() => setRepo(event.target.value))}
          data-testid="merge-rules.repo"
        >
          {value.repos.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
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
          onChange={(event) => choose({ mergeAfter: event.target.value as MergeAfter, pulls })}
          data-testid="merge-rules.merge"
        >
          {MERGE_AFTER.map((item) => (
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
          disabled={busy || mergeAfter === 'both'}
          onChange={(event) => choose({ mergeAfter, pulls: event.target.value as Pulls })}
          data-testid="merge-rules.pulls"
        >
          {PULLS.map((item) => (
            <option key={item} value={item}>
              {t(`repos.rules.pulls.${item}`)}
            </option>
          ))}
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

export function MergeRulesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const reason = useReason();
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const read = useRules(org);
  const page = (children: ReactNode) => (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.rules.title')} testId="merge-rules.info">
              {t('repos.rules.intro')}
            </Info>
          }
          title={t('repos.rules.title')}
          testId="merge-rules"
        />
      }
      testId="merge-rules.screen"
    >
      {children}
    </Page>
  );
  if (read.status === 'loading')
    return page(
      <p className="text-sm text-gray-600" data-testid="merge-rules.loading">
        {t('repos.setting.loading')}
      </p>,
    );
  if (read.status === 'error')
    return page(
      <div className="flex flex-col items-start gap-2">
        <p className="text-sm text-red-800" role="alert" data-testid="merge-rules.load-failed" data-code={read.code}>
          {t('repos.setting.load-failed', { error: reason(read.code) })}
        </p>
        <button type="button" className={BUTTON} onClick={read.reload} data-testid="merge-rules.reload">
          {t('repos.setting.reload')}
        </button>
      </div>,
    );
  return page(
    <>
      <Rules rules={read.value.rules} />
      {admin && read.value.repos.length > 0 && (
        <Card title={t('repos.rules.set')} headBelow={16} testId="merge-rules.card">
          <div className={CARD_BODY}>
            <RuleForm key={org} org={org} value={read.value} put={read.put} />
          </div>
        </Card>
      )}
      {!admin && (
        <p className="text-sm text-gray-700" data-testid="merge-rules.readonly">
          {t('repos.rules.readonly')}
        </p>
      )}
    </>,
  );
}
