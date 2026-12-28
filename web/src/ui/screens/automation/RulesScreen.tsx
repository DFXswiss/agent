// The lists of automation rules (ADR-906 sections 8 and 10; work package WM-15a): the organization's page
// `/o/:org/settings/automation` of the category "Organization" with its full list `/o/:org/settings/automation/all`, and
// a topic's view "Automation" `/o/:org/topics/:topic/automation` with its full list
// `/o/:org/topics/:topic/automation/all`. A landing page shows how many rules run and are switched off and the newest ten
// that are not archived, all it reads (calm pages C3 and C4, ADR-796) - the figures and whether the organization holds as
// many rules as it may, and by which bound, are the hub's (`figures`, `full`, `full_reason`), never a count of the rows
// here (ADR-906 invariant 7); the full list shows the enabled ones first and adds the archived ones, page by page. A
// topic shows its own rules and those of the whole organization, which act on its tasks as well. Each row leads to the
// rule's page (`RuleScreen.tsx`), the one place of a rule. An admin of the organization saves one of the
// ready rules of the catalog ("New rule"); a member reads. Nothing is deleted. "New rule" waits while the list is read
// again, and once a new rule is no longer permitted - the organization is full, the reader lost the right - a catalog
// that answers late opens nothing and a dialog not submitted yet closes; a submitted one stays, so it can be recovered.
//
// The rows are the hub's (`GET /v1/orgs/{org}/rules`): a landing page reads its ten, the full list every rule that is not
// archived in one page (the hub keeps at most 200 of them). The names are the sealed `rule.profile`, and beside them the
// names of the topics the rows name (`usePageNames`); all are read again at every visit and after every write, and a
// failed read is said with "Reload".
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { requestErrorCode } from '../../../core/requests/client';
import {
  type FullReason,
  oneRowPerRule,
  readTemplates,
  type Rule,
  RULES_INCONSISTENT,
  RULES_LIVE_MAX,
  shownOrder,
  type Template,
} from '../../../core/work/automation';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { topicPath } from '../../work/topicViews';
import { PRIMARY } from '../task/look';
import { useTopicView } from '../topics/context';
import { readView } from '../work-config/hooks';
import { type Notice, NoticeLine, NotOpen, SECTION, SECTION_TITLE } from '../work-config/parts';
import { useMoreRules, usePageNames, useRuleProfiles, useRulesRead } from './hooks';
import {
  automationAllPath,
  automationPath,
  NamesFailure,
  NewRuleDialog,
  type RuleItem,
  ruleItems,
  ruleKey,
  RuleRow,
  useHandOnFocus,
} from './parts';
import { useRuleWords } from './words';
import '../../../core/i18n/lazy/automation';

/** The full list of a topic's rules. */
export const topicAllPath = (org: string, topic: string) => `${topicPath(org, topic, 'automation')}/all`;

/** What a landing page and a full list share: the read, the items, the notice and the dialog of a new rule. */
function useRuleList(org: string, topic: string | undefined, full: boolean) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  // how many pages of archived rules the list holds: every read of it reads all of them again
  const loaded = useRef(1);
  const page = useRulesRead(org, topic, full, loaded);
  const readable = page.scope === 'readable';
  // the writes of the list: each reads the rules and the names of their topics again (06-web.md section 12.2a)
  const [written, setWritten] = useState(0);
  const readAgain = () => {
    setWritten((count) => count + 1);
    page.reload();
  };
  const names = usePageNames(org, readable, written, 'list');
  const words = useRuleWords(org);
  const more = useMoreRules(org, topic, page.read.value?.archived ?? null, loaded);
  const rules = useMemo<Rule[]>(() => {
    const value = page.read.value;
    if (value === null) return [];
    // one row per rule: a rule archived between the reads of the live and the archived rules, or before a later page,
    // is in both, and its archived row wins (`oneRowPerRule`; one React key per row)
    const found = oneRowPerRule([...value.live, ...(value.archived?.items ?? []), ...more.rules]);
    // a landing page holds the newest rules alone, in the hub's order: sorted by their state they would look like the
    // first ones of the full list, which they are not
    return full ? shownOrder(found) : found;
  }, [page.read.value, more.rules, full]);
  const profiles = useRuleProfiles(org, rules);
  const items = useMemo(() => ruleItems(org, rules, profiles, words, t), [org, rules, profiles, words, t]);
  const [notice, setNotice] = useState<Notice | null>(null);
  const say = (tone: Notice['tone'], text: string, focus = false) =>
    setNotice((before) => ({ tone, text, focus, seq: (before?.seq ?? 0) + 1 }));
  const live = page.read.value?.live ?? [];
  // the hub's state of the organization's bounds (`full`, `full_reason`), never a count of the rows or the figures this
  // page holds: a topic's list and figures are its own, the bounds the organization's, and a hub that names none
  // leaves the save to say it
  const full_ = page.read.value?.full === true;
  const fullReason = page.read.value?.fullReason ?? null;
  // a new rule is offered to an admin of a list that is read and whose organization is not full (06-web.md 12.1g); it
  // waits while the list is read again - after a save the answer shown is the one before it, which may have had room
  // for one more rule (ADR-906 WM-15a point 8, as the actions of a rule's page wait for its read)
  const permitted = page.admin && readable && page.read.value !== null && !full_;
  const held = page.read.status === 'loading';
  // the state the answer of the catalog is checked against when it comes (set after each render)
  const permittedNow = useRef(permitted);
  useLayoutEffect(() => {
    permittedNow.current = permitted;
  });
  // the ready rules are read when the person asks for a new rule; an answer after the dialog was given up, after the
  // page went away, or once a new rule is no longer permitted (the organization is full, the right was lost) is dropped.
  // What the read found when it opened no dialog - it failed, or the catalog holds no ready rule - is the catalog's own
  // state, said by the calm read state with "Reload" (a failure) and gone with the next read, never a notice that stays
  const [opening, setOpening] = useState(false);
  const [templates, setTemplates] = useState<readonly Template[] | null>(null);
  const [catalog, setCatalog] = useState<null | { readonly kind: 'empty' } | { readonly kind: 'failed'; code: string }>(
    null,
  );
  const asked = useRef(0);
  useEffect(
    () => () => {
      asked.current += 1;
    },
    [],
  );
  const openNew = () => {
    if (opening || held || !permitted) return;
    asked.current += 1;
    const mine = asked.current;
    setOpening(true);
    setCatalog(null);
    readTemplates(app.tasks, org).then(
      (found) => {
        if (asked.current !== mine) return;
        setOpening(false);
        if (!permittedNow.current) return;
        if (found.length === 0) setCatalog({ kind: 'empty' });
        else setTemplates(found);
      },
      (error: unknown) => {
        if (asked.current !== mine) return;
        setOpening(false);
        if (!permittedNow.current) return;
        setCatalog({ kind: 'failed', code: requestErrorCode(error) });
      },
    );
  };
  // the catalog's state is said only while a new rule is permitted: it reports nothing once the button is gone
  const catalogLine = !permitted ? null : catalog?.kind === 'failed' ? (
    <ReadState
      read={{ answer: true, error: catalog.code, reload: openNew }}
      failed="automation.new.catalog-failed"
      loading="automation.new.opening"
      testId="automation.new.catalog"
    />
  ) : catalog?.kind === 'empty' ? (
    <p role="status" className="text-sm text-theme-text-body" data-testid="automation.new.catalog.empty">
      {t('automation.new.no-templates')}
    </p>
  ) : null;
  const dialog =
    templates === null ? null : (
      <NewRuleDialog
        org={org}
        topic={topic ?? null}
        templates={templates}
        words={words}
        permitted={permitted}
        access={page.admin && readable}
        onClose={(wrote) => {
          setTemplates(null);
          if (wrote) readAgain();
        }}
        onSaved={(label) => {
          setTemplates(null);
          // the focus goes back to "New rule", which the read after the save removes when the organization is full
          // then: the notice takes the focus where it fell to the page's body (`NoticeLine`)
          say('done', t('automation.new.saved', { name: label }), true);
          readAgain();
        }}
      />
    );
  const newButton = permitted ? <NewRuleButton opening={opening} held={held} onOpen={openNew} /> : undefined;
  // the list counts as read once the rules and the names of their topics answered (the names may have failed: then said)
  const read = page.read.status === 'ready' && (names.read.status === 'ready' || names.read.status === 'error');
  return {
    page,
    names,
    read,
    readable,
    items,
    more,
    notice,
    catalogLine,
    dialog,
    newButton,
    live,
    full: full_,
    fullReason,
  };
}

/** "New rule": it waits while the list is read again, and hands the focus on when it goes (`useHandOnFocus`). */
function NewRuleButton({
  opening,
  held,
  onOpen,
}: {
  readonly opening: boolean;
  readonly held: boolean;
  readonly onOpen: () => void;
}) {
  const { t } = useI18n();
  const ref = useHandOnFocus<HTMLButtonElement>();
  return (
    <button
      ref={ref}
      type="button"
      className={PRIMARY}
      onClick={onOpen}
      aria-disabled={opening || held}
      data-testid="automation.new.open"
    >
      {t(opening ? 'automation.new.opening' : 'automation.new.open')}
    </button>
  );
}

/** The sentence of a full organization, one true one per bound the hub names (`full_reason`): archiving a rule frees a
 *  place only among the rules that are not archived; a hub of before the reason is said without one. */
const FULL_WORDS: Record<FullReason | 'unknown', string> = {
  live: 'automation.rules.full-live',
  stored: 'automation.rules.full-stored',
  unknown: 'automation.rules.full-unknown',
};

/** The body of a landing page: the figures, the newest ten rules and the way to the full list. */
function Landing({
  org,
  topic,
  allTo,
  title,
  testId,
}: {
  readonly org: string;
  readonly topic: string | undefined;
  readonly allTo: string;
  readonly title: string;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const { page, names, read, items, notice, catalogLine, dialog, newButton, full, fullReason } = useRuleList(
    org,
    topic,
    false,
  );
  const value = page.read.value;
  // the figures are the hub's of the list's scope (ADR-906 invariant 7), shown as given; a hub that names none shows none
  const figures = value?.figures ?? null;
  // the total of the list is the hub's number of the scope's live rules (`figures.live`), never a count of the rows
  const total = figures?.live ?? null;
  const numbered = total !== null && total > OVERVIEW_LIMIT;
  const further = total === null ? value?.further === true : numbered;
  return (
    <Page
      head={
        <PageHead
          title={title}
          tools={newButton}
          info={
            <Info topic={title} testId={`${testId}.info`}>
              {t(topic === undefined ? 'automation.intro.org' : 'automation.intro.topic')}
            </Info>
          }
          testId={`${testId}.head`}
        />
      }
      testId={testId}
      data={{ 'data-read': String(read) }}
    >
      {page.scope === 'none' ? (
        <NotOpen testId={`${testId}.not-open`} />
      ) : value === null ? (
        <ReadState
          read={readView(page)}
          failed="automation.rules.failed"
          loading="automation.rules.loading"
          testId={`${testId}.read`}
        />
      ) : (
        <>
          <StaleFailure
            read={readView(page)}
            failed="automation.rules.stale"
            loading="automation.rules.loading"
            testId={`${testId}.stale`}
          />
          <NamesFailure read={names.read} reload={names.reload} />
          <NoticeLine notice={notice} testId={`${testId}.notice`} settled={page.read.status !== 'loading'} />
          {catalogLine}
          <section className={SECTION} aria-labelledby={`${testId}-rules`} data-testid={`${testId}.rules`}>
            <h2 id={`${testId}-rules`} className={SECTION_TITLE}>
              {t('automation.rules.title')}
            </h2>
            <Overview
              figures={
                figures === null
                  ? []
                  : [
                      {
                        id: 'enabled',
                        label: t('automation.figure.enabled'),
                        value: formatNumber(figures.enabled, locale),
                      },
                      {
                        id: 'disabled',
                        label: t('automation.figure.disabled'),
                        value: formatNumber(figures.disabled, locale),
                      },
                    ]
              }
              // one link to the full list, which holds the archived rules too (calm pages C3): "Show all {n}" with the
              // hub's number of the scope's live rules when it has more than ten, else "All rules, the archived ones
              // too"; a hub of before that number gets the link without a number - the page counts none of its own
              // (neither its rows nor the hub's figures added)
              {...(total !== null && { total, allTo })}
              {...(!numbered && {
                remainder: {
                  label: t(further ? 'automation.rules.show-all' : 'automation.rules.archived-link'),
                  to: allTo,
                },
              })}
              testId={`${testId}.overview`}
            >
              {items.length === 0 ? (
                <p className="text-sm text-theme-text-body" data-testid={`${testId}.empty`}>
                  {/* "New rule" is named only while it is offered */}
                  {t(newButton !== undefined ? 'automation.rules.empty-admin' : 'automation.rules.empty')}
                </p>
              ) : (
                <>
                  {further && (
                    <p className="text-sm text-theme-text-body" data-testid={`${testId}.newest`}>
                      {t('automation.rules.newest', { count: OVERVIEW_LIMIT })}
                    </p>
                  )}
                  <OverviewList<RuleItem>
                    items={items}
                    getKey={ruleKey}
                    Row={RuleRow}
                    label={t('automation.rules.title')}
                    testId={`${testId}.list`}
                  />
                </>
              )}
            </Overview>
            {page.admin && full && (
              <p className="text-sm text-theme-text-body" data-testid={`${testId}.full`}>
                {t(FULL_WORDS[fullReason ?? 'unknown'], { count: RULES_LIVE_MAX })}
              </p>
            )}
          </section>
          {!page.admin && (
            <p className="text-sm text-theme-text-body" data-testid={`${testId}.readonly`}>
              {t('automation.rules.readonly')}
            </p>
          )}
        </>
      )}
      {dialog}
    </Page>
  );
}

/** The body of a full list: every rule, the archived ones page by page. */
function AllRules({
  org,
  topic,
  back,
  testId,
}: {
  readonly org: string;
  readonly topic: string | undefined;
  readonly back: { readonly to: string; readonly label: string };
  readonly testId: string;
}) {
  const { t } = useI18n();
  // a full list only reads: a rule is added on the landing page and changed on its own page
  const { page, names, read, items, more } = useRuleList(org, topic, true);
  // reads that still differ after their one re-read are no complete list (`useRulesRead`): said as such, with "Reload"
  const inconsistent = page.read.status === 'error' && page.read.code === RULES_INCONSISTENT;
  const sorts = useMemo<readonly SortDef<RuleItem>[]>(
    // the enabled rules first, then the switched-off and the archived ones, each newest first as the hub sends them
    () => [{ id: 'order', label: t('automation.sort.order'), compare: () => 0 }],
    [t],
  );
  return (
    <FullListPage<RuleItem>
      title={t('automation.all.title')}
      back={back}
      searchLabel={t('automation.all.search')}
      searchPlaceholder={t('automation.all.search')}
      listId="work.rules"
      items={items}
      getKey={ruleKey}
      Row={RuleRow}
      text={(item) => `${item.label} ${item.scope}`}
      sorts={sorts}
      ready={page.read.value !== null}
      hasMore={more.hasMore}
      loading={more.loading}
      failed={more.failed !== null}
      onLoadMore={more.loadMore}
      testId={`${testId}.page`}
      intro={
        <>
          <span hidden data-testid={`${testId}.page.read`} data-read={read} />
          {page.read.value !== null && (
            <StaleFailure
              read={readView(page)}
              failed={inconsistent ? 'automation.rules.inconsistent-stale' : 'automation.rules.stale'}
              loading="automation.rules.loading"
              testId={`${testId}.stale`}
            />
          )}
          {page.read.value !== null && <NamesFailure read={names.read} reload={names.reload} />}
          {/* a failed further page: said above the rules read before, with "Reload" reading it again */}
          <StaleFailure
            read={{ answer: page.read.value, error: more.failed, reload: more.loadMore }}
            failed="automation.all.more-failed"
            loading="automation.rules.loading"
            testId={`${testId}.more`}
          />
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': `${testId}.item`, 'data-rule': item.rule.id })}
      empty={
        page.scope === 'none' ? (
          <NotOpen testId={`${testId}.not-open`} />
        ) : page.read.value === null ? (
          <ReadState
            read={readView(page)}
            failed={inconsistent ? 'automation.rules.inconsistent' : 'automation.rules.failed'}
            loading="automation.rules.loading"
            testId={`${testId}.read`}
          />
        ) : (
          <p className="text-sm text-theme-text-body" data-testid={`${testId}.empty`}>
            {t('automation.rules.empty')}
          </p>
        )
      }
    />
  );
}

/** The organization's page `/o/:org/settings/automation` (module comment). */
export function AutomationScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  return (
    <Landing
      key={org}
      org={org}
      topic={undefined}
      allTo={automationAllPath(org)}
      title={t('automation.title')}
      testId="automation.org"
    />
  );
}

/** The organization's full list `/o/:org/settings/automation/all` (module comment). */
export function AutomationAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  return (
    <AllRules
      key={org}
      org={org}
      topic={undefined}
      back={{ to: automationPath(org), label: t('automation.all.back') }}
      testId="automation.org.all"
    />
  );
}

/** A topic's view "Automation" `/o/:org/topics/:topic/automation` (module comment). */
export function TopicAutomationScreen() {
  const { org, topic, name } = useTopicView();
  const { t } = useI18n();
  return (
    <Landing
      key={`${org} ${topic}`}
      org={org}
      topic={topic}
      allTo={topicAllPath(org, topic)}
      title={t('automation.topic.title', { topic: name })}
      testId="automation.topic"
    />
  );
}

/** A topic's full list `/o/:org/topics/:topic/automation/all` (module comment). */
export function TopicAutomationAllScreen() {
  const { org, topic } = useTopicView();
  const { t } = useI18n();
  return (
    <AllRules
      key={`${org} ${topic}`}
      org={org}
      topic={topic}
      back={{ to: topicPath(org, topic, 'automation'), label: t('automation.all.back-topic') }}
      testId="automation.topic.all"
    />
  );
}
