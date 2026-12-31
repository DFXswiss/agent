// "Start checks" of one pull request (docs/platform/pull-request-records.md, "The comments end";
// `core/cistart/api.ts`): shown on the page of the pull request for each workgroup that links it, named with that
// workgroup, only while the hub has the switch `ci_start_action` on.
//
// - The head as the hub's own reader keeps it (`core/merges/api.ts` `loadTarget`); nothing is read from GitHub.
// - A person with write access to the workgroup starts light checks of exactly that head: the names typed (space
//   separated, at least one), as the comment `/agent-ci run <head sha> <check> ...` does; a heavy check never runs in
//   the CI (ADR-4552). The hub checks the rights, the head, the open pull request and the head's Review 1 again and
//   answers at once; a refusal is said in words with its code on request. Without write access the section says why
//   and offers no control. A start of before the rule that named no check shows as every heavy check.
// - The newest `SHOWN_HERE` starts of the pull request in the workgroup (a calm overview, ADR-796): their state in
//   words - as the hub reads an open one also `not_the_head`, `not_open` or `expired` - and the reason of a refused one
//   (the controller's `unknown_check`), read again on "Read again" and after a new start; "Show all {n}" with the hub's
//   number leads to the sub-page of every start (`CiStartsAll.tsx`) once the hub holds more.
import { useCallback, useEffect, useId, useState } from 'react';
import {
  type CiStart,
  CHECK_NAME,
  CHECKS_MAX,
  listStarts,
  startChecks,
  startErrorReason,
  type StartsPage,
} from '../../core/cistart/api';
import { loadTarget, type MergeTarget } from '../../core/merges/api';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_LABEL } from '../calm/Card';
import { Info, InfoField, InfoRow } from '../calm/Info';
import { Overview, OverviewList } from '../calm/Overview';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { BUTTON as KIT_BUTTON, FIELD, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/ci';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start`;
const SHORT = 12;
/** The starts the section shows; the sub-page shows every one. */
export const SHOWN_HERE = 5;

/** The sub-page of every start of the pull request in the workgroup. */
export const startsPath = (repo: string, number: number, wg: string): string =>
  `${deepLinkPath({ repo, number })}/ci-starts/${encodeURIComponent(wg)}`;

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

/** The typed names, split at spaces; null when there is none, one does not fit or there are too many. */
function namesOf(text: string): string[] | null {
  const names = [...new Set(text.split(/\s+/).filter((name) => name !== ''))];
  return names.length > 0 && names.length <= CHECKS_MAX && names.every((name) => CHECK_NAME.test(name)) ? names : null;
}

function Reason({ code, testId }: { readonly code: string; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-col" data-testid={testId} data-reason={code}>
      <span>{t(`ci.start.reason.${code}`)}</span>
      <details className="text-xs text-gray-500">
        <summary className="min-h-11 cursor-pointer py-3">{t('ci.start.reason')}</summary>
        {code}
      </details>
    </span>
  );
}

/** One start: its state in words, its head, its checks, its time and the reason of a refused one, or what an
 *  open one waits for (the row of the section's overview and of the sub-page). */
export function StartItem({ item }: RowProps<CiStart>) {
  const { t } = useI18n();
  const why = item.reason ?? item.waiting;
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="ci.start.row" data-start={item.id}>
      <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
        <span data-testid="ci.start.state" data-state={item.state}>
          {t(`ci.start.state.${item.state}`)}
        </span>
        <code className="font-mono text-xs">{item.headSha.slice(0, SHORT)}</code>
        <span className="text-gray-600">{item.checks.length === 0 ? t('ci.start.every') : item.checks.join(', ')}</span>
        <TimeLabel at={Date.parse(item.createdAt)} testId="ci.start.at" />
      </span>
      {why !== null && <Reason code={why} testId="ci.start.row.reason" />}
    </div>
  );
}

const startKey = (start: CiStart): string => start.id;

/** The section for one workgroup that links the pull request (module comment). */
export function CiStartSection({
  org,
  wg,
  repo,
  number,
}: {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const headingId = useId();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const writer = log !== null && userId !== null && log.canWriteWg(userId, wg);
  const [target, setTarget] = useState<Load<MergeTarget>>({ kind: 'loading' });
  const [starts, setStarts] = useState<Load<StartsPage>>({ kind: 'loading' });
  const [names, setNames] = useState('');
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<{ readonly reason: string | null; readonly code: string } | null>(null);

  const read = useCallback(() => {
    void loadTarget(app.tasks, org, wg, repo, number).then(
      (value) => setTarget({ kind: 'ready', value }),
      (caught: unknown) => setTarget({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    void listStarts(app.tasks, wg, repo, number, SHOWN_HERE).then(
      (value) => setStarts({ kind: 'ready', value }),
      (caught: unknown) => setStarts({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, org, wg, repo, number]);

  useEffect(() => read(), [read]);

  const ready = target.kind === 'ready' && target.value.state === 'open' ? target.value : null;
  const chosen = namesOf(names);

  const start = async (head: string, checks: readonly string[]) => {
    setBusy(true);
    setRefusal(null);
    try {
      const made = await startChecks(app.tasks, wg, repo, number, head, checks);
      setNames('');
      setStarts((shown) => {
        const before = shown.kind === 'ready' ? shown.value : { starts: [], cut: false };
        const cut = before.cut || before.starts.length >= SHOWN_HERE;
        return { kind: 'ready', value: { starts: [made, ...before.starts], cut, total: null } };
      });
      // only the hub knows how many there are now: no number until it says so, and none when this read fails
      void listStarts(app.tasks, wg, repo, number, SHOWN_HERE).then(
        (value) => setStarts({ kind: 'ready', value }),
        () => undefined,
      );
    } catch (caught) {
      setRefusal({ reason: startErrorReason(caught), code: requestErrorCode(caught) });
      read(); // a moved head or a start of another person: the page shows the hub's state again
    } finally {
      setBusy(false);
    }
  };

  const workgroup = directory.workgroups.get(wg) ?? t('pulls.wg.unnamed');
  return (
    <section className={CARD_SECTION} aria-labelledby={headingId} data-testid="ci.start.section" data-wg={wg}>
      <InfoRow
        info={
          <Info topic={t('ci.start.title')} testId="ci.start.info">
            {t('ci.start.intro')}
          </Info>
        }
      >
        <h2 id={headingId} className={`${CARD_TITLE} flex min-w-0 flex-wrap items-baseline gap-x-2`}>
          {t('ci.start.title')}
          <span className="min-w-0 text-xs font-normal tracking-normal text-gray-500 [overflow-wrap:anywhere]">
            {t('ci.start.workgroup', { name: workgroup })}
          </span>
        </h2>
      </InfoRow>
      {target.kind === 'failed' && (
        <p role="alert" className="text-sm text-red-800" data-testid="ci.start.target.failed" data-code={target.code}>
          {t('ci.start.failed')}
        </p>
      )}
      {!writer && (
        <p className="m-0 text-xs text-gray-500" data-testid="ci.start.no_write">
          {t('ci.start.no_write')}
        </p>
      )}
      {writer && ready !== null && (
        <form
          className={CARD_FORM}
          aria-label={t('ci.start.ask')}
          data-testid="ci.start.form"
          onSubmit={(event) => {
            event.preventDefault();
            if (chosen !== null && !busy) void start(ready.headSha, chosen);
          }}
        >
          <p className="m-0 text-sm">
            {t('ci.start.head')}{' '}
            <code className="font-mono text-xs" data-testid="ci.start.head" data-sha={ready.headSha}>
              {ready.headSha.slice(0, SHORT)}
            </code>
          </p>
          <InfoField
            info={
              <Info topic={t('ci.start.names')} testId="ci.start.names.info">
                {t('ci.start.names.explain')}
              </Info>
            }
          >
            <label className={FORM_LABEL}>
              {t('ci.start.names')}
              <input
                className={FIELD}
                value={names}
                onChange={(event) => setNames(event.target.value)}
                data-testid="ci.start.names"
              />
            </label>
          </InfoField>
          <button type="submit" className={PRIMARY} disabled={chosen === null || busy} data-testid="ci.start.ask">
            {busy ? t('ci.start.asking') : t('ci.start.ask')}
          </button>
        </form>
      )}
      {refusal !== null && (
        <div role="alert" className="flex min-w-0 flex-col gap-2 text-sm text-red-800" data-testid="ci.start.refusal">
          <p className="m-0" data-code={refusal.code}>
            {t('ci.start.refused')}
          </p>
          {refusal.reason !== null && <Reason code={refusal.reason} testId="ci.start.refusal.reason" />}
        </div>
      )}
      {starts.kind === 'failed' && (
        <p role="status" className="text-sm text-amber-900" data-testid="ci.start.list.failed" data-code={starts.code}>
          {t('ci.start.list_failed')}
        </p>
      )}
      {starts.kind === 'ready' &&
        (starts.value.starts.length === 0 ? (
          <p className="m-0 text-sm text-gray-600" data-testid="ci.start.none">
            {t('ci.start.none')}
          </p>
        ) : (
          <Overview
            testId="ci.start.overview"
            total={starts.value.total}
            more={starts.value.cut}
            limit={SHOWN_HERE}
            allTo={startsPath(repo, number, wg)}
          >
            <OverviewList
              items={starts.value.starts}
              getKey={startKey}
              Row={StartItem}
              label={t('ci.start.title')}
              limit={SHOWN_HERE}
              testId="ci.start.list"
            />
          </Overview>
        ))}
      <button type="button" className={BUTTON} onClick={read} data-testid="ci.start.read">
        {t('ci.start.read')}
      </button>
    </section>
  );
}
