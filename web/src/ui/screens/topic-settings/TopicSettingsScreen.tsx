// A topic's settings (ADR-906 sections 1, 2 and 10; work package WM-19b): the view `settings` of the topic shell,
// `/o/:org/topics/:topic/settings`, with four sections - the workflow the topic uses, its key (the prefix and the start
// of its numbers), the types it offers, the first ten of them with "Show all" to their full list
// `/o/:org/topics/:topic/settings/types` (calm pages C3 and C4), and its boards (WM-19d, `BoardsSection`, with a read of
// its own) -, and that full list. An admin of the organization
// sets the prefix, adds a type, offers or hides one and moves it; a member reads. The change of the workflow and the
// start of the numbers are shown, not offered: the change of the workflow moves no task in its request since #2190
// (hub-call inventory `V-PR2190-b` until a run of CI measures it within 100 ms) and is offered by the later work
// package WM-19c; the start of the numbers is over 100 ms (`V-PR2182-b`) and waits for the hub's repair.
//
// Every read of this visit is the hub's and the organization's sealed names read to the start (`useConfigPage` of
// WM-19a with the topic's key as its kind, `readTopicSettings`); every write is followed by a read of the page, and the
// actions computed from the rows wait for it (`held`). A dialog closed after it wrote something reads the page again.
import { useMemo, useState } from 'react';
import { type AppSession } from '../../../core/account/session';
import { requestErrorCode } from '../../../core/requests/client';
import { useStore } from '../../hooks/useStore';
import {
  type BuiltInRow,
  type ConfigName,
  configName,
  type IssueTypes,
  type OwnTypeRow,
  readIssueTypes,
} from '../../../core/work/config';
import { TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND } from '../../../core/work/names';
import {
  addable,
  applyToHeld,
  baseEntries,
  checkedPrefix,
  offersLikeNoList,
  prefixHolders,
  readTopicSettingsNames,
  readTopicTypes,
  readTopicWork,
  readWorkflowFacts,
  topicKey,
  type TopicTypeEntry,
  type TopicTypes,
  type TopicWork,
  TOPIC_TYPES_MAX,
  type TypesAction,
  type WorkflowFacts,
  writeTopicKey,
  putTopicTypes,
} from '../../../core/work/topic-settings';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info, InfoField, InfoRow } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { COLOR_TEXT, IconOfCode, TypeIcon } from '../../work/TypeIcon';
import { topicPath } from '../../work/topicViews';
import { PRIMARY } from '../task/look';
import { useTopicView } from '../topics/context';
import { BoardsSection } from './BoardsSection';
import { type ConfigPage, readView, useConfigPage } from '../work-config/hooks';
import {
  INPUT,
  NAME_LOCKED,
  type Notice,
  NoticeLine,
  NotOpen,
  SECTION,
  SECTION_TITLE,
  writeCode,
} from '../work-config/parts';
import '../../../core/i18n/lazy/topicconfig';
import '../../../core/i18n/lazy/work';

/** The full list of the types of a topic. */
export const typesPath = (org: string, topic: string) => `${topicPath(org, topic, 'settings')}/types`;

/** What the page reads at a visit (module comment). */
export interface SettingsRead {
  readonly work: TopicWork;
  readonly facts: WorkflowFacts | null;
  readonly types: TopicTypes;
  readonly issueTypes: IssueTypes;
}

/** The read of the page: the topic's work state and types, the organization's issue types, the workflow's facts, and
 *  the names of the workflows and the own types to the start (the topics' keys are the kind of `useConfigPage`). */
export async function readTopicSettings(app: AppSession, org: string, topic: string): Promise<SettingsRead> {
  const [work, types, issueTypes] = await Promise.all([
    readTopicWork(app.tasks, org, topic),
    readTopicTypes(app.tasks, org, topic),
    readIssueTypes(app.tasks, org),
    readTopicSettingsNames(app.tasks, org),
  ]);
  const facts = work.workflow === null ? null : await readWorkflowFacts(app.tasks, org, work.workflow);
  return { work, facts, types, issueTypes };
}

/** An entry of the topic's list as a row shows it, with what its menu does. */
interface EntryItem {
  readonly entry: TopicTypeEntry;
  readonly label: string;
  readonly named: boolean;
  /** The hub's row of a built-in type (its icon and level), else null. */
  readonly builtIn: BuiltInRow | null;
  readonly own: OwnTypeRow | null;
  readonly actions: readonly RowMenuItem[] | null;
}

const entryKey = (item: EntryItem) => `${item.entry.issueType}:${item.entry.typeId ?? ''}`;

/** The words of a type's configured name: the name, or the page's words for a missing or unreadable one. */
function nameWords(name: ConfigName, t: (key: string) => string): string {
  if (name.kind === 'named') return name.name;
  return t(name.kind === 'locked' ? 'topicconfig.type.locked' : 'topicconfig.type.unnamed');
}

/** One entry of the topic's types: its icon, its name, "Hidden" or "Archived", and an admin's menu. */
function EntryRow({ item }: RowProps<EntryItem>) {
  const { t } = useI18n();
  const { entry, own, builtIn } = item;
  return (
    <div className="flex min-w-0 items-center gap-3" data-testid="topicconfig.type" data-type={entryKey(item)}>
      {builtIn !== null && (
        <TypeIcon type={{ builtIn: builtIn.type, icon: builtIn.icon, name: null, color: null, level: builtIn.level }} />
      )}
      {own !== null && (
        <span
          className={`inline-flex shrink-0 ${own.color === null ? 'text-theme-work-type-task' : COLOR_TEXT[own.color]}`}
        >
          <IconOfCode code={own.icon} />
        </span>
      )}
      <span
        className={`min-w-0 flex-1 [overflow-wrap:anywhere] ${item.named ? 'text-theme-text' : 'italic text-theme-text-muted'}`}
        data-testid="topicconfig.type.name"
      >
        {item.label}
      </span>
      {entry.hidden && (
        <span className="shrink-0 text-xs text-theme-text-muted" data-testid="topicconfig.type.hidden">
          {t('topicconfig.types.hidden')}
        </span>
      )}
      {own?.archived === true && (
        <span className="shrink-0 text-xs text-theme-text-muted" data-testid="topicconfig.type.archived">
          {t('topicconfig.types.archived')}
        </span>
      )}
      {item.actions !== null && (
        <RowMenu name={item.label} items={item.actions} testId="topicconfig.type.menu" flipUp />
      )}
    </div>
  );
}

/** What the view and the full list share: the read, the rows of the types, the notice and the dialogs. */
function useTopicSettings(org: string, topic: string) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const page: ConfigPage<SettingsRead> = useConfigPage(org, TOPIC_KEY_KIND, (session) =>
    readTopicSettings(session, org, topic),
  );
  const scope = useStore((state) => state.events[org], app.store);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [dialog, setDialog] = useState<'key' | 'add' | null>(null);
  const [acting, setActing] = useState(false);
  // a write is on its way or its re-read has not answered: the rows are the old read, so no action computed from them
  // is offered until the hub's list is read again (WM-19a, "the hold until the re-read")
  const held = acting || page.read.status === 'loading';
  const value = page.read.value;
  const own = useMemo(() => value?.issueTypes.types ?? [], [value]);
  const entries = useMemo(() => (value === null ? [] : baseEntries(value.types, own)), [value, own]);
  const say = (tone: Notice['tone'], text: string, focus = false) =>
    setNotice((before) => ({ tone, text, focus, seq: (before?.seq ?? 0) + 1 }));
  const labelOf = (entry: TopicTypeEntry): { label: string; named: boolean } => {
    if (entry.typeId === null) return { label: t(`work.type.${entry.issueType}`), named: true };
    const name = configName(scope, TYPE_KIND, entry.typeId);
    return { label: nameWords(name, t), named: name.kind === 'named' };
  };
  /** The words of what `action` did with the type `name`, now at `place`. */
  const doneText = (action: TypesAction, name: string, place: number) => {
    if (action.kind === 'move') return t('topicconfig.types.moved', { name, place });
    if (action.kind === 'add') return t('topicconfig.types.added', { name });
    return t(action.kind === 'hide' ? 'topicconfig.types.hidden-done' : 'topicconfig.types.offered', { name });
  };
  /** Applies `action` to the list the hub holds right before the write (`applyToHeld`; the page's read is older),
   *  stores it and says what it did or why it did nothing, then reads the page again; the rows' actions wait from the
   *  first read until the page's re-read answered (`held`). */
  const act = async (action: TypesAction, name: string, focus: boolean) => {
    setActing(true);
    try {
      const applied = await applyToHeld(app.tasks, org, topic, action, own);
      if (applied.kind === 'last') say('failed', t('topicconfig.types.last-offered'), focus);
      else if (applied.kind === 'changed') say('failed', t('topicconfig.types.changed', { name }), focus);
      else {
        await putTopicTypes(app.tasks, org, topic, applied.entries);
        say('done', doneText(action, name, applied.place), focus);
      }
    } catch (error) {
      say('failed', t('topicconfig.types.failed', { reason: reason(requestErrorCode(error)) }), focus);
    }
    setActing(false);
    page.reload();
  };
  // a hidden entry stays in the list (marked), so only a move lets a row leave its place and the focus fall
  const items = (): EntryItem[] =>
    entries.map((entry, index) => {
      const { label, named } = labelOf(entry);
      const row = entry.typeId === null ? null : (own.find((found) => found.id === entry.typeId) ?? null);
      const builtIn = value?.issueTypes.builtIn.find((found) => found.type === entry.issueType) ?? null;
      const actions: RowMenuItem[] = [
        entry.hidden
          ? {
              id: 'offer',
              label: t('topicconfig.types.offer'),
              disabled: held,
              onSelect: () => void act({ kind: 'offer', entry }, label, false),
              testId: 'topicconfig.type.offer',
            }
          : {
              id: 'hide',
              label: t('topicconfig.types.hide'),
              disabled: held,
              onSelect: () => void act({ kind: 'hide', entry }, label, false),
              testId: 'topicconfig.type.hide',
            },
        {
          id: 'up',
          label: t('topicconfig.types.up'),
          disabled: held || index === 0,
          onSelect: () => void act({ kind: 'move', entry, by: -1 }, label, true),
          testId: 'topicconfig.type.up',
        },
        {
          id: 'down',
          label: t('topicconfig.types.down'),
          disabled: held || index === entries.length - 1,
          onSelect: () => void act({ kind: 'move', entry, by: 1 }, label, true),
          testId: 'topicconfig.type.down',
        },
      ];
      return { entry, label, named, builtIn, own: row, actions: page.admin ? actions : null };
    });
  // the prefix is one write: a dialog closed without "Save" wrote nothing, so the page keeps its read
  const closed = () => setDialog(null);
  const candidates = addable(entries, own);
  const saved = (text: string) => {
    setDialog(null);
    say('done', text);
    page.reload();
  };
  const dialogElement =
    dialog === null || value === null ? null : dialog === 'key' ? (
      <KeyDialog org={org} topic={topic} onClose={closed} onSaved={saved} />
    ) : (
      <AddDialog
        candidates={candidates}
        labelOf={labelOf}
        onClose={() => setDialog(null)}
        onAdd={(added) => {
          setDialog(null);
          // the last type there was to add: "Add a type" goes with the re-read, so the notice takes the focus
          void act({ kind: 'add', entry: added }, labelOf(added).label, candidates.length === 1);
        }}
      />
    );
  return { page, entries, items, notice, held, dialogElement, open: setDialog, own, labelOf };
}

/** The dialog of the topic's prefix (module comment of `core/work/topic-settings.ts`). */
function KeyDialog({
  org,
  topic,
  onClose,
  onSaved,
}: {
  readonly org: string;
  readonly topic: string;
  readonly onClose: () => void;
  readonly onSaved: (text: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const scope = useStore((state) => state.events[org], app.store);
  const held = topicKey(scope, topic);
  const [text, setText] = useState(held.kind === 'set' ? held.key : '');
  const [problem, setProblem] = useState<'invalid' | 'taken' | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const save = async () => {
    const prefix = checkedPrefix(text);
    if (prefix === null) {
      setProblem('invalid');
      return;
    }
    // a prefix another topic holds or held: a key would resolve to two topics (`key_taken` of the agent tool)
    if (prefixHolders(scope, topic, prefix).length > 0) {
      setProblem('taken');
      return;
    }
    setProblem(null);
    if (held.kind === 'set' && held.key === prefix) {
      onSaved(t('topicconfig.key.saved', { prefix }));
      return;
    }
    setBusy(true);
    setFailure(null);
    try {
      await writeTopicKey(app.tasks, org, topic, prefix);
      onSaved(t('topicconfig.key.saved', { prefix }));
    } catch (error) {
      setFailure(writeCode(error));
      setBusy(false);
    }
  };
  return (
    <Sheet title={t('topicconfig.key.dialog')} testId="topicconfig.key.dialog" busy={busy} onClose={onClose}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="topicconfig.key.form"
      >
        <div className="flex min-w-0 flex-col gap-1">
          <InfoField
            info={
              <Info topic={t('topicconfig.key.prefix')} testId="topicconfig.key.prefix.info">
                {t('topicconfig.key.rule')}
              </Info>
            }
          >
            <div className="flex min-w-0 flex-col gap-1">
              <label htmlFor={`${topic}-prefix`} className="text-sm font-medium text-theme-text">
                {t('topicconfig.key.prefix')}
              </label>
              <input
                id={`${topic}-prefix`}
                className={`${INPUT} font-mono uppercase`}
                value={text}
                maxLength={10}
                disabled={busy}
                autoCapitalize="characters"
                aria-invalid={problem !== null ? true : undefined}
                aria-describedby={problem !== null ? `${topic}-prefix-rule` : undefined}
                onChange={(event) => setText(event.target.value)}
                data-testid="topicconfig.key.field"
              />
            </div>
          </InfoField>
          {problem !== null && (
            <p
              id={`${topic}-prefix-rule`}
              className="text-xs text-theme-danger-text"
              data-testid="topicconfig.key.rule"
              data-problem={problem}
            >
              {t(problem === 'taken' ? 'topicconfig.key.taken' : 'topicconfig.key.rule')}
            </p>
          )}
        </div>
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="topicconfig.key.saving">
            {t('topicconfig.key.saving')}
          </p>
        )}
        {failure !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="topicconfig.key.failed"
            data-code={failure}
          >
            {failure === NAME_LOCKED
              ? t('topicconfig.key.locked-failed')
              : t('topicconfig.key.failed', { reason: reason(failure) })}
          </p>
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={onClose}
            data-testid="topicconfig.key.cancel"
          >
            {t('topicconfig.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="topicconfig.key.save">
            {t('topicconfig.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** The dialog that adds a type the topic's list does not name yet: one choice of a closed list, written on "Add". */
function AddDialog({
  candidates,
  labelOf,
  onClose,
  onAdd,
}: {
  readonly candidates: readonly TopicTypeEntry[];
  readonly labelOf: (entry: TopicTypeEntry) => { label: string };
  readonly onClose: () => void;
  readonly onAdd: (entry: TopicTypeEntry) => void;
}) {
  const { t } = useI18n();
  const [chosen, setChosen] = useState(0);
  return (
    <Sheet title={t('topicconfig.add.dialog')} testId="topicconfig.add.dialog" onClose={onClose}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          onAdd(candidates[chosen]!);
        }}
        data-testid="topicconfig.add.form"
      >
        <div className="flex min-w-0 flex-col gap-1">
          <label htmlFor="topicconfig-add" className="text-sm font-medium text-theme-text">
            {t('topicconfig.add.type')}
          </label>
          <select
            id="topicconfig-add"
            className={INPUT}
            value={chosen}
            onChange={(event) => setChosen(Number(event.target.value))}
            data-testid="topicconfig.add.choice"
          >
            {candidates.map((entry, index) => (
              <option key={`${entry.issueType}:${entry.typeId ?? ''}`} value={index}>
                {labelOf(entry).label}
              </option>
            ))}
          </select>
        </div>
        <DialogActions>
          <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="topicconfig.add.cancel">
            {t('topicconfig.cancel')}
          </button>
          <button type="submit" className={PRIMARY} data-testid="topicconfig.add.save">
            {t('topicconfig.add.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** Before the first change of a topic without a list: the change stores a list the topic keeps for good (the hub drops
 *  none), so this warning stands on both pages that offer the change, never behind the (i). */
function FirstListWarning({ shown }: { readonly shown: boolean }) {
  const { t } = useI18n();
  if (!shown) return null;
  return (
    <p className="text-sm text-amber-800" data-testid="topicconfig.types.first">
      {t('topicconfig.types.default.first')}
    </p>
  );
}

/** The view `settings` of a topic (module comment). */
export function TopicSettingsScreen() {
  const { org, topic, name } = useTopicView();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const settings = useTopicSettings(org, topic);
  const { page, entries, notice, held, dialogElement, open, own } = settings;
  const scope = useStore((state) => state.events[org], app.store);
  const value = page.read.value;
  /** Whether the topic has a list that offers only archived types, so it does not apply. */
  const fallback = value !== null && value.types.listed && offersLikeNoList(value.types, own);
  const key = topicKey(scope, topic);
  // a sentence of its own for a workflow whose name is missing or cannot be opened here, never a phrase put in for
  // the name
  const workflowWords = (facts: WorkflowFacts) => {
    const counts = { statuses: facts.liveStatuses, transitions: facts.liveTransitions };
    const flow = configName(scope, WORKFLOW_KIND, facts.id);
    if (flow.kind === 'named') return t('topicconfig.workflow.own', { name: flow.name, ...counts });
    return t(flow.kind === 'locked' ? 'topicconfig.workflow.own-locked' : 'topicconfig.workflow.own-unnamed', counts);
  };
  const head = <PageHead title={t('topicconfig.title', { topic: name })} testId="topicconfig.head" />;
  return (
    <Page head={head} testId="topicconfig" data={{ 'data-read': String(page.read.status === 'ready') }}>
      {page.scope === 'none' ? (
        <NotOpen testId="topicconfig.not-open" />
      ) : value === null ? (
        <ReadState
          read={readView(page)}
          failed="topicconfig.failed"
          loading="topicconfig.loading"
          testId="topicconfig.read"
        />
      ) : (
        <>
          <StaleFailure
            read={readView(page)}
            failed="topicconfig.stale"
            loading="topicconfig.loading"
            testId="topicconfig.stale"
          />
          <NoticeLine notice={notice} testId="topicconfig.notice" settled={page.read.status !== 'loading'} />
          <section className={SECTION} aria-labelledby="topicconfig-workflow" data-testid="topicconfig.workflow">
            <h2 id="topicconfig-workflow" className={SECTION_TITLE}>
              {t('topicconfig.workflow.title')}
            </h2>
            <p className="text-sm text-theme-text-body" data-testid="topicconfig.workflow.used">
              {value.facts === null ? t('topicconfig.workflow.built-in') : workflowWords(value.facts)}
            </p>
          </section>
          <section className={SECTION} aria-labelledby="topicconfig-key" data-testid="topicconfig.key">
            <InfoRow
              info={
                <Info topic={t('topicconfig.key.title')} testId="topicconfig.key.info">
                  {t('topicconfig.key.info')}
                </Info>
              }
            >
              <h2 id="topicconfig-key" className={SECTION_TITLE}>
                {t('topicconfig.key.title')}
              </h2>
            </InfoRow>
            <p className="text-sm text-theme-text-body" data-testid="topicconfig.key.state" data-key={key.kind}>
              {key.kind === 'set'
                ? t('topicconfig.key.set', { prefix: key.key })
                : t(key.kind === 'locked' ? 'topicconfig.key.locked' : 'topicconfig.key.none')}
            </p>
            {key.kind === 'set' && key.former.length > 0 && (
              <p className="text-sm text-theme-text-muted" data-testid="topicconfig.key.former">
                {t('topicconfig.key.former', { prefixes: key.former.join(', ') })}
              </p>
            )}
            <p className="text-sm text-theme-text-body" data-testid="topicconfig.key.numbers">
              {value.work.keys === null ? (
                t('topicconfig.start.none')
              ) : (
                <>
                  {t('topicconfig.start.started')}{' '}
                  <TimeLabel at={Date.parse(value.work.keys.startedAt)} testId="topicconfig.start.at" />
                </>
              )}
            </p>
            {page.admin && key.kind !== 'locked' && (
              <button
                type="button"
                className={`${DIALOG_BUTTON} self-start`}
                onClick={() => open('key')}
                data-testid="topicconfig.key.edit"
              >
                {t(key.kind === 'set' ? 'topicconfig.key.change' : 'topicconfig.key.add')}
              </button>
            )}
          </section>
          <section className={SECTION} aria-labelledby="topicconfig-types" data-testid="topicconfig.types">
            <InfoRow
              info={
                <Info topic={t('topicconfig.types.title')} testId="topicconfig.types.info">
                  {value.types.listed
                    ? t(fallback ? 'topicconfig.types.fallback.info' : 'topicconfig.types.listed')
                    : t('topicconfig.types.default.info')}
                </Info>
              }
            >
              <h2 id="topicconfig-types" className={SECTION_TITLE}>
                {t('topicconfig.types.title')}
              </h2>
            </InfoRow>
            {/* that there is no list yet, or one that offers nothing usable, is a state: it stays on the page */}
            {!value.types.listed && (
              <p className="text-sm text-theme-text-body" data-testid="topicconfig.types.default">
                {t('topicconfig.types.default')}
              </p>
            )}
            <FirstListWarning shown={page.admin && !value.types.listed} />
            {fallback && (
              <p className="text-sm text-theme-text-body" data-testid="topicconfig.types.fallback">
                {t('topicconfig.types.fallback')}
              </p>
            )}
            <Overview total={entries.length} allTo={typesPath(org, topic)} testId="topicconfig.types.overview">
              <OverviewList<EntryItem>
                items={settings.items()}
                getKey={entryKey}
                Row={EntryRow}
                label={t('topicconfig.types.title')}
                testId="topicconfig.types.list"
              />
            </Overview>
            {page.admin && addable(entries, own).length > 0 && entries.length < TOPIC_TYPES_MAX && (
              <button
                type="button"
                className={`${DIALOG_BUTTON} self-start`}
                disabled={held}
                onClick={() => open('add')}
                data-testid="topicconfig.types.add"
              >
                {t('topicconfig.types.add')}
              </button>
            )}
          </section>
          <BoardsSection org={org} topic={topic} />
          {!page.admin && (
            <p className="text-sm text-theme-text-body" data-testid="topicconfig.readonly">
              {t('topicconfig.readonly')}
            </p>
          )}
        </>
      )}
      {dialogElement}
    </Page>
  );
}

/** The full list of the types of a topic, `/o/:org/topics/:topic/settings/types` (module comment). */
export function TopicTypesAllScreen() {
  const { org, topic, name } = useTopicView();
  const { t } = useI18n();
  const settings = useTopicSettings(org, topic);
  const { page, notice } = settings;
  const all = settings.items();
  const sorts = useMemo<readonly SortDef<EntryItem>[]>(
    // in the topic's order: the order the items come in
    () => [{ id: 'order', label: t('topicconfig.sort.order'), compare: () => 0 }],
    [t],
  );
  return (
    <FullListPage<EntryItem>
      title={t('topicconfig.types.all', { topic: name })}
      back={{ to: topicPath(org, topic, 'settings'), label: t('topicconfig.types.back') }}
      searchLabel={t('topicconfig.types.search')}
      searchPlaceholder={t('topicconfig.types.search')}
      listId="topic.types"
      items={all}
      getKey={entryKey}
      Row={EntryRow}
      text={(item) => item.label}
      sorts={sorts}
      ready={page.read.value !== null}
      testId="topicconfig.types.page"
      intro={
        <>
          <span hidden data-testid="topicconfig.types.page.read" data-read={page.read.status === 'ready'} />
          {page.read.value !== null && (
            <StaleFailure
              read={readView(page)}
              failed="topicconfig.stale"
              loading="topicconfig.loading"
              testId="topicconfig.stale"
            />
          )}
          <NoticeLine notice={notice} testId="topicconfig.notice" settled={page.read.status !== 'loading'} />
          <FirstListWarning shown={page.admin && page.read.value?.types.listed === false} />
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': 'topicconfig.types.item', 'data-type': entryKey(item) })}
      empty={
        page.scope === 'none' ? (
          <NotOpen testId="topicconfig.not-open" />
        ) : (
          <ReadState
            read={readView(page)}
            failed="topicconfig.failed"
            loading="topicconfig.loading"
            testId="topicconfig.read"
          />
        )
      }
    />
  );
}
