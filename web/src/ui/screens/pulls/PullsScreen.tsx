// The landing page "Pull requests" of a workgroup (KOR-48, ADR-084 sections 1-3, 06-web.md section 5.6), a calm page
// (rule E-70, ADR-796, calm pages WP-6) in the DFX Work design (the prototype's `pullsPage`): `/o/:org/w/:wg/pulls`, a
// secondary page of the one entry "Pull Requests" whose landing page `/o/:org/pulls` links the default workgroup's
// (ADR-1516 section 5). What a person sees who opens it:
//
// - the head "Pull requests" with, for users who may write in the workgroup, the primary control "Link a pull
//   request", which opens the form (`LinkForm`: the address and the task, chosen with a search over the titles) in a
//   dialog, and "All pull requests", the full list;
// - the workgroups the user reads as the design's tabs (decrypted names, the default workgroup first), when there are
//   several;
// - the card "Pull requests" with the summary as the design's ring tiles (C14): the open pull requests of the
//   workgroup, those with a conflict the platform keeps, those whose conflict was not told or whose state was not read
//   past the bound (ADR-608), those whose auto-merge waits (ADR-695) and those older than 24 hours
//   (PR-AGE-RESPONSIBLE; "should be 0", in the bad tone when any) – the hub's figures over every open pull request of
//   the workgroup, its counted link only (PR-LINK-SAME; `counts` of the first page, read anew after a link or an
//   unlink on the page), each a link to the full list with that filter set. The client counts nothing itself: from a hub before `counts` the figures are '–'. Below them, while the hub
//   sends them (`stale_people`, feature `pulls_stale_by_person`, PR-STALE-BY-PERSON) and any pull request is older
//   than 24 hours: "By responsible person", closed until asked for (C6, `?people=1` opens it) (`StalePeople`,
//   `PullsPeopleScreen`);
// - the design's filter card: the search, the state and the order of the full list; each applies on change and leads
//   to the full list with it (the landing page shows its first rows only, ADR-796);
// - the card table of the ten pull requests that need a person first (`byNeed`: a conflict, then past the bound, a
//   stopped auto-merge, a state not known yet, then the clean ones; the hub's order, newest first, within each), one
//   row each (`PullRow` under `PullHead`), then "Show all {n}" to the full list (`PullsAllScreen`) and "Merged, reviews
//   or fixes pending" (ADR-1153) to the sub-page of the merged pull requests whose merge left reviews or fixes owed
//   (`PullsObligationsScreen`), which the open list never holds;
// - the card "Who worked on a pull request?" (ADR-650, `InvolvedLookup`): for any pasted address, also of a pull
//   request without a link, one read answers who is responsible – the task and the person across every workgroup the
//   user reads (PR-LIST-OPEN) – and who worked on it;
// - only for a person with a live release grant of DFXswiss/agent into `main` here, the card "Production release"
//   (`ReleaseCard`): the first-use entry of the one-step release, whose dialog sets up the person's two approval keys
//   in two steps, also while no release pull request is open.
//
// Only the ten rows on the screen read their state through a device (one request for them, `core/pulls/status.ts`).
import { type FormEvent, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate } from 'react-router-dom';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { byNeed, STATE_FILTERS } from '../../../core/pulls/order';
import type { PullCounts } from '../../../core/pulls/state';
import { Card } from '../../calm/Card';
import { type Figure, Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { LinkForm } from '../../pulls/LinkForm';
import { InvolvedLookup } from '../../pulls/Involved';
import { type LinkEntry, linkKey, LinkRow, LinkState, useLinks } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { ReleaseCard } from '../../release/ReleaseCard';
import { Sheet } from '../../responsive/Sheet';
import { Unlocking } from '../../unlock/Unlocking';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { Levels, type PullsScope, ScopeGate, useLocked } from './parts';
import { StalePeople } from './StalePeople';

const FIGURE_LINK =
  'after:absolute after:inset-0 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';
const FIELD = 'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white px-3 text-sm md:min-h-10';
const FIELD_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';

/** The ring of a tile: what needs a person in the bad tone, what waits in the warn tone. */
export const FIGURE_RING: Readonly<Record<keyof PullCounts, Tone>> = {
  open: 'busy',
  conflict: 'bad',
  untold: 'warn',
  waiting: 'warn',
  stale: 'bad',
};

export function PullsScreen() {
  return <ScopeGate>{(scope) => <Landing key={scope.wg} scope={scope} />}</ScopeGate>;
}

/** "Link a pull request": the one control that opens the form in a dialog (C11: a control, not a standing form); the
 *  one page "Pull Requests" (ADR-1516 section 9) shows the same control. */
export function LinkControl({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={PRIMARY}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="pulls.link.open"
      >
        {t('pulls.link.title')}
      </button>
      {open &&
        createPortal(
          <Sheet title={t('pulls.link.title')} testId="pulls.link.sheet" onClose={() => setOpen(false)}>
            <LinkForm org={scope.org} wg={scope.wg} framed={false} />
            <button
              type="button"
              className={`${BUTTON} self-start`}
              onClick={() => setOpen(false)}
              data-testid="pulls.link.close"
            >
              {t('pulls.link.close')}
            </button>
          </Sheet>,
          document.body,
        )}
    </>
  );
}

/** The design's filter card of the landing page: the search, the state and the order of the full list `all`; a
 *  choice applies on change (the search on Enter) and opens the full list with it. */
function Filters({ all }: { readonly all: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [text, setText] = useState('');
  const search = (event: FormEvent) => {
    event.preventDefault();
    const query = text.trim();
    navigate(query === '' ? all : `${all}#${new URLSearchParams({ [SEARCH_KEY]: query }).toString()}`);
  };
  const open = (key: string, value: string) => {
    if (value !== '') navigate(`${all}?${new URLSearchParams({ [key]: value }).toString()}`);
  };
  return (
    <Card testId="pulls.filters">
      <form
        role="search"
        aria-label={t('pulls.filters')}
        className="flex min-w-0 flex-wrap items-end gap-4 p-4"
        onSubmit={search}
      >
        <label className={`${FIELD_LABEL} basis-80 grow-[2]`}>
          {t('pulls.all.search')}
          <input
            type="search"
            className={FIELD}
            value={text}
            onChange={(event) => setText(event.target.value)}
            data-testid="pulls.filter.search"
          />
        </label>
        <label className={`${FIELD_LABEL} basis-40 grow`}>
          {t('pulls.filter.state')}
          <select
            className={FIELD}
            value=""
            onChange={(event) => open('state', event.target.value)}
            data-testid="pulls.filter.state"
          >
            <option value="">{t('pulls.filter.all')}</option>
            <option value={STATE_FILTERS[0]}>{t(`pulls.filter.state.${STATE_FILTERS[0]}`)}</option>
            <option value={STATE_FILTERS[1]}>{t(`pulls.filter.state.${STATE_FILTERS[1]}`)}</option>
            <option value={STATE_FILTERS[2]}>{t(`pulls.filter.state.${STATE_FILTERS[2]}`)}</option>
            <option value={STATE_FILTERS[3]}>{t(`pulls.filter.state.${STATE_FILTERS[3]}`)}</option>
            <option value={STATE_FILTERS[4]}>{t(`pulls.filter.state.${STATE_FILTERS[4]}`)}</option>
          </select>
        </label>
        <label className={`${FIELD_LABEL} basis-40 grow`}>
          {t('pulls.filter.sort')}
          <select
            className={FIELD}
            value=""
            onChange={(event) => open(SORT_KEY, event.target.value)}
            data-testid="pulls.filter.sort"
          >
            <option value="">{t('pulls.sort.need')}</option>
            <option value="newest">{t('pulls.sort.newest')}</option>
            <option value="oldest">{t('pulls.sort.oldest')}</option>
          </select>
        </label>
      </form>
    </Card>
  );
}

function Landing({ scope }: { readonly scope: PullsScope }) {
  const { t, locale } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens (Review 2, defect 1)
  const links = useLinks(org, wg, null, !locked);
  const { list, items } = links;
  const entries = useMemo(
    () =>
      byNeed(
        items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
        (entry) => entry.link,
      ),
    [items, org, writer],
  );
  // the hub's figures over every open pull request of the workgroup, its counted link only (PR-LINK-SAME; the client
  // counts nothing itself; a hub before them sends none and the figures stay '–')
  const counts = list.counts;
  // the hub has a further page: the loaded rows are not the whole list
  const partial = list.nextCursor !== null;
  const all = scope.path(wg, true);
  const figure = (id: keyof PullCounts, query: string): Figure => ({
    id,
    label: t(`pulls.summary.${id}`),
    ring: FIGURE_RING[id],
    value:
      counts === undefined ? (
        '–'
      ) : (
        // the whole tile is the link to the full list with its filter
        <Link className={FIGURE_LINK} to={`${all}${query}`} data-testid={`pulls.summary.link.${id}`}>
          {formatNumber(counts[id], locale)}
        </Link>
      ),
    // a conflict and a pull request older than 24 hours need a person; the latter should never be there at all
    ...((id === 'conflict' || id === 'stale') && counts !== undefined && counts[id] > 0 && { tone: 'bad' as const }),
    ...(id === 'stale' && { hint: t('pulls.summary.stale.goal') }),
  });
  const more = partial || entries.length > OVERVIEW_LIMIT;
  return (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('pulls.heading')} testId="pulls.info">
              {t('pulls.intro')}
            </Info>
          }
          title={t('pulls.heading')}
          testId="pulls"
          tools={
            <>
              {/* no link while the workgroup is being unlocked: a link is sealed with the key of its current epoch */}
              {writer && !locked && <LinkControl scope={scope} />}
              <Link className={BUTTON} to={all} data-testid="pulls.all.open">
                {t('pulls.all.open')}
              </Link>
            </>
          }
        />
      }
      testId="pulls.screen"
      data={{ 'data-wg': wg }}
    >
      <Levels scope={scope} />
      <Unlocking org={org} wg={wg}>
        <Card title={t('pulls.heading')} testId="pulls.tiles">
          <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
            <Overview
              figures={[
                figure('open', ''),
                figure('conflict', '?state=conflict'),
                figure('untold', '?state=untold'),
                figure('waiting', '?auto=waiting'),
                figure('stale', '?age=stale'),
              ]}
              testId="pulls.summary"
            />
            {list.stalePeople !== undefined && list.stalePeople.length > 0 && (
              <StalePeople org={org} people={list.stalePeople} all={all} every={scope.path(wg, 'people')} />
            )}
          </div>
        </Card>
        <Filters all={all} />
        <Card title={t('pulls.heading')} {...(!partial && { count: entries.length })} testId="pulls.table">
          <div className="flex min-w-0 flex-col gap-2">
            {(list.status !== 'ready' || entries.length === 0) && (
              <div className="px-4 pb-4">
                <LinkState links={links} empty={t('pulls.empty')} />
              </div>
            )}
            {entries.length > 0 && (
              <div className="min-w-0 border-t border-gray-200">
                <PullHead />
                <OverviewList
                  items={entries}
                  getKey={linkKey}
                  Row={LinkRow}
                  label={t('pulls.list.label')}
                  framed={false}
                  testId="pulls.list"
                />
              </div>
            )}
          </div>
          <div
            className="flex min-w-0 flex-wrap gap-x-6 border-t border-gray-200 px-4 py-2"
            data-testid="pulls.summary.more"
          >
            {more &&
              (partial ? (
                <Link className={MORE_LINK} to={all} data-testid="pulls.summary.remainder">
                  {t('pulls.show-all.more')}
                </Link>
              ) : (
                <Link className={MORE_LINK} to={all} data-testid="pulls.summary.show-all" data-total={entries.length}>
                  {t('calm.overview.show-all', { count: formatNumber(entries.length, locale) })}
                </Link>
              ))}
            {/* a merged pull request is no open one: those whose merge left reviews or fixes owed have their own list */}
            <Link className={MORE_LINK} to={scope.path(wg, 'obligations')} data-testid="pulls.obligations.link">
              {t('pulls.obligations.link')}
            </Link>
          </div>
        </Card>
        <Card title={t('pulls.involved.lookup')} testId="pulls.lookup">
          <div className="px-4 pb-4">
            <InvolvedLookup org={org} wg={wg} />
          </div>
        </Card>
        {/* the entry of the one-step production release, also without an open release pull request */}
        <ReleaseCard wg={wg} />
      </Unlocking>
    </Page>
  );
}
