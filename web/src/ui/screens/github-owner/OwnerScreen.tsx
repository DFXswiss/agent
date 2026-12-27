// The overview page of a GitHub owner (ADR-2895, a calm page of ADR-796): `/github/:owner` on this origin, in any case
// and with or without a slash at its end.
//
// - The head names the owner with "On GitHub", then the seven figures of its maintained repositories, each a link to
//   the rows it counts, a dash where the hub has no data, and one line how many repositories are not up to date.
// - The ignored test runs and endpoints, the soonest expiry first, at most eight with "Show all" to their sub-page; an
//   entry nobody repairs is marked.
// - One card per repository: its pull requests by state, the CI of its branches, its open release pull requests with
//   what holds them in plain words (`holds.tsx`), its test runs and endpoints of `develop` with what expires soon, and
//   the age of all of it.
//
// It reads only the Agent API (`core/github/owner.ts`), in every organization of the user, and again on the live frame
// `pulls` of one of them; it computes no figure. An owner without a repository the user may see, and one of an
// organization the user is no member of, read the same.
import '../../../core/i18n/lazy/github-owner';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import {
  type Entry,
  type EntryFilter,
  LISTS,
  type ListFile,
  type ListName,
  type OwnerOutcome,
  type OwnerPage,
  readOwner,
  type OwnerRepo,
  PULL_STATES,
  type PullState,
  TESTS,
  TIMES,
  type Total,
} from '../../../core/github/owner';
import { formatNumber } from '../../../core/i18n';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { type Figure, Overview } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ERROR_LINK, ErrorLayout } from '../errors/ErrorLayout';
import { APP_START } from '../login/StartRedirect';
import { BUTTON } from '../members/ActionDialog';
import { ReleaseLines } from './holds';
import {
  bareName,
  entriesPath,
  Expiry,
  FileNote,
  LINK,
  listKey,
  ownerPath,
  ReadAt,
  RepoLink,
  TargetLabel,
  TOUCH,
  useCount,
  useResult,
} from './parts';

const CI_TONE = { success: 'good', failure: 'bad', pending: 'busy', none: 'neutral' } as const;
const PULL_TONE: Readonly<Record<PullState, Tone>> = {
  ready: 'good',
  review: 'busy',
  red: 'bad',
  conflict: 'bad',
  progress: 'neutral',
};

/** The organizations of the user as one text, null until the profile is known. */
export function useOrgs(): string | null {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  if (profile === null) return null;
  return meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
}

/** How often a live frame `pulls` of one of `orgs` arrived. */
export function useAnyChange(orgs: string | null): number {
  const { app } = useAppEnv();
  return useStore(
    (state) => (orgs ?? '').split(' ').reduce((sum, org) => sum + (state.repos.changes[org] ?? 0), 0),
    app.store,
  );
}

/** What the figures of the head count, as the address of the rows behind each (the repositories and the pull requests
 *  are the cards of the page itself). */
const BEHIND: Readonly<Partial<Record<Total, { readonly page: ListName | 'ignored'; readonly state?: EntryFilter }>>> =
  {
    ignored: { page: 'ignored' },
    tests_red: { page: TESTS, state: 'red' },
    tests_due: { page: TESTS, state: 'due' },
    times_due: { page: TIMES, state: 'due' },
    times_slow: { page: TIMES, state: 'slow' },
  };
const TONES: Readonly<Partial<Record<Total, Tone>>> = {
  tests_red: 'bad',
  tests_due: 'warn',
  times_due: 'warn',
  times_slow: 'bad',
};
/** The cards of the repositories of an organization: the page may show several of them. */
const reposId = (org: string): string => `repositories-${org}`;

function useFigures(page: OwnerPage): (names: readonly Total[]) => Figure[] {
  const { t, locale } = useI18n();
  return (names) =>
    names.map((id) => {
      const value = page.totals[id];
      const behind = BEHIND[id];
      const text = value === null ? null : formatNumber(value, locale);
      return {
        id,
        label: t(`github-owner.figure.${id}`),
        value:
          text === null ? (
            <>
              <span aria-hidden="true">{t('github-owner.unknown')}</span>
              <span className="sr-only">{t('github-owner.unknown.spoken')}</span>
            </>
          ) : (
            // the whole tile is the target, not only its number
            <Link
              className="hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 after:absolute after:inset-0"
              to={
                behind === undefined ? `#${reposId(page.org)}` : entriesPath(page.owner, { ...behind, org: page.org })
              }
            >
              {text}
            </Link>
          ),
        ...(value !== null && value > 0 && TONES[id] !== undefined && { tone: TONES[id] }),
      };
    });
}

/** How many repositories each kind of data is absent or old for, in one line under the figures. */
function Missing({ missing }: { readonly missing: OwnerPage['missing'] }) {
  const { t, locale } = useI18n();
  const count = useCount();
  const kinds = (['pulls', TESTS, TIMES] as const)
    .filter((kind) => missing[kind] > 0)
    .map((kind) => {
      const name = t(`github-owner.${kind === 'pulls' ? kind : listKey(kind)}`);
      return `${name} ${formatNumber(missing[kind], locale)}`;
    });
  if (missing.repos === 0 && kinds.length === 0) return null;
  return (
    <div className="text-xs text-gray-600" data-testid="github-owner.missing">
      {kinds.length > 0 && <p>{t('github-owner.missing.stale', { kinds: kinds.join(', ') })}</p>}
      {missing.repos > 0 && <p>{count('github-owner.missing.repos', missing.repos, true)}</p>}
    </div>
  );
}

/** Two columns of tiles fit up to 501 px: there the third tile of the first group takes its whole row. */
const TILES =
  'flex min-w-0 flex-col gap-2 px-4 pb-4 md:gap-4 max-[501px]:[&_dl>:last-child:nth-child(odd)]:col-span-full';

function Summary({ page }: { readonly page: OwnerPage }) {
  const { t } = useI18n();
  const figures = useFigures(page);
  return (
    <Card title={t('github-owner.summary')} testId="github-owner.summary">
      <div className={TILES}>
        <Overview figures={figures(['repos', 'pulls', 'ignored'])} testId="github-owner.overview" />
        <Overview
          figures={figures(['tests_red', 'tests_due', 'times_due', 'times_slow'])}
          testId="github-owner.lists"
        />
        <Missing missing={page.missing} />
      </div>
    </Card>
  );
}

/** How many of the ignored entries the hub sends (ten) the page shows: with one repository's card below them, more rows
 *  make it taller than criterion C2 allows a landing page (06-web.md section 12.3c). */
const IGNORED_SHOWN = 8;

/** The ignored entries, the soonest expiry first as the hub orders them. */
function Ignored({ page, now }: { readonly page: OwnerPage; readonly now: number }) {
  const { t } = useI18n();
  const result = useResult();
  const total = page.totals.ignored;
  const columns: Column<Entry>[] = [
    {
      id: 'entry',
      header: t('github-owner.column.entry'),
      kind: 'title',
      cell: (entry) => <span className="[overflow-wrap:anywhere]">{entry.entry}</span>,
    },
    { id: 'repo', header: t('github-owner.column.repo'), cell: (entry) => bareName(entry.repo) },
    {
      id: 'result',
      header: t('github-owner.column.result'),
      kind: 'status',
      cell: (entry) => {
        const found = result(entry);
        return <StateLabel label={found.text} tone={found.tone} />;
      },
    },
    {
      id: 'expires',
      header: t('github-owner.column.expires'),
      kind: 'time',
      cell: (entry) => (entry.ignoredUntil === null ? null : <Expiry at={entry.ignoredUntil} now={now} />),
    },
    {
      id: 'target',
      header: t('github-owner.column.target'),
      cell: (entry) => <TargetLabel org={page.org} entry={entry} />,
    },
  ];
  return (
    <Card
      title={t('github-owner.ignored.title')}
      count={total}
      info={
        <Info topic={t('github-owner.ignored.title')} testId="github-owner.ignored.info">
          {t('github-owner.ignored.info')}
        </Info>
      }
      testId="github-owner.ignored"
    >
      <div className="border-t border-gray-200">
        <ResponsiveTable<Entry>
          label={t('github-owner.ignored.title')}
          columns={columns}
          rows={page.ignored.slice(0, IGNORED_SHOWN)}
          getKey={(entry) => `${entry.repo} ${entry.list} ${entry.entry}`}
          empty={t(total === null ? 'github-owner.ignored.unknown' : 'github-owner.ignored.empty')}
          testId="github-owner.ignored.table"
        />
      </div>
      <div className="px-4">
        <Overview
          total={total ?? 0}
          limit={IGNORED_SHOWN}
          allTo={entriesPath(page.owner, { page: 'ignored', org: page.org })}
          testId="github-owner.ignored.all"
        />
      </div>
    </Card>
  );
}

/** One line of a repository's card: what it is about, then its facts. Facts that are `links` are higher than their text
 *  on the phone; the space above their text stands over the label's line there, not below it. */
function Facts(props: { label: string; children: ReactNode; testId: string; links?: boolean }) {
  const { label, children, testId, links = false } = props;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1 sm:grid-cols-[120px_minmax(0,1fr)] sm:gap-4" data-testid={testId}>
      <dt className="text-sm text-gray-600">{label}</dt>
      <dd
        className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm ${links ? '-mt-3 md:mt-0' : ''}`.trim()}
      >
        {children}
      </dd>
    </div>
  );
}

/** The hub holds nothing of it: neither "none" nor a zero. */
function NeverRead() {
  const { t } = useI18n();
  return <span className="text-gray-600">{t('github-owner.read.never')}</span>;
}

function Pulls({ org, repo }: { readonly org: string; readonly repo: OwnerRepo }) {
  const { t } = useI18n();
  const count = useCount();
  const { pulls } = repo;
  return (
    <Facts label={t('github-owner.pulls')} testId="github-owner.pulls">
      {pulls === null ? (
        <NeverRead />
      ) : pulls.open === 0 ? (
        <span className="text-gray-600">{t('github-owner.pulls.none')}</span>
      ) : (
        <>
          <RepoLink org={org} repo={repo.repo}>
            {count('github-owner.pulls.open', pulls.open)}
          </RepoLink>
          {PULL_STATES.filter((state) => pulls[state] > 0).map((state) => (
            <StateLabel
              key={state}
              label={count(`github-owner.pulls.${state}`, pulls[state])}
              tone={PULL_TONE[state]}
              code={state}
            />
          ))}
        </>
      )}
    </Facts>
  );
}

const COUNTED: readonly { readonly name: EntryFilter; readonly tone: Tone }[] = [
  { name: 'red', tone: 'bad' },
  { name: 'slow', tone: 'bad' },
  { name: 'invalid', tone: 'bad' },
  { name: 'due', tone: 'warn' },
  { name: 'expiring', tone: 'warn' },
  { name: 'ignored', tone: 'neutral' },
  { name: 'fresh', tone: 'good' },
];

/** A count is a link and looks like one: its words take the link's colour and underline, its ring keeps the tone. */
const COUNT = '[&>span]:text-blue-800 [&:hover>span>span:last-child]:underline';

/** A list of a repository on `develop`: every count that is not zero, each a link to its rows, and its state. */
function ListFacts(props: { page: OwnerPage; repo: OwnerRepo; list: ListName; file: ListFile; now: number }) {
  const { page, repo, list, file, now } = props;
  const { t } = useI18n();
  const count = useCount();
  const { counts } = file;
  return (
    <Facts
      label={t(`github-owner.${listKey(list)}`)}
      testId={`github-owner.${listKey(list)}`}
      links={counts !== null && counts.total > 0}
    >
      {counts !== null && counts.total === 0 && <span className="text-gray-600">{t('github-owner.count.empty')}</span>}
      {counts !== null &&
        COUNTED.filter(({ name }) => counts[name] > 0).map(({ name, tone }) => (
          <Link
            key={name}
            className={`${LINK} ${TOUCH} ${COUNT}`}
            to={entriesPath(page.owner, { page: list, org: page.org, repo: repo.repo, state: name })}
            data-testid="github-owner.count"
            data-state={name}
          >
            <StateLabel
              label={count(`github-owner.count.${name}`, counts[name], name === 'expiring')}
              tone={tone}
              wrap
            />
          </Link>
        ))}
      <FileNote file={file} now={now} />
    </Facts>
  );
}

/** The branches in the order a change takes to production, then every other one by name. */
const FLOW = ['develop', 'staging', 'main'];
function inFlow(branches: OwnerRepo['branches']): OwnerRepo['branches'] {
  const place = (name: string) => (FLOW.includes(name) ? FLOW.indexOf(name) : FLOW.length);
  return [...branches].sort((a, b) => place(a.name) - place(b.name) || a.name.localeCompare(b.name));
}

function RepoCard({ page, repo, now }: { readonly page: OwnerPage; readonly repo: OwnerRepo; readonly now: number }) {
  const { t } = useI18n();
  const name = bareName(repo.repo);
  return (
    <Card
      title={name}
      info={
        repo.private === true ? (
          <span className="rounded bg-gray-100 px-2 text-xs text-gray-800">{t('github-owner.repo.private')}</span>
        ) : undefined
      }
      tools={<ReadAt facts={repo} now={now} />}
      testId="github-owner.repo"
    >
      <dl className="flex min-w-0 flex-col gap-3 px-4 pb-4">
        <Pulls org={page.org} repo={repo} />
        <Facts label={t('github-owner.ci')} testId="github-owner.ci">
          {repo.pulls === null && repo.branches.length === 0 && <NeverRead />}
          {inFlow(repo.branches).map((branch) => (
            <span key={branch.name} className="inline-flex items-center gap-2" data-branch={branch.name}>
              {branch.name}
              <StateLabel label={t(`github-owner.ci.${branch.ci}`)} tone={CI_TONE[branch.ci]} code={branch.ci} />
            </span>
          ))}
        </Facts>
        <Facts label={t('github-owner.releases')} testId="github-owner.releases">
          {repo.pulls === null && repo.releases.length === 0 ? (
            <NeverRead />
          ) : repo.releases.length === 0 ? (
            <span className="text-gray-600">{t('github-owner.release.none')}</span>
          ) : (
            <span className="flex min-w-0 flex-col gap-3">
              {repo.releases.map((release) => (
                <ReleaseLines
                  key={release.number}
                  owner={page.owner}
                  org={page.org}
                  repo={repo.repo}
                  release={release}
                  pullPath={`${ownerPath(page.owner)}/${encodeURIComponent(name)}/pull/${release.number}`}
                />
              ))}
            </span>
          )}
        </Facts>
        {LISTS.map((list) => (
          <ListFacts key={list} page={page} repo={repo} list={list} file={repo.lists.develop[list]} now={now} />
        ))}
      </dl>
    </Card>
  );
}

function Owner({ page }: { readonly page: OwnerPage }) {
  const { t } = useI18n();
  const now = Date.parse(page.now);
  return (
    <>
      <Summary page={page} />
      <Ignored page={page} now={now} />
      <section
        id={reposId(page.org)}
        // the figures of the head lead here: the next Tab goes on from the cards, as after every link to a place
        tabIndex={-1}
        className="flex min-w-0 scroll-mt-4 flex-col gap-4 outline-none"
        aria-label={t('github-owner.repos.title')}
      >
        {/* two cards side by side where both have room; a single one takes the whole width, as the cards above it */}
        <div className={`grid min-w-0 grid-cols-1 gap-4 ${page.repos.length > 1 ? 'min-[1181px]:grid-cols-2' : ''}`}>
          {page.repos.map((repo) => (
            <RepoCard key={repo.repo} page={page} repo={repo} now={now} />
          ))}
        </div>
      </section>
    </>
  );
}

/** What the page shows, in the order of the organizations: `failed` are those whose newest read failed, `kept` the ones
 *  of them with a page of an older read. */
interface Shown {
  readonly pages: readonly OwnerPage[];
  readonly failed: readonly { readonly org: string; readonly code: string }[];
  readonly kept: readonly string[];
}

/** What the reads of one organization brought: its newest answer, whose `page` is null when the organization does not
 *  know the owner (any more), and its newest failure, each with the number of its read. */
interface Reads {
  readonly answer: { readonly read: number; readonly page: OwnerPage | null } | null;
  readonly failure: { readonly read: number; readonly code: string } | null;
}

/** `before` with what the read number `read` brought; the order in which reads are answered makes no difference. */
function add({ answer, failure }: Reads, outcome: OwnerOutcome, read: number): Reads {
  if ('code' in outcome)
    return { answer, failure: failure !== null && failure.read > read ? failure : { read, code: outcome.code } };
  return { answer: answer !== null && answer.read > read ? answer : { read, page: outcome.page }, failure };
}

/** The newest answer of each organization, and the failure of those whose newest read failed after it; null until each
 *  of them is known. So an older page still fills the place of a failed read, and never the one of an organization that
 *  no longer knows the owner. */
function show(reads: ReadonlyMap<string, Reads>, orgs: readonly string[]): Shown | null {
  const pages: OwnerPage[] = [];
  const failed: { org: string; code: string }[] = [];
  const kept: string[] = [];
  for (const org of orgs) {
    const known = reads.get(org);
    if (known === undefined) return null;
    const { answer, failure } = known;
    const page = answer?.page ?? null;
    if (page !== null) pages.push(page);
    if (failure === null || failure.read < (answer?.read ?? 0)) continue;
    failed.push({ org, code: failure.code });
    if (page !== null) kept.push(org);
  }
  return { pages, failed, kept };
}

const NOTHING: ReadonlyMap<string, Reads> = new Map();

/** What the page shows of the owner (`show`); it stays while a live frame reads again. Each organization counts as soon
 *  as it answers, and an answer to a read of an earlier visit (another owner or other organizations since) never. */
function useOwner(owner: string, orgs: string | null): { readonly found: Shown | null; readonly retry: () => void } {
  const { app } = useAppEnv();
  const changes = useAnyChange(orgs);
  const [attempt, setAttempt] = useState(0);
  const subject = `${owner} ${orgs ?? ''}`;
  const each = useMemo(() => (orgs === null || orgs === '' ? [] : orgs.split(' ')), [orgs]);
  const [known, setKnown] = useState<{ subject: string; reads: ReadonlyMap<string, Reads> } | null>(null);
  const visit = useRef({ subject });
  const asked = useRef(0);
  useEffect(() => {
    if (visit.current.subject !== subject) visit.current = { subject };
    const here = visit.current;
    const read = (asked.current += 1);
    for (const org of each)
      void readOwner(app.tasks, org, owner).then((outcome) => {
        if (visit.current !== here) return;
        setKnown((last) => {
          const reads = last !== null && last.subject === subject ? last.reads : NOTHING;
          const before = reads.get(org) ?? { answer: null, failure: null };
          return { subject, reads: new Map(reads).set(org, add(before, outcome, read)) };
        });
      });
  }, [app, owner, each, subject, changes, attempt]);
  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  const reads = known !== null && known.subject === subject ? known.reads : NOTHING;
  const found = useMemo(() => (orgs === null ? null : show(reads, each)), [orgs, reads, each]);
  return { found, retry };
}

/** Shows the cards an address names (`#repositories-<org>`) once they stand, and again for every such link opened. */
function useSection(ready: boolean): void {
  const { hash, key } = useLocation();
  useEffect(() => {
    if (!ready || hash === '') return;
    const section = document.getElementById(hash.slice(1));
    section?.scrollIntoView?.({ block: 'start' });
    section?.focus({ preventScroll: true });
  }, [ready, hash, key]);
}

/** An owner this user sees nothing of, in the frame of the error pages (module comment). */
export function NoOwner({ owner }: { readonly owner: string }) {
  const { t } = useI18n();
  return (
    <ErrorLayout
      testId="github-owner.none"
      prefix="github-owner.none"
      title={t('github-owner.none.title')}
      body={t('github-owner.none', { owner })}
    >
      <Link className={ERROR_LINK} to={APP_START} data-testid="github-owner.home">
        {t('github-owner.home')}
      </Link>
    </ErrorLayout>
  );
}

export function OwnerScreen() {
  // the page names the owner as its address does: how GitHub spells it is not known here
  const { owner = '' } = useParams();
  const { t, error } = useI18n();
  const { found, retry } = useOwner(owner, useOrgs());
  useSection(found !== null);
  if (found !== null && found.pages.length === 0 && found.failed.length === 0) return <NoOwner owner={owner} />;
  return (
    <Page
      head={
        <PageHead
          title={t('github-owner.title', { owner })}
          info={
            <Info topic={owner} testId="github-owner.info">
              {t('github-owner.page.info')}
            </Info>
          }
          tools={
            <a
              className={BUTTON}
              href={`https://github.com/${encodeURIComponent(owner)}`}
              target="_blank"
              rel="noopener noreferrer"
              data-testid="github-owner.open"
            >
              {t('github-owner.open')}
            </a>
          }
          testId="github"
        />
      }
      testId="github-owner.screen"
      data={{ 'data-status': found === null ? 'loading' : 'ready' }}
    >
      {found === null && (
        <p role="status" className="text-sm text-gray-600" data-testid="github-owner.loading">
          {t('github-owner.loading')}
        </p>
      )}
      {found !== null && found.failed.length > 0 && (
        <div
          role="alert"
          className="flex flex-col items-start gap-2 text-sm text-red-800"
          data-testid="github-owner.failed"
        >
          {found.failed.map((item) => (
            <p key={item.org} data-code={item.code}>
              {t(found.kept.includes(item.org) ? 'github-owner.failed.kept' : 'github-owner.failed', {
                error: error(item.code).title,
              })}
            </p>
          ))}
          <button type="button" className={BUTTON} onClick={retry} data-testid="github-owner.retry">
            {t('github-owner.retry')}
          </button>
        </div>
      )}
      {found?.pages.map((page) => (
        <Owner key={page.org} page={page} />
      ))}
    </Page>
  );
}
