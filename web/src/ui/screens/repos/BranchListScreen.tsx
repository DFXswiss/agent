// Everything behind the red branches of one core repository (ADR-4679; 06-web.md section 12.3c, C3 and C4):
// `/o/:org/repos/:owner/:name/branches`, the list page of the card "State of the branches" (`light.tsx`), which shows ten
// of each list and leads here with its branch, its cause and its kind as filters. One row is a red check, a row of the
// lists of test runs and response times or a pull request in question; above them stands the repair of each cause
// (`Repairs`, ADR-4983). The page reads the summary of this one repository
// with `evidence=all` and again on every live frame `pulls` of the org (`useSummary`); search, filters and order are over
// rows that are all here. Above them stands the verdict on each red branch the filters leave (`verdicts.tsx`), or that its
// checks failed while there is none, also where nothing is behind it, so the page never reads as if a red branch were
// none, nor as if a green one were red.
import '../../../core/i18n/lazy/repos';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { CAUSES, EVIDENCE, type Evidence, evidenceOf, type Light } from '../../../core/repos/light';
import { BRANCHES } from '../../../core/repos/overview';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { useUrlFilters } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useSummary } from './hooks';
import { EVIDENCE_KEYS } from './light';
import { repoPath, Status } from './parts';
import { Repairs } from './repair';
import { RED_KEYS, redOf, Verdicts } from './verdicts';

type Item = Evidence & { readonly repo: string };

const keyOf = (item: Item): string => item.id;
/** A pull request is found by `#12` as well as by `12`. */
const textOf = (item: Item): string => (item.what === 'pulls' ? `#${item.name}` : item.name);
const matches = (item: Item, values: Readonly<Record<string, string>>): boolean =>
  (!values[EVIDENCE_KEYS.branch] || item.branch === values[EVIDENCE_KEYS.branch]) &&
  (!values[EVIDENCE_KEYS.cause] || item.cause === values[EVIDENCE_KEYS.cause]) &&
  (!values[EVIDENCE_KEYS.what] || item.what === values[EVIDENCE_KEYS.what]);

function EvidenceLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm"
      data-testid="repos.evidence"
      data-branch={item.branch}
      data-what={item.what}
    >
      {item.what === 'pulls' ? (
        <a
          className="inline-flex min-h-11 items-center font-medium text-blue-800 underline md:min-h-0"
          href={`https://github.com/${item.repo}/pull/${item.name}`}
          target="_blank"
          rel="noreferrer"
        >
          #{item.name}
        </a>
      ) : (
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{item.name}</span>
      )}
      <span className="text-gray-700">{t(`repos.evidence.what.${item.what}`)}</span>
      <span className="text-gray-700">{item.branch}</span>
      {item.cause !== null && <span className="text-gray-700">{t(`repos.cause.${item.cause}`)}</span>}
    </div>
  );
}

/** The rows of the lists the hub counts but does not keep by name: how many it names and how many there are. */
function Capped({ lights }: { readonly lights: readonly Light[] }) {
  const { t, locale } = useI18n();
  const cut = lights.flatMap((light) => light.causes).filter((cause) => cause.entriesTotal > cause.entries.length);
  const [first] = cut;
  if (first === undefined) return null;
  return (
    <p className="text-sm text-gray-700" data-testid="repos.evidence.capped">
      {t('repos.evidence.capped', {
        count: formatNumber(first.entries.length, locale),
        total: formatNumber(first.entriesTotal, locale),
      })}
    </p>
  );
}

function Every({ org, repo }: { readonly org: string; readonly repo: string }) {
  const { t } = useI18n();
  const { status, reload } = useSummary(org, { repo, limit: 1, evidence: true });
  const ready = status.kind === 'ready';
  const row = ready ? status.summary.repos[0] : undefined;
  const lights = row?.lights ?? [];
  const items = evidenceOf(lights).map((item) => ({ ...item, repo }));
  const { values } = useUrlFilters(RED_KEYS);
  const red = row === undefined ? { judged: [], unjudged: [] } : redOf(row, values);
  const isRed = red.judged.length + red.unjudged.length > 0;
  // only what the filters leave: what the hub leaves out of another branch or cause makes this list no less complete
  const capped = red.judged.some((light) => light.causes.some((cause) => cause.entriesTotal > cause.entries.length));
  // nothing is behind the red branches the filters leave, whatever is behind another one: the page says so in the words
  // for it and not that no entry matches (`FullListPage` says that of a list that holds items)
  const bare =
    isRed &&
    evidenceOf(red.judged).length === 0 &&
    red.judged.every((light) => light.causes.every((cause) => cause.entriesTotal === 0));
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: EVIDENCE_KEYS.branch,
        label: t('repos.evidence.filter.branch'),
        options: BRANCHES.map((name) => ({ value: name, label: name })),
      },
      {
        key: EVIDENCE_KEYS.cause,
        label: t('repos.evidence.filter.cause'),
        options: CAUSES.map((kind) => ({ value: kind, label: t(`repos.cause.${kind}`) })),
      },
      {
        key: EVIDENCE_KEYS.what,
        label: t('repos.evidence.filter.what'),
        options: EVIDENCE.map((what) => ({ value: what, label: t(`repos.evidence.what.${what}`) })),
      },
    ],
    [t],
  );
  const sorts = useMemo(
    (): readonly SortDef<Item>[] => [
      { id: 'cause', label: t('repos.evidence.sort.cause'), compare: asGiven },
      {
        id: 'name',
        label: t('repos.all.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }),
      },
    ],
    [t],
  );
  return (
    <FullListPage<Item>
      title={t('repos.evidence.title', { repo })}
      back={{ to: repoPath(org, repo), label: repo }}
      listId="repos.branches"
      items={bare ? [] : items}
      getKey={keyOf}
      Row={EvidenceLine}
      text={textOf}
      searchLabel={t('repos.evidence.search')}
      sorts={sorts}
      filters={filters}
      matches={matches}
      incomplete={capped}
      ready={ready}
      {...(isRed && {
        intro: (
          <>
            <Verdicts red={red} />
            <Repairs org={org} repo={repo} lights={red.judged} />
            <Capped lights={red.judged} />
          </>
        ),
      })}
      empty={
        ready ? (
          <p className="text-sm text-gray-600" data-testid="repos.evidence.empty">
            {t(isRed ? 'repos.evidence.none' : 'repos.evidence.empty')}
          </p>
        ) : (
          <Status status={status} reload={reload} />
        )
      }
      testId="repos.evidence.all"
    />
  );
}

export function BranchListScreen() {
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  return <Every org={org} repo={`${owner}/${name}`} />;
}
