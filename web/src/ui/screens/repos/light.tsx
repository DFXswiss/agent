// The hub's verdict on the branches of a repository (ADR-4679): in the table the causes of a red branch in a word each,
// on the page of the repository a card with every judged branch - its state, since when, and for a red one each cause
// with its reason, the commit that brought it, the last one without it and the pull requests between them. Where the hub
// does not know one of these, the card says so. Of the pull requests, the rows and the checks it shows ten each; with
// more, a link with the hub's number of them leads to the list page of all of them (`BranchListScreen`).
import { Link } from 'react-router-dom';
import { addressWith } from '../../../core/calm/query';
import type { Cause, EvidenceKind, Light } from '../../../core/repos/light';
import { formatNumber } from '../../../core/i18n';
import { Card } from '../../calm/Card';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { RepairLine } from './repair';

const LINK = 'text-blue-800 underline';

/** The causes of a red branch, a word each, with where the repair of each stands (ADR-4983). */
export function CauseWords({ light }: { readonly light: Light | undefined }) {
  const { t } = useI18n();
  if (light === undefined || !light.red) return null;
  return (
    <span className="block text-xs text-red-800" data-testid="repos.causes" data-branch={light.branch}>
      {light.causes
        .map(({ kind, repair }) =>
          repair === null
            ? t(`repos.cause.${kind}`)
            : `${t(`repos.cause.${kind}`)} (${t(`repos.repair.${repair.state}`)})`,
        )
        .join(', ')}
    </span>
  );
}

function Commit({ repo, sha }: { readonly repo: string; readonly sha: string }) {
  return (
    <a
      className={`${LINK} font-mono`}
      href={`https://github.com/${repo}/commit/${sha}`}
      target="_blank"
      rel="noreferrer"
    >
      {sha.slice(0, 8)}
    </a>
  );
}

/** The keys of the address of the list page (`BranchListScreen`). */
export const EVIDENCE_KEYS = { branch: 'branch', cause: 'cause', what: 'what' } as const;

/** What a part of the card needs beside its cause: the repository and the list page narrowed to its branch and cause. */
interface Place {
  readonly repo: string;
  readonly allTo: string;
}

/** The way to every entry of a list the card shows ten of, with the hub's number of them; nothing for a shorter one. */
function All({ allTo, what, total }: { readonly allTo: string; readonly what: EvidenceKind; readonly total: number }) {
  const { t, locale } = useI18n();
  if (total <= OVERVIEW_LIMIT) return null;
  return (
    <Link
      className={`${LINK} inline-flex min-h-11 items-center md:min-h-0`}
      to={addressWith(allTo, { [EVIDENCE_KEYS.what]: what })}
      data-testid={`repos.light.show-all.${what}`}
      data-total={total}
    >
      {t('calm.overview.show-all', { count: formatNumber(total, locale) })}
    </Link>
  );
}

/** The pull requests in question, that there is none, or that the hub does not know them. */
function Pulls({ repo, allTo, cause }: Place & { readonly cause: Cause }) {
  const { t, locale } = useI18n();
  if (cause.pulls === null) return <span data-testid="repos.cause.pulls">{t('repos.cause.pulls.unknown')}</span>;
  if (cause.pullsTotal === 0 && cause.unnamed === 0) {
    return <span data-testid="repos.cause.pulls">{t('repos.cause.pulls.none')}</span>;
  }
  return (
    <span data-testid="repos.cause.pulls">
      {cause.pullsTotal > 0 && `${t('repos.cause.pulls')} `}
      {cause.pulls.slice(0, OVERVIEW_LIMIT).map((number) => (
        <span key={number}>
          <a className={LINK} href={`https://github.com/${repo}/pull/${number}`} target="_blank" rel="noreferrer">
            #{number}
          </a>{' '}
        </span>
      ))}
      <All allTo={allTo} what="pulls" total={cause.pullsTotal} />{' '}
      {cause.unnamed > 0 && t('repos.cause.pulls.unnamed', { count: formatNumber(cause.unnamed, locale) })}
    </span>
  );
}

function Origin({ repo, allTo, cause }: Place & { readonly cause: Cause }) {
  const { t, locale } = useI18n();
  if (cause.firstRed === null) return <p data-testid="repos.cause.origin">{t('repos.cause.no-commit')}</p>;
  return (
    <p className="flex flex-wrap gap-x-3" data-testid="repos.cause.origin">
      <span>
        {t('repos.cause.first')} <Commit repo={repo} sha={cause.firstRed} />
      </span>
      <span>
        {cause.lastGood === null ? (
          t('repos.cause.last.unknown')
        ) : (
          <>
            {t('repos.cause.last')} <Commit repo={repo} sha={cause.lastGood} />
          </>
        )}
      </span>
      {cause.unjudged > 0 && <span>{t('repos.cause.unjudged', { count: formatNumber(cause.unjudged, locale) })}</span>}
      <Pulls repo={repo} allTo={allTo} cause={cause} />
    </p>
  );
}

function CauseLine({ org, repo, allTo, cause }: Place & { readonly org: string; readonly cause: Cause }) {
  const { t } = useI18n();
  const mine = addressWith(allTo, { [EVIDENCE_KEYS.cause]: cause.kind });
  return (
    <li className="space-y-1" data-testid="repos.cause" data-kind={cause.kind}>
      <p>
        <strong>{t(`repos.cause.${cause.kind}`)}</strong>
        {cause.reason !== null && <> – {t(`repos.reason.${cause.reason}`)}</>}{' '}
        <TimeLabel at={Date.parse(cause.since)} testId="repos.cause.since" />
      </p>
      {cause.entries.length > 0 && (
        <p className="text-gray-700" data-testid="repos.cause.entries">
          <span className="font-mono text-xs break-all">{cause.entries.slice(0, OVERVIEW_LIMIT).join(', ')}</span>{' '}
          <All allTo={mine} what="rows" total={cause.entriesTotal} />
        </p>
      )}
      <Origin repo={repo} allTo={mine} cause={cause} />
      <RepairLine org={org} repo={repo} cause={cause} />
    </li>
  );
}

/** Every judged branch of the repository; nothing while the hub judged none. `allTo` is the list page of everything
 *  behind the red ones. */
export function Lights({
  org,
  repo,
  lights,
  allTo,
}: Place & { readonly org: string; readonly lights: readonly Light[] }) {
  const { t } = useI18n();
  if (lights.length === 0) return null;
  const of = (light: Light): string => addressWith(allTo, { [EVIDENCE_KEYS.branch]: light.branch });
  return (
    <Card title={t('repos.light.title')} testId="repos.lights">
      <ul className="space-y-3 border-t border-gray-200 px-4 py-3 text-sm">
        {lights.map((light) => (
          <li key={light.branch} className="space-y-2" data-testid="repos.light" data-branch={light.branch}>
            <p className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{light.branch}</span>
              <StateLabel
                label={t(light.red ? 'repos.ci.failure' : 'repos.ci.success')}
                tone={light.red ? 'bad' : 'good'}
                code={light.red ? 'red' : 'green'}
              />
              <span>
                {t('repos.light.since')} <TimeLabel at={Date.parse(light.since)} testId="repos.light.since" />
              </span>
            </p>
            {light.causes.length > 0 && (
              <ul className="space-y-2">
                {light.causes.map((cause) => (
                  <CauseLine key={cause.kind} org={org} repo={repo} allTo={of(light)} cause={cause} />
                ))}
              </ul>
            )}
            {light.checks.length > 0 && (
              <p className="text-gray-700" data-testid="repos.light.checks">
                {t('repos.light.checks')} {light.checks.slice(0, OVERVIEW_LIMIT).join(', ')}{' '}
                <All allTo={of(light)} what="checks" total={light.checksTotal} />
              </p>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
