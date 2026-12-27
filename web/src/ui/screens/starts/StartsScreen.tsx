// "Who started whom" (ADR-715, 06-web.md section 5.3a): the start tree of the sessions of an organization, from the
// agent or person that created each task over the task's main session down to every subagent. A line from a node down
// to a node below it means: the upper one started the lower one. Each session shows exactly its model (in words), its
// start time and, in a read the hub did not cut, how many sessions or tasks it started; a task's main session also its
// title, a link to the task (whose tab "Sessions" is the tree of that one task, E-61) and, in its menu, the pin and its
// session page. The header names the time of
// the data and the number of sessions, in total and per model. Structure only: no prompt, no answer, no tool call.
// The look is the DFX Work design's: one card per creator (initials, name, how many it started), a row per session
// with its disclosure, the title, the model as a word, the time and the count in mono, the pin in the row's menu.
//
// Data: one read of the hub (`core/sessions/starts.ts`, `loadStarts`), shown as it is with the hub's figures of the
// head and of each creator's card (owner rule 2026-12-10: nothing is counted here); live: what the store holds that was
// not in the snapshot of the last attempt and that the tree does not show - a session, a model, an attention record of
// a listed task - and one retry after a failed attempt (`readAgain`, one rule) read the tree again at most once per
// `RELOAD_MS` of the monitoring overview (one request, never one per frame), and every new connection round reads it
// again (`useLiveReload`: missed frames are not replayed). A pin is stored on the hub for the person (E-50) and the
// tree is read again. Starting any read cancels the timer of the automatic one. The page is keyed by the organization;
// what the person may no longer read is not shown: a read or a live channel ended by a final refusal (`DROPPED`) and a
// workgroup lost in the verified organization state (from the workgroups the person reads or from those released to
// support, two sets kept apart) drop the tree at once, and the first arrival of that state checks the listed tasks once
// against the workgroups the person reads; a discarded answer writes nothing. No ID stands on the page or in
// a tooltip, and nothing only a tooltip carries (the start time is the shared `TimeLabel`); where no link leads to it,
// an ID is behind a copy control (`NameWithId`). The page is the list of the start tree itself, in the shell of every
// full list (`FullListPage`, `starts.tree`, rows memoized on their content): the next tasks come as the reader reaches
// its end, and a later read covers what is loaded.
//
// Below a creator the tasks stand in up to four groups ("Waiting", "Running", "No agent", "Finished"; `startLines`),
// each a row of the same flat list with the shared toggle of a list row (`DisclosureTrigger`): the hub names each
// task's group, and the ring and word of the row come from the same read (never from a record of the shared store); a
// creator with a task without a group keeps its tasks ungrouped. Open at first: the person's own card (else the first),
// "Waiting" and "Running" (else a creator's first group); what the person opens or closes holds by the row's key over
// every new read. The figures of a card's head and of a group are the hub's (`creators`), none without them; an open
// card's head says only how many tasks it started, a closed one also how many wait and run.
import '../../../core/i18n/lazy/starts';
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { formatClock, formatNumber, localTimeZone } from '../../../core/i18n';
import { parseTime } from '../../../core/encoding/time';
import { FATAL_CODES } from '../../../core/net/sse';
import { frameOrg } from '../../../core/store/slices/session';
import { type OrgState, WG } from '../../../core/log/state';
import { workgroupOrder } from '../../../core/org/members';
import { indentLevel, INDENT_LEVELS } from '../../../core/sessions/tree';
import { RELOAD_MS } from '../../../core/store/slices/monitoring';
import {
  type Attempt,
  type CardCounts,
  loadMoreStarts,
  loadStarts,
  type ModelFamily,
  modelFamily,
  modelLabel,
  type Origin,
  readAgain,
  type SessionRole,
  sentFrom,
  SESSIONS_MAX,
  setPin,
  ungroupedCards,
  type StartGroup,
  START_GROUPS,
  startLines,
  type StartRow,
  type StartSession,
  type Starts,
  startTree,
  TASKS_MAX,
} from '../../../core/sessions/starts';
import type { WorkState } from '../../../core/store/slices/attention';
import { taskNumber } from '../../../core/agents/name';
import type { Directory } from '../../../core/tasks/directory';
import { sendErrorCode } from '../../../core/tasks/send';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { NameWithId } from '../../calm/NameWithId';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView, useRowInfo, useTitles } from '../tasks/hooks';
import { keyedWords, useLabeler } from '../../work/TaskName';
import { FullListPage } from '../../calm/FullListPage';
import { DisclosureTrigger } from '../../calm/Disclosure';
import { LoadError } from '../errors/pages';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { initials } from '../../work/Avatar';
import { BUTTON } from '../task/look';
import { WorkStateWord } from '../tasks/WorkStateLabel';

/** Rows added per move (twice as many are shown at first), rendered at most. */
export const PAGE = 50;
export const MAX_ROWS = 200;

/** The look of a model family's name (the DFX Work design: the model is a plain word, no coloured badge or edge; the
 *  family stays `data-family` of the word). */
export const FAMILY: Readonly<Record<ModelFamily, { readonly edge: string; readonly badge: string }>> = {
  fable: { edge: '', badge: 'text-gray-900' },
  opus: { edge: '', badge: 'text-gray-900' },
  sonnet: { edge: '', badge: 'text-gray-900' },
  haiku: { edge: '', badge: 'text-gray-900' },
  other: { edge: '', badge: 'text-gray-900' },
};

/** Indentation by `indentLevel` (static classes, `INDENT_LEVELS` + 1 entries): the creator and the tasks it started
 *  stand at the card's edge, each level of subagents 24 px further in, with the hairline that shows who started it. */
const INDENT: readonly string[] = [
  '',
  '',
  'ml-3 border-l border-gray-200 pl-3',
  'ml-9 border-l border-gray-200 pl-3',
  'ml-[60px] border-l border-gray-200 pl-3',
];

type Status =
  { readonly kind: 'loading' } | { readonly kind: 'ready' } | { readonly kind: 'error'; readonly code: string };

/** Opens or closes the row `key`, which is open now when `open` (the person's choice holds over a new read). */
type Toggle = (key: string, open: boolean) => void;

/** The row of a group below a creator ("Waiting", "Running", "No agent", "Finished"). */
interface GroupItem {
  readonly kind: 'group';
  readonly key: string;
  readonly group: StartGroup;
  /** The group's tasks as the hub counted them; null without the hub's figures. */
  readonly count: number | null;
  /** The place in its card: the first group has no divider above it. */
  readonly index: number;
  readonly open: boolean;
  /** The row ends its creator's card (the last group, closed). */
  readonly last: boolean;
  readonly onToggle: Toggle;
}

type Item = NodeItem | GroupItem;

interface NodeItem {
  readonly kind: 'node';
  readonly row: StartRow;
  /** The hub's figures of a creator's card on its head (`startLines`); null on every other row and without them. */
  readonly counts: CardCounts | null;
  readonly org: string;
  /** A task's main session: the task's ID, its title (or the title's fallback) and its state as the read names it
   *  (the ring and word of the row; null: none); null on every other node. */
  readonly main: {
    readonly id: string;
    readonly title: string;
    readonly state: WorkState | null;
    readonly reason: string | null;
  } | null;
  /** Whether a session node links to its session page (its task is one of the read's): a subagent always is, a
   *  creator's session at the top only when its own task is listed (the hub names `creator.session` apart from the
   *  capped `sessions`, so a cut read can list the task without the session). */
  readonly linked: boolean;
  /** The text of a top node that is no session (`originLabel`; empty on every other node). */
  readonly label: string;
  /** A person or agent at the top whose name the directory does not know (its ID behind a copy control). */
  readonly unnamed: boolean;
  readonly pinned: boolean;
  readonly busy: boolean;
  readonly onPin: (task: string, pinned: boolean) => void;
  /** The row opens a creator's card (its top) and ends it (its bottom): the cards of the design in one flat list. */
  readonly first: boolean;
  readonly last: boolean;
  /** Whether what the row started is shown (a row without children: true). */
  readonly open: boolean;
  readonly onToggle: Toggle;
  /** The hub cut the read (`more` tasks or `sessionsCut`): a row's children may be missing, so no row says how many it
   *  started (rule E-58: never a figure of the client that undercounts). */
  readonly cut: boolean;
}

const key = (item: Item): string => (item.kind === 'group' ? item.key : item.row.node.key);

const mainKey = (main: NodeItem['main']): string =>
  main === null ? '' : `${main.id}\n${main.title}\n${main.state ?? ''}\n${main.reason ?? ''}`;

const sameGroups = (a: CardCounts['groups'], b: CardCounts['groups']): boolean =>
  a === b || (a !== null && b !== null && START_GROUPS.every((group) => a[group] === b[group]));

const sameCounts = (a: CardCounts | null, b: CardCounts | null): boolean =>
  a === b || (a !== null && b !== null && a.tasks === b.tasks && sameGroups(a.groups, b.groups));

const sameGroup = (a: GroupItem, b: GroupItem): boolean =>
  a.key === b.key &&
  a.group === b.group &&
  a.count === b.count &&
  a.index === b.index &&
  a.open === b.open &&
  a.last === b.last &&
  a.onToggle === b.onToggle;

const sameNode = (a: NodeItem, b: NodeItem): boolean =>
  a.row.node === b.row.node &&
  a.row.depth === b.row.depth &&
  sameCounts(a.counts, b.counts) &&
  a.org === b.org &&
  mainKey(a.main) === mainKey(b.main) &&
  a.linked === b.linked &&
  a.label === b.label &&
  a.unnamed === b.unnamed &&
  a.pinned === b.pinned &&
  a.busy === b.busy &&
  a.onPin === b.onPin &&
  a.first === b.first &&
  a.last === b.last &&
  a.open === b.open &&
  a.onToggle === b.onToggle &&
  a.cut === b.cut;

export const sameItem = (a: Item, b: Item): boolean =>
  a.kind === 'group' ? b.kind === 'group' && sameGroup(a, b) : b.kind === 'node' && sameNode(a, b);

/** The model in words (the design's plain word, never a coloured badge); a long name wraps, so nothing of it is left
 *  to a tooltip. */
export function ModelBadge({ model }: { readonly model: string | null }) {
  const { t } = useI18n();
  const family = modelFamily(model);
  return (
    <span
      className={`block max-w-full text-sm [overflow-wrap:anywhere] ${FAMILY[family].badge}`}
      data-testid="starts.model"
      data-family={family}
    >
      {modelLabel(model) ?? t('starts.model.unknown')}
    </span>
  );
}

/** The start time relative to now in the shared label of a time (`TimeLabel`: mono, quiet; the exact time behind its
 *  button, by keyboard and touch, wrapping inside its column). */
function StartTime({ at }: { readonly at: string }) {
  const { app } = useAppEnv();
  return <TimeLabel at={parseTime(at)} now={app.tasks.now()} testId="starts.time" />;
}

/** What a row started in the design's words: "1 subagent", "3 subagents" (a creator: "started 15 tasks"). */
function Started({ count, tasks = false }: { readonly count: number; readonly tasks?: boolean }) {
  const { t, locale } = useI18n();
  const key = tasks ? 'starts.tasks' : 'starts.subagents';
  return count === 0 ? null : (
    <span className="whitespace-nowrap font-mono text-xs text-gray-500" data-testid="starts.started" data-count={count}>
      {t(count === 1 ? `${key}.one` : key, { count: formatNumber(count, locale) })}
    </span>
  );
}

/** The head of a creator's card with the hub's figures (`counts`; nothing without them): "started 15 tasks"; while the
 *  card is closed also "· 5 waiting · 2 running" (a part with zero left out), as its open groups carry their own
 *  counts - the same figure once. Each part keeps its words on one line and carries the separator after it, so a line
 *  may break after a "·", never before. */
function HeadCounts({ counts, open }: { readonly counts: CardCounts | null; readonly open: boolean }) {
  const { t, locale } = useI18n();
  if (counts === null) return null;
  const groups = open ? null : counts.groups;
  const waiting = groups?.waiting ?? 0;
  const running = groups?.running ?? 0;
  // the words of a part and the separator that follows it, kept on one line
  const part = (name: 'waiting' | 'running', count: number, more: boolean) => (
    <>
      {' '}
      <span className="inline-block whitespace-nowrap" data-testid={`starts.head.${name}`}>
        {t(`starts.head.${name}`, { count: formatNumber(count, locale) })}
        {more ? ' ·' : ''}
      </span>
    </>
  );
  return (
    <span className="min-w-0 font-mono text-xs text-gray-500" data-testid="starts.head.counts">
      <span className="inline-block whitespace-nowrap">
        <Started count={counts.tasks} tasks />
        {waiting + running > 0 ? ' ·' : ''}
      </span>
      {waiting > 0 && part('waiting', waiting, running > 0)}
      {running > 0 && part('running', running, false)}
    </span>
  );
}

/** The row of a group below a creator: the shared toggle of a list row (`DisclosureTrigger`, at least 44 px) with the
 *  label at the card's content edge and the hub's count in the quiet style; a thin divider above every group but the
 *  first, 16 px below the last line above. */
function GroupRow({ item }: { readonly item: GroupItem }) {
  const { t, locale } = useI18n();
  return (
    <div className={item.index === 0 ? '' : 'pt-4'}>
      <div className={item.index === 0 ? '' : 'border-t border-gray-200'}>
        <DisclosureTrigger
          open={item.open}
          onToggle={() => item.onToggle(item.key, item.open)}
          summary={<span className="text-sm font-semibold text-gray-900">{t(`starts.group.${item.group}`)}</span>}
          {...(item.count !== null && {
            hint: (
              <span
                className="font-mono text-xs text-gray-500"
                data-testid="starts.group.count"
                data-count={item.count}
              >
                {formatNumber(item.count, locale)}
              </span>
            ),
          })}
          testId="starts.group.toggle"
          data={{ 'data-group': item.group }}
        />
      </div>
    </div>
  );
}

/** The quiet facts at the right of a row: the model, the start time and what it started (on a phone the lines below
 *  the title line). */
function Meta(props: {
  readonly session: StartSession;
  readonly started: number;
  /** The task's state as ring and word (a task's main session); absent on every other row. */
  readonly state?: ReactNode;
  /** On a phone the facts start at the left edge of the row's name: after the 44 px disclosure and the row's gap. */
  readonly phoneEdge?: 'session' | 'head';
}) {
  const { session, started } = props;
  // a session row: 44 px disclosure + 8 px gap (`gap-x-2`); the head of a card keeps its own edge
  const edge = props.phoneEdge === 'session' ? 'max-md:pl-[52px]' : 'max-md:pl-11';
  // the columns of the design's rows from `md` (model, time, what it started, the state): fixed widths, so the rows of a
  // card line up as a table; on a phone the facts are the row's second line
  return (
    <span
      className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 max-md:order-last max-md:basis-full ${edge} md:ml-auto md:flex-nowrap md:justify-end`}
      data-testid="starts.facts"
    >
      <span className="min-w-0 max-w-40 md:w-28 md:text-right">
        <ModelBadge model={session.model_id} />
      </span>
      <span className="md:w-[17ch] md:text-right">
        <StartTime at={session.created_at} />
      </span>
      <span className="md:w-[13ch] md:text-right">
        <Started count={started} />
      </span>
      {props.state !== undefined && <span className="flex md:w-48 md:justify-end">{props.state}</span>}
    </span>
  );
}

/** The label of a creator's session at the top: an orchestrator, or a session that asked a person. */
const ROLE: Readonly<Record<SessionRole, string>> = {
  orchestrator: 'starts.origin.session',
  asking: 'starts.origin.asking',
};

/** The text of a top node: an agent or a person by the name the directory knows (`personName`, never an ID). */
function originLabel(
  t: (key: string, params?: Record<string, string>) => string,
  origin: Origin,
  directory: Directory,
) {
  if (origin.kind === 'unknown') return t('starts.origin.unknown');
  if (origin.kind === 'session') return t(ROLE[origin.role]);
  return personName(t, directory, origin.id);
}

/** A row of the flat list: a group's row or a node of the tree. */
function Row({ item }: { readonly item: Item }) {
  return item.kind === 'group' ? <GroupRow item={item} /> : <Node item={item} />;
}

function Node({ item }: { readonly item: NodeItem }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { node, depth } = item.row;
  const level =
    depth > INDENT_LEVELS ? (
      <span className="font-mono text-xs text-gray-500 max-md:order-last">
        {t('starts.level', { depth: String(depth) })}
      </span>
    ) : null;
  const toggle =
    node.children.length === 0 ? (
      <span className="h-11 w-11 shrink-0" aria-hidden="true" />
    ) : (
      // the shared toggle of a list row, the chevron alone (one kind of icon on the page, as on the group rows)
      <DisclosureTrigger
        open={item.open}
        label={t(item.open ? 'starts.collapse' : 'starts.expand')}
        onToggle={() => item.onToggle(node.key, item.open)}
        testId="starts.toggle"
      />
    );
  if (node.kind === 'origin') {
    const origin = node.origin;
    const session = origin.kind === 'session' ? origin.session : null;
    // the head of a creator's card: the initials in a circle, the name, how many it started, the disclosure
    return (
      <div
        className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 py-2"
        data-testid="starts.origin"
        data-origin={origin.kind}
      >
        <span
          className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-100 text-[11px] font-semibold text-gray-900"
          aria-hidden="true"
        >
          {initials(item.label)}
        </span>
        {/* no ID in a tooltip (C7, C9): a person or agent by name; one without a known name has its ID behind the
            copy control of `NameWithId`; a session by its role */}
        <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
          <b className="min-w-0 font-semibold [overflow-wrap:anywhere]">
            {(origin.kind === 'agent' || origin.kind === 'user') && item.unnamed ? (
              <NameWithId name={item.label} id={origin.id} testId="starts.origin.name" />
            ) : origin.kind === 'agent' || origin.kind === 'user' ? (
              <span data-id={origin.id} data-testid="starts.origin.name">
                {item.label}
              </span>
            ) : (
              item.label
            )}
          </b>
          <HeadCounts counts={item.counts} open={item.open} />
        </span>
        {session !== null && <Meta session={session} started={0} />}
        {level}
        {toggle}
      </div>
    );
  }
  const session = node.session;
  const main = item.main;
  const sessionPath = `/o/${encodeURIComponent(item.org)}/s/${encodeURIComponent(session.session_id)}`;
  // on a phone the row is the title line with the menu at its right end, then one or two lines of facts (`order`);
  // from `md` one line, the menu last
  return (
    <div
      className={`flex min-h-11 min-w-0 flex-wrap items-center gap-x-2 rounded-lg max-md:pb-2 ${INDENT[indentLevel(depth)]!}`}
      data-testid="starts.session"
      data-session={session.session_id}
    >
      {toggle}
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
        {main !== null && (
          <Link
            className="min-w-0 font-semibold text-gray-900 hover:underline [overflow-wrap:anywhere]"
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(main.id)}`}
            data-testid="starts.task"
          >
            {main.title}
          </Link>
        )}
        {node.role !== null && (
          <>
            {/* a creator's session at the top: its role, a link to its session page while its task is listed */}
            {item.linked ? (
              <Link className="font-semibold text-gray-900 hover:underline" to={sessionPath} data-testid="starts.link">
                {t(ROLE[node.role])}
              </Link>
            ) : (
              // the read does not say the organization of such a session, so no link: its ID behind the copy control
              <b className="font-semibold">
                <NameWithId name={t(ROLE[node.role])} id={session.session_id} testId="starts.creator-session" />
              </b>
            )}
            {/* it heads its card like any creator */}
            <HeadCounts counts={item.counts} open={item.open} />
          </>
        )}
        {/* a subagent's row: "Subagent", a link to its session page, which shows the ID (the design shows none here);
            the read keeps only sessions of listed tasks (`loadStarts`), so every subagent links */}
        {main === null && node.role === null && (
          <Link className="font-semibold text-gray-900 hover:underline" to={sessionPath} data-testid="starts.link">
            {t('starts.subagent')}
          </Link>
        )}
      </span>
      <Meta
        session={session}
        phoneEdge="session"
        started={item.cut || node.role !== null ? 0 : node.children.length}
        // the ring and word from the read itself, the source of the row's group too (no state: an empty column)
        state={
          main === null ? undefined : main.state === null ? null : (
            <WorkStateWord state={main.state} reason={main.reason ?? undefined} testId="starts.state" />
          )
        }
      />
      {level}
      <span className="flex h-11 w-11 shrink-0 items-center justify-end">
        {main !== null && (
          <RowMenu
            name={main.title}
            testId="starts.row"
            items={[
              {
                id: 'pin',
                label: t(item.pinned ? 'starts.unpin' : 'starts.pin'),
                disabled: item.busy,
                testId: 'starts.pin',
                onSelect: () => item.onPin(main.id, !item.pinned),
              },
              // the main session's page (its ID is the menu's, as the design keeps IDs out of the rows)
              {
                id: 'session',
                label: t('starts.open-session'),
                testId: 'starts.link',
                onSelect: () => navigate(sessionPath),
              },
            ]}
          />
        )}
      </span>
    </div>
  );
}

/** A row of the flat list as a part of its creator's card: the card's top with the creator, its bottom after the last
 *  row the creator started (16 px below the last row of an open group), the cards 16 px apart. */
const attributes = (item: Item) =>
  item.kind === 'group'
    ? {
        className: `min-w-0 border-x border-gray-200 bg-white px-4 ${item.last ? 'rounded-b-xl border-b pb-2' : ''}`,
        'data-testid': 'starts.group',
        'data-key': item.key,
        'data-group': item.group,
        'data-open': item.open,
      }
    : {
        className: `min-w-0 border-x border-gray-200 bg-white px-4 ${
          item.first ? 'rounded-t-xl border-t pt-2 [&:not(:first-child)]:mt-4' : ''
        } ${item.last ? `rounded-b-xl border-b ${item.row.depth === 0 ? 'pb-2' : 'pb-4'}` : ''} ${
          // a task's row has the row menu, which opens beyond the row: no paint containment of the list's rows there
          item.row.node.kind === 'session' && item.row.node.task !== null ? '![content-visibility:visible]' : ''
        }`,
        'data-testid': 'starts.node',
        'data-key': item.row.node.key,
        'data-depth': item.row.depth,
        'data-pinned': item.pinned,
      };

/** The refusals that drop the tree with its states and figures, one list for the read and the live channel: the
 *  channel's final ones (`FATAL_CODES`: the organization or the key is not the person's any more), but not
 *  `session_expired`, after which the person signs in again without leaving the page (`RenewalNotice`). */
const DROPPED: ReadonlySet<string> = new Set([...FATAL_CODES].filter((code) => code !== 'session_expired'));

/** The two sets of workgroups the page watches, kept apart as keys (`read:<wg>`, `released:<wg>`): those the verified
 *  state lets the person read (`canRead`; the hub lists tasks only by this access) and those released to support (the
 *  hub names a creator's session also through a release, `canRead` does not include one). A key lost from either set
 *  is a loss, even while the workgroup stays in the other set. */
const watched = (state: OrgState, user: string): string[] =>
  workgroupOrder(state).flatMap((wg) => [
    ...(state.canRead(user, WG, wg) ? [`read:${wg}`] : []),
    ...(state.supportRelease(wg) !== null ? [`released:${wg}`] : []),
  ]);

/**
 * Reads the tree of `org` once, and again on `reload()` or `retry()` (the one automatic retry of a failed attempt); a
 * newer read replaces an older one, and an older read that ends later writes nothing (`live`). `attempt` is the last
 * attempt that ended (`readAgain`), null before, `sentAt` when it was sent (client clock), `round` the read it was;
 * `round` is the newest read started. A failure in `DROPPED` drops the tree; any other failure keeps the last tree.
 * `drop(code)` drops the tree at once and ignores a read on its way: with `code` null it reads again (a workgroup was
 * lost), else it shows the refusal and waits for "Reload" (the live channel ended with it). A read covers the pages of
 * tasks loaded so far; `loadMore()` appends the next one, and a page that a newer read outran is dropped (that read's
 * tree asks for it anew).
 */
function useStarts(org: string) {
  const { app } = useAppEnv();
  const [state, setState] = useState<{
    readonly status: Status;
    readonly starts: Starts | null;
    readonly attempt: (Attempt & { readonly sentAt: number; readonly round: number }) | null;
  }>({ status: { kind: 'loading' }, starts: null, attempt: null });
  const [round, setRound] = useState({ count: 0, retry: false, read: true });
  // the page of tasks asked for: of which read's tree, and whether it failed
  const [older, setOlder] = useState<{ readonly of: Starts; readonly failed: boolean } | null>(null);
  const shown = useRef<Starts | null>(null);
  useLayoutEffect(() => {
    shown.current = state.starts;
  }, [state.starts]);
  useEffect(() => {
    if (!round.read) return;
    let live = true;
    const sentAt = app.tasks.now();
    const sent = sentFrom(app.store.getState());
    const { retry, count } = round;
    // a read the page no longer wants (a newer read, a dropped tree) writes nothing, not even its task rows
    loadStarts(app.tasks, org, () => live, shown.current?.pages ?? 1).then(
      (starts) =>
        live &&
        setState({ status: { kind: 'ready' }, starts, attempt: { sent, failed: false, retry, sentAt, round: count } }),
      (failure: unknown) => {
        if (!live) return;
        const code = sendErrorCode(failure);
        setState((previous) => ({
          status: { kind: 'error', code },
          starts: DROPPED.has(code) ? null : previous.starts,
          attempt: { sent, failed: true, retry, sentAt, round: count },
        }));
      },
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  const reload = useCallback(() => setRound((last) => ({ count: last.count + 1, retry: false, read: true })), []);
  const retry = useCallback(() => setRound((last) => ({ count: last.count + 1, retry: true, read: true })), []);
  const drop = useCallback((code: string | null) => {
    setState((previous) => ({
      status: code === null ? { kind: 'loading' } : { kind: 'error', code },
      starts: null,
      attempt: previous.attempt,
    }));
    setRound((last) => ({ count: last.count + 1, retry: false, read: code === null }));
  }, []);
  const { starts } = state;
  // no newer read is on its way
  const current = state.attempt?.round === round.count;
  const loadMore = useCallback(() => {
    if (starts === null || !current) return;
    setOlder({ of: starts, failed: false });
    const wanted = () => shown.current === starts;
    loadMoreStarts(app.tasks, org, starts, wanted).then(
      (next) => setState((previous) => (previous.starts === starts ? { ...previous, starts: next } : previous)),
      (failure: unknown) => {
        if (!wanted()) return;
        const code = sendErrorCode(failure);
        if (DROPPED.has(code)) drop(code);
        else setOlder({ of: starts, failed: true });
      },
    );
  }, [app, org, starts, current, drop]);
  const asked = older !== null && older.of === starts ? older : null;
  // a list whose tree is read anew waits for that read before it asks for a further page
  const more = { loading: asked?.failed === false || !current, failed: asked?.failed === true };
  return { ...state, round: round.count, reload, retry, drop, loadMore, more };
}

/**
 * Reads the tree again once `RELOAD_MS` have passed since the last attempt was sent (`at`; null: nothing to read) - the
 * window and the schedule of the monitoring overview for entities it does not list yet (`core/store/slices/monitoring.ts`,
 * `useLive` of `ui/screens/monitoring/view.tsx`): one request per window at most, never one per frame. The caller passes
 * null while a newer read runs, so starting any read cancels the timer and only the attempt that ended last sets it.
 */
function useReadAgain(at: number | null, read: () => void, now: () => number) {
  useEffect(() => {
    if (at === null) return;
    const timer = setTimeout(read, Math.max(0, at + RELOAD_MS - now()));
    return () => clearTimeout(timer);
  }, [at, read, now]);
}

/** The page of one organization: a page of another organization on the same route starts fresh, so nothing of the
 *  first organization's tree is shown while the second one's read runs or after it failed (as `TopicShell`,
 *  `TimelineScreen` and `MessagesScreen` start anew). */
export function StartsScreen() {
  const { org } = useParams() as { readonly org: string };
  return <OrgStarts key={org} org={org} />;
}

function OrgStarts({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t, locale, error } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const { status, starts, attempt, round, reload, retry, drop, loadMore, more } = useStarts(org);
  const [pinning, setPinning] = useState<{ readonly task: string | null; readonly code: string | null }>({
    task: null,
    code: null,
  });
  const sessions = useStore((store) => store.tasks.sessions, app.store);
  const records = useStore((store) => store.attention.rows, app.store);
  const recordOrgs = useStore((store) => store.attention.orgs, app.store);
  const dropped = status.kind === 'error' && DROPPED.has(status.code);
  // the one rule (`readAgain`): one retry after a failed attempt, else a change since the last attempt's snapshot the
  // tree does not show - the page shows the hub's read, never a session or record of the live channel merged into it
  // (owner rule 2026-12-10); only the attempt of the newest read sets the timer; a dropped tree waits for "Reload" or
  // a new connection round
  const again =
    attempt !== null &&
    attempt.round === round &&
    !dropped &&
    readAgain(attempt, org, { sessions, records, orgs: recordOrgs }, starts);
  useReadAgain(again ? attempt.sentAt : null, attempt?.failed && !attempt.retry ? retry : reload, app.tasks.now);
  // what the person may no longer read is not shown: the workgroups the verified organization state lets the person
  // read and, apart from them, those released to support (`watched`; for a person who is not support a release costs
  // at most an extra read); one lost from either set drops the tree at once and reads again, one gained in either set
  // reads again and keeps the tree; the first arrival of the state after the page opened is neither
  const readable = useMemo(() => (state === null || userId === null ? null : watched(state, userId)), [state, userId]);
  const known = useRef<readonly string[] | null>(null);
  // the newest read started when the first state arrived, and the last read checked against it
  const first = useRef<number | null>(null);
  const checked = useRef(-1);
  useEffect(() => {
    if (readable === null) return;
    const before = known.current;
    known.current = readable;
    if (before === null) {
      first.current = round;
      return;
    }
    if (before.some((wg) => !readable.includes(wg))) drop(null);
    else if (readable.some((wg) => !before.includes(wg))) reload();
  }, [readable, round, drop, reload]);
  // once, against the first state: the tree on the page and an answer sent before that state; a task of a workgroup
  // the person does not read (`canRead` only: the hub lists tasks by the person's own access, a release counts only for
  // a creator's session) drops the tree and reads again. A read sent later is not checked (the hub may know a newer
  // grant than the browser), so this never loops
  useEffect(() => {
    if (readable === null || first.current === null || attempt === null || starts === null) return;
    if (attempt.round > first.current || attempt.round === checked.current) return;
    checked.current = attempt.round;
    if (starts.tasks.some((item) => !readable.includes(`read:${item.task.wg_id}`))) drop(null);
  }, [readable, starts, attempt, drop]);
  // the live channel of this organization ended with a final refusal: no new round comes, so drop the tree now
  const ended = useStore(
    (store) =>
      store.connection.status === 'stopped' &&
      store.connection.error !== null &&
      DROPPED.has(store.connection.error) &&
      frameOrg(store) === org
        ? store.connection.error
        : null,
    app.store,
  );
  useEffect(() => {
    if (ended !== null) drop(ended);
  }, [ended, drop]);
  // frames missed while the live channel was down are not replayed: read again on every new connection round
  useLiveReload(app.store, reload);
  const rows = useMemo(() => (starts === null ? [] : starts.tasks.map((item) => item.task)), [starts]);
  useTitles(rows);
  const info = useRowInfo(rows);
  const labelOf = useLabeler(org);
  const onPin = useCallback(
    (id: string, pinned: boolean) => {
      setPinning({ task: id, code: null });
      setPin(app.tasks, id, pinned).then(
        () => {
          setPinning({ task: null, code: null });
          reload();
        },
        (failure: unknown) => setPinning({ task: null, code: sendErrorCode(failure) }),
      );
    },
    [app, reload],
  );
  const roots = useMemo(() => (starts === null ? [] : startTree(starts)), [starts]);
  const me = useStore((store) => store.me.userId, app.store);
  // open at first: the person's own card (else the first), "Waiting" and "Running" (else a creator's first group),
  // what a session started closed (`startLines`); what the person opens or closes is kept by the row's key, also over
  // a new read
  const [chosen, setChosen] = useState<ReadonlyMap<string, boolean>>(() => new Map());
  const isOpen = useCallback((rowKey: string, atFirst: boolean) => chosen.get(rowKey) ?? atFirst, [chosen]);
  const onToggle = useCallback<Toggle>((rowKey, open) => setChosen((last) => new Map(last).set(rowKey, !open)), []);
  // a tree with tasks still to come lists only part of what a row started: no row counts it then (rule E-58)
  const cut = starts !== null && (starts.more > 0 || starts.sessionsCut);
  const creators = starts === null ? null : starts.creators;
  // a card is grouped only while every task the read lists for it has a group (also one a cut left without a row)
  const ungrouped = useMemo(() => ungroupedCards(starts === null ? [] : starts.tasks), [starts]);
  const lines = useMemo(
    () => startLines(roots, creators, me, isOpen, ungrouped),
    [roots, creators, me, isOpen, ungrouped],
  );
  const items = useMemo(() => {
    if (starts === null) return [];
    const listed = new Set(starts.tasks.map((item) => item.task.task_id));
    const ends = (index: number) => {
      const next = lines[index + 1];
      return next === undefined || (next.kind === 'node' && next.row.depth === 0);
    };
    return lines.map((line, index): Item => {
      if (line.kind === 'group') {
        const { key: lineKey, group, count, index: place, open } = line;
        return { kind: 'group', key: lineKey, group, count, index: place, open, last: ends(index), onToggle };
      }
      const row = line.row;
      const node = row.node;
      const main = node.kind === 'session' ? node.task : null;
      const title = main === null ? null : info.get(main.task.task_id)?.title;
      const number = main === null ? null : taskNumber(main.task);
      const origin = node.kind === 'origin' ? node.origin : null;
      return {
        kind: 'node',
        row,
        counts: line.counts,
        org,
        main:
          main === null
            ? null
            : {
                id: main.task.task_id,
                title:
                  title?.status === 'verified'
                    ? // work management on: the task's key before its title (ADR-906 section 2; WM-06)
                      keyedWords(labelOf(main.task), title.text, title.text)
                    : number === null
                      ? t('starts.task.unnamed')
                      : t('starts.task.untitled', { number: String(number) }),
                state: main.state,
                reason: main.reason,
              },
        linked: node.kind === 'session' && listed.has(node.session.task_id),
        label: origin === null ? '' : originLabel(t, origin, directory),
        // a person or agent named only by a sentence ("Name not known yet", "Agent of a member whose name is not known
        // yet"): its ID behind the copy control
        unnamed:
          origin !== null &&
          (origin.kind === 'agent' || origin.kind === 'user') &&
          [t('names.person.unknown'), t('names.agent.unknown')].includes(originLabel(t, origin, directory)),
        pinned: main !== null && main.pinned_at !== null,
        busy: main !== null && pinning.task === main.task.task_id,
        onPin,
        first: row.depth === 0,
        last: ends(index),
        open: line.open,
        onToggle,
        cut,
      };
    });
  }, [starts, lines, cut, onToggle, info, org, t, directory, pinning.task, onPin, labelOf]);
  // the hub denied the read, the key or the live channel ended with a final refusal: the neutral page, no tree kept
  if (dropped) return <LoadError code={status.code} testId="starts.hidden" retry={reload} />;
  const whole = starts !== null && starts.totals !== null && starts.nextBefore === null ? starts.totals : null;
  return (
    <FullListPage
      listId="starts.tree"
      testId="starts"
      title={t('starts.title')}
      tools={
        <button type="button" className={BUTTON} onClick={reload} data-testid="starts.reload">
          {t('starts.reload')}
        </button>
      }
      intro={
        <>
          {starts !== null && (
            // the quiet line of the data's time and the sessions in total and per model (mono, the model in words); the
            // hub counts them over the tasks of one page, so they stand here only while that page is the whole list
            <section
              className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-gray-500"
              aria-label={t('starts.models')}
              data-testid="starts.header"
            >
              <span data-testid="starts.as-of">
                {t(whole === null ? 'starts.as-of.time' : 'starts.as-of', {
                  time: formatClock(parseTime(starts.generatedAt), {
                    locale,
                    timeZone: localTimeZone(),
                    now: app.tasks.now(),
                  }),
                  count: whole === null ? '' : formatNumber(whole.sessions, locale),
                })}
              </span>
              {whole !== null && (
                <ul className="contents" data-testid="starts.totals">
                  {whole.models.map((entry) => (
                    <li
                      key={entry.model ?? ''}
                      className="flex items-center gap-2 before:content-['·']"
                      data-testid="starts.total"
                      data-model={entry.model ?? ''}
                      data-count={entry.count}
                    >
                      <span data-testid="starts.model" data-family={modelFamily(entry.model)}>
                        {modelLabel(entry.model) ?? t('starts.model.unknown')}
                      </span>
                      <span>{formatNumber(entry.count, locale)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
          {status.kind === 'error' && (
            <p role="alert" className="text-sm text-red-800" data-testid="starts.error" data-code={status.code}>
              {error(status.code).title}
            </p>
          )}
          {pinning.code !== null && (
            <p role="alert" className="text-sm text-red-800" data-testid="starts.pin.error">
              {t('starts.pin.failed', { error: error(pinning.code).title })}
            </p>
          )}
          {starts !== null && starts.more > 0 && starts.nextBefore === null && (
            // an older hub, which has no further page to ask for
            <p className="text-sm text-gray-600" data-testid="starts.more" data-count={starts.more}>
              {t('starts.more', { count: formatNumber(starts.more, locale), max: formatNumber(TASKS_MAX, locale) })}
            </p>
          )}
          {starts !== null && starts.sessionsCut && (
            <p className="text-sm text-gray-600" data-testid="starts.cut">
              {t('starts.cut', { max: formatNumber(SESSIONS_MAX, locale) })}
            </p>
          )}
        </>
      }
      tree
      items={items}
      getKey={key}
      Row={Row}
      same={sameItem}
      rowAttributes={attributes}
      page={PAGE}
      maxRows={MAX_ROWS}
      ready={starts !== null}
      hasMore={starts !== null && starts.nextBefore !== null}
      loading={more.loading}
      failed={more.failed}
      onLoadMore={loadMore}
      empty={
        starts !== null ? (
          <p className="text-sm text-gray-600" data-testid="starts.empty">
            {t('starts.empty')}
          </p>
        ) : status.kind === 'loading' ? (
          <p className="text-sm text-gray-600" data-testid="starts.loading">
            {t('starts.loading')}
          </p>
        ) : null
      }
    />
  );
}
