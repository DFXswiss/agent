// The repair the hub ordered for a cause of a red branch (ADR-4983, `repair` of a cause in `core/repos/light.ts`): where
// it stands, since when, the attempt, and the links to the task, the measuring runs and the pull request that work on it
// - or the reason why nobody does. The card of the branches shows it with each cause, and the list page shows one line
// per cause above its rows (`Repairs`).
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { type Cause, type Light, type Repair, REPAIR_REASONS } from '../../../core/repos/light';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';

const LINK = 'text-blue-800 underline';

/** The organization and the repository of the page (`owner/name`). */
export interface Of {
  readonly org: string;
  readonly repo: string;
}

function Reason({ repair }: { readonly repair: Repair }) {
  const { t } = useI18n();
  const waits = repair.state === 'ordered' && repair.reason === 'waits_for_start';
  if (!waits && !['waiting', 'paused', 'person'].includes(repair.state)) return null;
  const known = REPAIR_REASONS.find((reason) => reason === repair.reason);
  return <> – {known === undefined ? repair.reason : t(`repos.repair.reason.${known}`)}</>;
}

/** Who works on the repair, each as a link. */
function Workers({ org, repo, repair }: Of & { readonly repair: Repair }) {
  const { t } = useI18n();
  const base = `/o/${encodeURIComponent(org)}`;
  return (
    <>
      {repair.task !== null && (
        <Link className={LINK} to={`${base}/t/${encodeURIComponent(repair.task.id)}`} data-testid="repos.repair.task">
          {repair.task.number === null
            ? t('repos.pull.task.unnumbered')
            : t('repos.pull.task', { number: String(repair.task.number) })}
        </Link>
      )}
      {repair.measured && (
        <Link className={LINK} to={`${base}/repos/measuring/runs/all`} data-testid="repos.repair.run">
          {t('repos.repair.run')}
        </Link>
      )}
      {repair.pull !== null && (
        <a
          className={LINK}
          href={`https://github.com/${repo}/pull/${repair.pull}`}
          target="_blank"
          rel="noreferrer"
          data-testid="repos.repair.pull"
        >
          {t('repos.repair.pull', { number: String(repair.pull) })}
        </a>
      )}
    </>
  );
}

export function RepairLine({ org, repo, cause }: Of & { readonly cause: Cause }) {
  const { t, locale } = useI18n();
  const { repair } = cause;
  if (repair === null) {
    return (
      <p className="text-gray-700" data-testid="repos.repair" data-state="none">
        {t('repos.repair.none')}
      </p>
    );
  }
  return (
    <p className="flex flex-wrap gap-x-3" data-testid="repos.repair" data-state={repair.state}>
      <span>
        {t(`repos.repair.${repair.state}`)}
        {repair.shares !== null && ` (${repair.shares})`}
        <Reason repair={repair} /> <TimeLabel at={Date.parse(repair.since)} testId="repos.repair.since" />
      </span>
      {repair.attempt > 0 && (
        <span>
          {t('repos.repair.attempt', {
            count: formatNumber(repair.attempt, locale),
            total: formatNumber(repair.attempts, locale),
          })}
        </span>
      )}
      <Workers org={org} repo={repo} repair={repair} />
    </p>
  );
}

/** The repair of every open cause of a repository, a line each: at most one per kind of cause and branch. */
export function Repairs({ org, repo, lights }: Of & { readonly lights: readonly Light[] }) {
  const { t } = useI18n();
  const open = lights.flatMap((light) => light.causes.map((cause) => ({ branch: light.branch, cause })));
  if (open.length === 0) return null;
  return (
    <ul className="space-y-1 text-sm" data-testid="repos.repairs">
      {open.map(({ branch, cause }) => (
        <li key={`${branch}|${cause.kind}`} className="flex flex-wrap gap-x-3">
          <span className="font-medium">
            {branch}: {t(`repos.cause.${cause.kind}`)}
          </span>
          <RepairLine org={org} repo={repo} cause={cause} />
        </li>
      ))}
    </ul>
  );
}
