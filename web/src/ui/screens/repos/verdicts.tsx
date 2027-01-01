// The verdict of the hub on a red branch in a few words (ADR-4679): since when it is red, in the tables of the
// repositories, and with its causes above the list of everything behind the red branches (`BranchListScreen`). It stands
// there whether or not a check, a row or a pull request is behind the branch: a run that never ended names none.
import type { Light } from '../../../core/repos/light';
import { TimeLabel } from '../../calm/TimeLabel';
import { useUrlFilters } from '../../calm/useQuery';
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

const KEYS = [EVIDENCE_KEYS.branch, EVIDENCE_KEYS.cause];

/** Each red branch of the chosen branch and cause with since when it is red and its causes. */
export function Verdicts({ lights }: { readonly lights: readonly Light[] }) {
  const { t } = useI18n();
  const { values } = useUrlFilters(KEYS);
  const branch = values[EVIDENCE_KEYS.branch];
  const kind = values[EVIDENCE_KEYS.cause];
  const shown = lights
    .filter((light) => light.red && (!branch || light.branch === branch))
    .map((light) => ({ ...light, causes: light.causes.filter((cause) => !kind || cause.kind === kind) }))
    .filter((light) => !kind || light.causes.length > 0);
  if (shown.length === 0) return null;
  return (
    <ul className="space-y-3 text-sm" data-testid="repos.verdicts">
      {shown.map((light) => (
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
    </ul>
  );
}
