// What holds a release pull request, in plain words (ADR-2895): the hub names the reasons as codes (`Hold`), this module
// says each kind in one line, all items of the release gate in the last one, so a card never has more than ten entries
// (C3); a count of a list links to exactly the rows it counts on staging. An item of the gate this page has no words
// for keeps its own name and its state, so none is left out.
import { Link } from 'react-router-dom';
import type { Hold, Release } from '../../../core/github/owner';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';
import { entriesPath, LINK, listKey, TOUCH, useCount } from './parts';

/** The items of the release gate with words of their own; every other one is named as it is. */
const GATE_ITEMS: Readonly<Record<string, string>> = {
  'light checks': 'light',
  'heavy test runs': 'heavy',
  'heavy results': 'heavy',
  'Full-stack E2E': 'e2e',
  'release review': 'review',
  'Cloudflare security review': 'security',
  'response times': 'times',
  'release gate': 'gate',
};
const GATE_STATES = new Set(['failed', 'missing', 'running']);

interface Line {
  readonly key: string;
  readonly text: string;
  readonly to?: string;
}

/** The lines of one reason. A row that never ran is due as well: where every due row never ran, only that is said. */
function useLines(): (owner: string, org: string, repo: string, base: string, hold: Hold) => readonly Line[] {
  const { t } = useI18n();
  const count = useCount();
  return (owner, org, repo, base, hold) => {
    switch (hold.kind) {
      case 'checks':
        return (['red', 'running'] as const)
          .filter((name) => hold[name] > 0)
          .map((name) => ({
            key: `checks.${name}`,
            text: count(`github-owner.hold.checks.${name}`, hold[name], true),
          }));
      case 'entries': {
        const key = listKey(hold.list);
        return (['red', 'due', 'never', 'invalid'] as const)
          .filter((name) => hold[name] > 0 && !(name === 'due' && hold.due === hold.never))
          .map((name) => ({
            key: `${key}.${name}`,
            text: count(`github-owner.hold.${key}.${name}`, hold[name], true),
            to: entriesPath(owner, { page: hold.list, org, repo, branch: 'staging', state: name }),
          }));
      }
      case 'list':
        return [{ key: `list.${hold.list}`, text: t(`github-owner.hold.list.${listKey(hold.list)}`) }];
      case 'gate': {
        const item = GATE_ITEMS[hold.item];
        const text =
          item !== undefined && GATE_STATES.has(hold.state)
            ? t(`github-owner.hold.gate.${item}.${hold.state}`)
            : t('github-owner.hold.gate.other', { item: hold.item, state: t(`github-owner.state.${hold.state}`) });
        return [{ key: `gate.${hold.item}`, text }];
      }
      default:
        return [{ key: hold.kind, text: t(`github-owner.hold.${hold.kind}`, { base }) }];
    }
  };
}

/** One open release pull request with what holds it. */
export function ReleaseLines(props: {
  readonly owner: string;
  readonly org: string;
  readonly repo: string;
  readonly release: Release;
  readonly pullPath: string;
}) {
  const { owner, org, repo, release, pullPath } = props;
  const { t } = useI18n();
  const lines = useLines();
  const said = (holds: readonly Hold[]) => holds.flatMap((hold) => lines(owner, org, repo, release.base, hold));
  const found = [
    ...release.holds.filter((hold) => hold.kind !== 'gate').map((hold) => said([hold])),
    said(release.holds.filter((hold) => hold.kind === 'gate')),
  ].filter((group) => group.length > 0);
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="github-owner.release" data-number={release.number}>
      <Link
        className={`${LINK} ${TOUCH} -mt-3 self-start text-sm md:mt-0 font-medium`}
        to={pullPath}
        title={release.title}
      >
        {t('github-owner.release.pull', { number: String(release.number), head: release.head, base: release.base })}
      </Link>
      {found.length === 0 ? (
        <StateLabel label={t('github-owner.release.free')} tone="good" wrap testId="github-owner.release.free" />
      ) : (
        <ul className="flex min-w-0 flex-col gap-1 text-sm">
          {found.map((group) => (
            <li key={group[0]!.key} className="flex min-w-0 flex-wrap items-center gap-x-4">
              {group.map((line) => (
                <span
                  key={line.key}
                  className="min-w-0 [overflow-wrap:anywhere]"
                  data-testid="github-owner.hold"
                  data-key={line.key}
                >
                  {line.to === undefined ? (
                    line.text
                  ) : (
                    <Link className={`${LINK} ${TOUCH}`} to={line.to}>
                      {line.text}
                    </Link>
                  )}
                </span>
              ))}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
