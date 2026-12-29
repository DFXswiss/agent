// The words of an act of a person on GitHub (ADR-3726): what the hub names as open before it, why it is refused, and
// why nothing came of it, with the code on request (calm pages C8). A condition is a code, or for a release a check that
// did not pass as `<state>: <name>` (`agent_hub.release.exception.label`).
import { type ReactNode, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import type { AddressChanges } from '../../core/calm/query';
import { reasonKey, reasonValues } from '../../core/merges/model';
import { type Account, readAccount } from '../../core/personacts/acts';
import { CHECK_STATES } from '../../core/release/overview';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { useI18n } from '../i18n';
import { PageButtons, type PlacePages } from '../lists/PlacePages';
import type { RowProps } from '../lists/WindowedList';
import { SETTINGS_PAGES } from '../settings/pages';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/acts';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

/** The codes with words of their own (`acts.reason.<code>`). */
export const OWN = [
  'account_unknown',
  'account_unconfirmed',
  'account_changed',
  'right_unread',
  'right_missing',
  'own_pull',
  'github_unread',
  'run_unread',
  'node_mismatch',
  'method_not_allowed',
  'method_ruled',
  'nothing_failed',
  'facts_missing',
  'conditions_changed',
  'not_draft',
  'not_closed',
  'no_device',
  'mode_needs_instruction',
  'checks_red',
  'checks_unclear',
  'review1_missing',
  'review2_missing',
  'merged_on_github',
  'not_merged',
  'not_permitted',
  'org_admin',
  'wg_write',
  'not_found',
  'branch_unknown',
  'head_unknown',
  'no_open_pull',
  'several_pulls',
  'not_the_head',
  'fork_head',
  'inputs_unknown',
  'runs_unknown',
  'run_unknown',
  'run_active',
  'run_held',
  'act_not_connected',
  'act_no_access',
  'act_refused',
  'act_stale',
  'act_invalid',
  'act_unclear',
  'act_unanswered',
  'act_unconfirmed',
] as const;
/** The codes whose words the release has already (`release.lock.<code>`). */
export const OF_RELEASE = [
  'overview_missing',
  'checks_unread',
  'checks_running',
  'checks_missing',
  'github_blocked',
  'github_behind',
  'github_unclear',
  'release_blocked',
  'merge_verdicts_unread',
  'separate_duties_unread',
  'facts_unread',
] as const;

type T = ReturnType<typeof useI18n>['t'];
const among = (list: readonly string[], code: string): boolean => list.includes(code);

/** The words of `code`; a code without words is named itself. */
export function reasonText(t: T, code: string): string {
  const [state = '', ...name] = code.split(': ');
  if (name.length > 0 && among(CHECK_STATES, state))
    return `${name.join(': ')} – ${t(`release.overview.check.${state}`)}`;
  if (among(OWN, code)) return t(`acts.reason.${code}`);
  if (among(OF_RELEASE, code)) return t(`release.lock.${code}`);
  const key = reasonKey(code);
  return key === 'merge.reason.other' ? t('acts.reason.other', { code }) : t(key, reasonValues(code));
}

/** The words of a refusal of an act: into a release base the hub refuses a person's act only in a repository it does not
 *  keep, and the text names the way that works. */
export const refusalText = (t: T, code: string): string =>
  code === 'release_base' ? t('acts.refused.release_base') : reasonText(t, code);

/** The name of an act in the catalog (`acts.do.<name>`): a re-run of the failed jobs alone has its own. */
export const actName = (order: { readonly act: string; readonly failed_only?: true }): string =>
  order.failed_only === true ? 'rerun_failed' : order.act;

/** The GitHub account that writes the act: its login where the person's own record names this number, else the number. */
export function ActingAccount({ id }: { readonly id: number | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [known, setKnown] = useState<Account | null>(null);
  useEffect(() => {
    let live = true;
    readAccount(app.tasks).then(
      (account) => live && setKnown(account),
      // a record that does not open here leaves the number
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, id]);
  if (id === null) return null;
  const account = known?.id === id ? known.login : String(id);
  return (
    <p className="m-0 text-sm text-gray-800 [overflow-wrap:anywhere]" data-testid="acts.account" data-account={id}>
      {t('acts.account', { account })}
    </p>
  );
}

/** The release pages' word where GitHub did not confirm the connected account as the person's (`useProof`), with the
 *  way to connect it anew. */
export function Unproven() {
  const { t } = useI18n();
  return (
    <div role="status" className="flex min-w-0 flex-col gap-1 text-sm text-gray-700" data-testid="acts.unproven">
      <span>{t('acts.right.unproven')}</span>
      <Link
        className="inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline"
        to={SETTINGS_PAGES.connections}
        data-testid="acts.connect"
      >
        {t('acts.connect')}
      </Link>
    </div>
  );
}

/** The lines of the conditions shown, below how many there are (`total`); `children`: the way to the others. */
function Lines({
  codes,
  total,
  testId,
  children,
}: {
  readonly codes: readonly string[];
  readonly total: number;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid={testId} data-count={total}>
      <span className="font-medium text-amber-900">{t('acts.open', { count: String(total) })}</span>
      <ul className="m-0 flex min-w-0 list-disc flex-col gap-1 pl-5">
        {codes.map((code) => (
          <li key={code} className="min-w-0 [overflow-wrap:anywhere]" data-testid={`${testId}.item`} data-code={code}>
            {reasonText(t, code)}
          </li>
        ))}
      </ul>
      {children}
    </div>
  );
}

/** Everything the person passes over, ten at a time (`shown`: `usePlacePages` of its codes). The button of the act waits
 *  for the last page (`shown.all`), which is said while it does. Only for a list a person has to see to the end before
 *  an act; every other one shows its first ten (`FirstConditions`). */
export function Conditions({ shown, testId }: { readonly shown: PlacePages; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <Lines codes={shown.shown} total={shown.total} testId={testId}>
      <PageButtons pages={shown} testId={testId} />
      {!shown.all && (
        <p className="m-0 text-amber-900" data-testid={`${testId}.unseen`}>
          {t('acts.conditions.unseen')}
        </p>
      )}
    </Lines>
  );
}

/** The first ten conditions and the way to the page of all of them (`allTo` with `filters`), where nothing waits for the
 *  person to have seen every one. The hub's answer holds the whole list, so its length is the hub's number. */
export function FirstConditions({
  codes,
  allTo,
  filters,
  testId,
}: {
  readonly codes: readonly string[];
  readonly allTo: string;
  readonly filters: AddressChanges;
  readonly testId: string;
}) {
  return (
    <Lines codes={codes.slice(0, OVERVIEW_LIMIT)} total={codes.length} testId={testId}>
      <Overview total={codes.length} allTo={allTo} filters={filters} testId={`${testId}.overview`} />
    </Lines>
  );
}

/** One condition as a row of its list page. */
export const conditionKey = (code: string): string => code;
export const conditionAttributes = (code: string) => ({ 'data-testid': 'acts.condition', 'data-code': code });

export function ConditionRow({ item }: RowProps<string>) {
  const { t } = useI18n();
  return <p className="m-0 min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]">{reasonText(t, item)}</p>;
}
