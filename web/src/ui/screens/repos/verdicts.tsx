// The verdict of the hub on a red branch in a few words (ADR-4679): since when it is red, in the tables of the
// repositories, and with its causes above the list of everything behind the red branches (`BranchListScreen`). It stands
// there whether or not a check, a row or a pull request is behind the branch: a run that never ended names none. A branch
// without a verdict whose newest commit failed is red as well (`branchState`) and stands there with that state alone.
import type { Light } from '../../../core/repos/light';
import { BRANCHES, type Branch, type RepoRow } from '../../../core/repos/overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { EVIDENCE_KEYS } from './light';

/** Since when a red branch is red; nothing for another one. */
export function RedSince({ light }: { readonly light: Light | undefined }) {
  const { t } = useI18n();
  if (light === undefined || !light.red) return null;
  return (
    <span className="block text-xs text-gray-700" data-testid="repos.red-since" data-branch={light.branch}>
      {t('repos.light.since')} <TimeLabel at={Date.parse(light.since)} testId="repos.red-since.time" />
    </span>
  );
}

/** The filters of the address that choose among the red branches. */
export const RED_KEYS = [EVIDENCE_KEYS.branch, EVIDENCE_KEYS.cause];

/** The red branches the filters leave: by the hub's verdict, with the chosen causes, and by their checks alone. */
export interface Red {
  readonly judged: readonly Light[];
  readonly unjudged: readonly Branch[];
}

export function redOf(row: Pick<RepoRow, 'branches' | 'lights'>, values: Readonly<Record<string, string>>): Red {
  const branch = values[EVIDENCE_KEYS.branch];
  const kind = values[EVIDENCE_KEYS.cause];
  const judged = row.lights
    .filter((light) => light.red && (!branch || light.branch === branch))
    .map((light) => ({ ...light, causes: light.causes.filter((cause) => !kind || cause.kind === kind) }))
    .filter((light) => !kind || light.causes.length > 0);
  const unjudged = BRANCHES.filter(
    (name) =>
      !kind &&
      (!branch || name === branch) &&
      row.branches[name] === 'failure' &&
      !row.lights.some((light) => light.branch === name),
  );
  return { judged, unjudged };
}

/** Each red branch with since when it is red and its causes, or that its checks failed and no verdict is there yet. */
export function Verdicts({ red }: { readonly red: Red }) {
  const { t } = useI18n();
  if (red.judged.length + red.unjudged.length === 0) return null;
  return (
    <ul className="space-y-3 text-sm" data-testid="repos.verdicts">
      {red.judged.map((light) => (
        <li key={light.branch} className="space-y-1" data-testid="repos.verdict" data-branch={light.branch}>
          <p>
            <strong>{light.branch}</strong> <span className="text-red-800">{t('repos.ci.failure')}</span>{' '}
            {t('repos.light.since')} <TimeLabel at={Date.parse(light.since)} testId="repos.verdict.since" />
          </p>
          {light.causes.map((cause) => (
            <p key={cause.kind} className="text-gray-700" data-testid="repos.verdict.cause" data-kind={cause.kind}>
              {t(`repos.cause.${cause.kind}`)}
              {cause.reason !== null && <> – {t(`repos.reason.${cause.reason}`)}</>}, {t('repos.light.since')}{' '}
              <TimeLabel at={Date.parse(cause.since)} testId="repos.verdict.cause.since" />
            </p>
          ))}
        </li>
      ))}
      {red.unjudged.map((branch) => (
        <li key={branch} data-testid="repos.verdict.unjudged" data-branch={branch}>
          <strong>{branch}</strong> <span className="text-red-800">{t('repos.ci.failure')}</span>{' '}
          <span className="text-gray-700">{t('repos.evidence.unjudged')}</span>
        </li>
      ))}
    </ul>
  );
}
