// The landing page "Pull requests" of a workgroup (KOR-48, ADR-084 sections 1-3, 06-web.md section 5.6), a calm page
// (rule E-70, ADR-796, calm pages WP-6): `/o/:org/pulls` (the default workgroup) and `/o/:org/w/:wg/pulls`. What a
// person sees who opens "Pull requests":
//
// - the heading with the workgroup's name, one sentence what the page lists, and for users who may write in the
//   workgroup the one control "Link a pull request", which opens the form (`LinkForm`: the address and the task, chosen
//   with a search over the titles) in a dialog;
// - the level bar with every workgroup the user reads (decrypted names, the default workgroup first), when there are
//   several;
// - the summary (C14): the open pull requests of the workgroup, those with a conflict the platform keeps, those whose
//   conflict was not told or whose state was not read past the bound (ADR-608), those whose auto-merge waits (ADR-695)
//   and those older than 24 hours (PR-AGE-RESPONSIBLE; "should be 0", in the bad tone when any) – the hub's figures
//   over every open link (`counts` of the first page, read anew after a link or an unlink on the page), each a link to
//   the full list with that filter set. The client counts nothing itself: from a hub before `counts` the figures are
//   '–';
// - directly below the figures, while the hub sends them (`stale_people`, feature `pulls_stale_by_person`,
//   PR-STALE-BY-PERSON) and any pull request is older than 24 hours: "By responsible person", closed until asked for
//   (C6, `?people=1` opens it), a compact table "person - number" of the first ten in the hub's order whose numbers add
//   up to the figure, each person a link to the full list filtered to their old pull requests, and "Show all {n}" to the
//   sub-page of every person when there are more (`StalePeople`, `PullsPeopleScreen`);
// - the ten pull requests that need a person first (`byNeed`: a conflict, then past the bound, a stopped auto-merge, a
//   state not known yet, then the clean ones; the hub's order, newest first, within each), one calm row each
//   (`PullRow`), then "Show all {n}" to the full list (`PullsAllScreen`) – the rows of the overview are the first rows
//   of the full list in its default order (ADR-796: the overview is the beginning of the list);
// - "Merged, reviews or fixes pending" (ADR-1153): the way to the sub-page of the merged pull requests whose merge
//   left reviews or fixes owed (`PullsObligationsScreen`), which the open list never holds;
// - "Who worked on a pull request?" (ADR-650, `InvolvedLookup`) closed until asked for (C6): for any pasted address,
//   also of a pull request without a link, one read answers who is responsible – the task and the person across every
//   workgroup the user reads (PR-LIST-OPEN) – and who worked on it.
//
// Only the ten rows on the screen read their state through a device (one request for them, `core/pulls/status.ts`).
import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { byNeed } from '../../../core/pulls/order';
import type { PullCounts } from '../../../core/pulls/state';
import { Disclosure } from '../../calm/Disclosure';
import { type Figure, Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import { LinkForm } from '../../pulls/LinkForm';
import { InvolvedLookup } from '../../pulls/Involved';
import { type LinkEntry, linkKey, LinkRow, LinkState, useLinks } from '../../pulls/LinkList';
import { Sheet } from '../../responsive/Sheet';
import { Unlocking } from '../../unlock/Unlocking';
import { BUTTON } from '../members/ActionDialog';
import { Levels, type PullsScope, ScopeGate, useLocked } from './parts';
import { StalePeople } from './StalePeople';

const FIGURE_LINK =
  '-my-1 inline-flex min-h-11 min-w-11 items-center underline decoration-gray-400 underline-offset-4 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

export function PullsScreen() {
  return <ScopeGate>{(scope) => <Landing key={scope.wg} scope={scope} />}</ScopeGate>;
}

/** "Link a pull request": the one control that opens the form in a dialog (C11: a control, not a standing form). */
function LinkControl({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="flex min-h-11 shrink-0 items-center self-start rounded border border-blue-700 px-4 text-blue-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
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
  // the hub's figures over every open link of the workgroup (the client counts nothing itself; a hub before them
  // sends none and the figures stay '–')
  const counts = list.counts;
  // the hub has a further page: the loaded rows are not the whole list
  const partial = list.nextCursor !== null;
  const all = scope.path(wg, true);
  const figure = (id: keyof PullCounts, query: string): Figure => ({
    id,
    label: t(`pulls.summary.${id}`),
    value:
      counts === undefined ? (
        '–'
      ) : (
        <Link className={FIGURE_LINK} to={`${all}${query}`} data-testid={`pulls.summary.link.${id}`}>
          {formatNumber(counts[id], locale)}
        </Link>
      ),
    // a conflict and a pull request older than 24 hours need a person; the latter should never be there at all
    ...((id === 'conflict' || id === 'stale') && counts !== undefined && counts[id] > 0 && { tone: 'bad' as const }),
    ...(id === 'stale' && { hint: t('pulls.summary.stale.goal') }),
  });
  return (
    <main
      className="mx-auto flex w-full min-w-0 max-w-6xl flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="pulls.screen"
      data-wg={wg}
    >
      <div className="flex flex-col justify-between gap-x-4 gap-y-2 md:flex-row md:items-start">
        <div className="flex min-w-0 flex-col gap-1">
          <h1
            className="text-[26px] leading-8 font-bold [overflow-wrap:anywhere] tracking-tight"
            data-testid="pulls.title"
          >
            {t('pulls.title', { wg: scope.wgName(wg) })}
          </h1>
          <p className="text-sm text-gray-700">{t('pulls.intro')}</p>
        </div>
        {/* no link while the workgroup is being unlocked: a link is sealed with the key of its current epoch */}
        {writer && !locked && <LinkControl scope={scope} />}
      </div>
      <Levels scope={scope} />
      <Unlocking org={org} wg={wg}>
        <Overview
          figures={[
            figure('open', ''),
            figure('conflict', '?state=conflict'),
            figure('untold', '?state=untold'),
            figure('waiting', '?auto=waiting'),
            figure('stale', '?age=stale'),
          ]}
          testId="pulls.summary"
          total={entries.length}
          limit={OVERVIEW_LIMIT}
          {...(partial ? { remainder: { label: t('pulls.show-all.more'), to: all } } : { allTo: all })}
        >
          {list.stalePeople !== undefined && list.stalePeople.length > 0 && (
            <StalePeople org={org} people={list.stalePeople} all={all} every={scope.path(wg, 'people')} />
          )}
          <LinkState links={links} empty={t('pulls.empty')} />
          {entries.length > 0 && (
            <OverviewList
              items={entries}
              getKey={linkKey}
              Row={LinkRow}
              label={t('pulls.list.label')}
              testId="pulls.list"
            />
          )}
        </Overview>
        {/* a merged pull request is no open one: those whose merge left reviews or fixes owed have their own list */}
        <Link
          className={`${FIGURE_LINK} self-start text-sm text-blue-800`}
          to={scope.path(wg, 'obligations')}
          data-testid="pulls.obligations.link"
        >
          {t('pulls.obligations.link')}
        </Link>
        <Disclosure summary={t('pulls.involved.lookup')} testId="pulls.lookup">
          <InvolvedLookup org={org} wg={wg} />
        </Disclosure>
      </Unlocking>
    </main>
  );
}
