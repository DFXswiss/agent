// The hub's verdict on the branches of a repository (ADR-4679): in the table the causes of a red branch in a word each,
// on the page of the repository a card with every judged branch - its state, since when, and for a red one each cause
// with its reason, the commit that brought it, the last one without it and the pull requests between them. Where the hub
// does not know one of these, the card says so.
import type { Cause, Light } from '../../../core/repos/light';
import { formatNumber } from '../../../core/i18n';
import { Card } from '../../calm/Card';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';

const LINK = 'text-blue-800 underline';

/** The causes of a red branch, a word each. */
export function CauseWords({ light }: { readonly light: Light | undefined }) {
  const { t } = useI18n();
  if (light === undefined || !light.red) return null;
  return (
    <span className="block text-xs text-red-800" data-testid="repos.causes" data-branch={light.branch}>
      {light.causes.map((cause) => t(`repos.cause.${cause.kind}`)).join(', ')}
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

/** The pull requests in question, or that the hub does not know them. */
function Pulls({ repo, cause }: { readonly repo: string; readonly cause: Cause }) {
  const { t, locale } = useI18n();
  if (cause.pulls === null) return <span data-testid="repos.cause.pulls">{t('repos.cause.pulls.unknown')}</span>;
  return (
    <span data-testid="repos.cause.pulls">
      {t('repos.cause.pulls')}{' '}
      {cause.pulls.map((number) => (
        <span key={number}>
          <a className={LINK} href={`https://github.com/${repo}/pull/${number}`} target="_blank" rel="noreferrer">
            #{number}
          </a>{' '}
        </span>
      ))}
      {cause.unnamed > 0 && t('repos.cause.pulls.unnamed', { count: formatNumber(cause.unnamed, locale) })}
    </span>
  );
}

function Origin({ repo, cause }: { readonly repo: string; readonly cause: Cause }) {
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
      <Pulls repo={repo} cause={cause} />
    </p>
  );
}

function CauseLine({ repo, cause }: { readonly repo: string; readonly cause: Cause }) {
  const { t, locale } = useI18n();
  const more = cause.entriesTotal - cause.entries.length;
  return (
    <li className="space-y-1" data-testid="repos.cause" data-kind={cause.kind}>
      <p>
        <strong>{t(`repos.cause.${cause.kind}`)}</strong>
        {cause.reason !== null && <> – {t(`repos.reason.${cause.reason}`)}</>}{' '}
        <TimeLabel at={Date.parse(cause.since)} testId="repos.cause.since" />
      </p>
      {cause.entries.length > 0 && (
        <p className="font-mono text-xs break-all text-gray-700" data-testid="repos.cause.entries">
          {cause.entries.join(', ')}
          {more > 0 && ` ${t('repos.cause.entries.more', { count: formatNumber(more, locale) })}`}
        </p>
      )}
      <Origin repo={repo} cause={cause} />
    </li>
  );
}

/** Every judged branch of the repository; nothing while the hub judged none. */
export function Lights({ repo, lights }: { readonly repo: string; readonly lights: readonly Light[] }) {
  const { t } = useI18n();
  if (lights.length === 0) return null;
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
                  <CauseLine key={cause.kind} repo={repo} cause={cause} />
                ))}
              </ul>
            )}
            {light.checks.length > 0 && (
              <p className="text-gray-700" data-testid="repos.light.checks">
                {t('repos.light.checks')} {light.checks.join(', ')}
              </p>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
