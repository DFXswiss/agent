// The merge managers of an organization (the owner's decision of 2026-12-18, amending ADR-1660 sections 1 and 6): the
// people who set merge grants and the merge freeze, a dedicated right an admin of the organization gives and ends. A
// part of the merge section of the workgroup's settings, shown only while the hub has the switch `merge_requests` on.
//
// Every reader sees who manages merges and whether the reader does (the hub's `can_manage`); the form and the end of
// a manager are shown to an admin of the organization (the signed organization log), and the hub decides again and
// refuses everyone else. A right is ended, never deleted (rule E-66), so ended managers stay listed with their end on
// the list page (`MergeManagersAll.tsx`), which the card links; the card shows the newest ten who manage merges now.
// The form leaves out the managers the card knows: with more than ten it may offer one of the others, and the hub then
// answers the right that person holds already and changes nothing.
//
// The look is the DFX Work design's, as the grants of the same card: a row under a line with its name and the number
// of managers, the managers as the kit's card table (person, since, the state as ring and word, End in the row's menu
// behind its confirmation) and the design's form below it.
import { useCallback, useEffect, useId, useState } from 'react';
import { formatNumber } from '../../core/i18n';
import { endManager, listManagers, type ManagerList, ROWS_COUNTED, setManager } from '../../core/merges/api';
import type { MergeManager } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM } from '../calm/Card';
import { Info } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { knownPersonName } from '../names/names';
import { PRIMARY } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ConfirmDanger } from './ConfirmDanger';
import { useNewestRead } from './pages';
import { Again, ChangeFailed, PersonName, PersonPicker, useChange } from './parts';
import '../../core/i18n/lazy/merge';

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

/** A merge manager with what its row needs from the section or the list page. */
export interface ManagerItem {
  readonly org: string;
  readonly manager: MergeManager;
  readonly admin: boolean;
  readonly busy: boolean;
  readonly onEnd: (id: string) => void;
}

export const managerKey = (item: ManagerItem): string => item.manager.id;

/** End in the row's menu, named with the person, behind the confirmation that says what ends. */
function ManagerMenu({ item }: { readonly item: ManagerItem }) {
  const { org, manager, busy, onEnd } = item;
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  // the menu and the question name the person; one without a known name by the words and the ID, so two such
  // managers are never mistaken for each other
  const person =
    knownPersonName(t, directory, manager.person_id) ??
    `${t('names.person.unknown')} · ${t('names.id.value', { id: manager.person_id })}`;
  return (
    <ConfirmDanger
      label={t('merge.managers.end')}
      name={person}
      row
      question={t('merge.managers.end.question', { person })}
      busy={busy}
      onConfirm={() => onEnd(manager.id)}
      testId="merge.managers.end"
    />
  );
}

/** The columns of the managers table (the kit's card table); `headless`: no header names them (a row of the list
 *  page). */
export function useManagerColumns(headless = false): readonly Column<ManagerItem>[] {
  const { t } = useI18n();
  return [
    {
      id: 'person',
      header: t('merge.managers.person'),
      kind: 'title',
      cell: ({ org, manager }) => (
        <span className={manager.ended_at === null ? 'text-gray-900' : 'text-gray-500 line-through'}>
          <PersonName org={org} id={manager.person_id} testId="merge.managers.person.name" />
        </span>
      ),
    },
    {
      id: 'since',
      header: t('merge.managers.col.since'),
      kind: 'time',
      cell: ({ manager }) =>
        manager.ended_at === null ? (
          <span className="inline-flex items-center gap-1">
            {/* the header names the column from `md`; on a phone the word stands before the time */}
            <span className={headless ? '' : 'md:sr-only'}>{t('merge.managers.since')}</span>
            <TimeLabel at={Date.parse(manager.set_at)} testId="merge.managers.since" />
          </span>
        ) : null,
    },
    {
      id: 'state',
      header: t('merge.managers.col.state'),
      kind: 'status',
      cell: ({ manager }) =>
        manager.ended_at !== null ? (
          <span className="inline-flex flex-wrap items-center gap-x-2" data-testid="merge.managers.ended.line">
            <StateLabel label={t('merge.managers.ended')} ring="cancel" code="ended" testId="merge.managers.state" />
            <TimeLabel at={Date.parse(manager.ended_at)} testId="merge.managers.ended" />
          </span>
        ) : (
          <StateLabel label={t('merge.managers.active')} ring="ok" code="active" testId="merge.managers.state" />
        ),
    },
    {
      id: 'menu',
      header: t('merge.managers.actions'),
      kind: 'menu',
      cell: (item) => (item.admin && item.manager.ended_at === null ? <ManagerMenu item={item} /> : null),
    },
  ];
}

export const managerRow = (item: ManagerItem) => ({
  'data-testid': 'merge.managers.row',
  'data-manager': item.manager.id,
  'data-ended': String(item.manager.ended_at !== null),
});

/** The newest live managers in the card table. */
function ManagerTable({ items }: { readonly items: readonly ManagerItem[] }) {
  const { t } = useI18n();
  const columns = useManagerColumns();
  return (
    // the table reaches the card's edges, as the grants above it
    <div className="-mx-4 border-y border-gray-200">
      <ResponsiveTable<ManagerItem>
        label={t('merge.managers.title')}
        columns={columns}
        rows={items}
        getKey={managerKey}
        rowAttributes={managerRow}
        testId="merge.managers.list"
      />
    </div>
  );
}

/** The form to appoint a merge manager: shown only with at least one candidate, and keyed on them. */
function ManagerForm({
  candidates,
  org,
  busy,
  onSet,
}: {
  readonly candidates: readonly string[];
  readonly org: string;
  readonly busy: boolean;
  readonly onSet: (person: string) => void;
}) {
  const { t } = useI18n();
  const [person, setPerson] = useState(candidates[0]!);
  return (
    <form
      className={CARD_FORM}
      aria-label={t('merge.managers.add')}
      data-testid="merge.managers.form"
      onSubmit={(event) => {
        event.preventDefault();
        onSet(person);
      }}
    >
      <PersonPicker
        org={org}
        candidates={candidates}
        value={person}
        onChange={setPerson}
        legend={t('merge.managers.person')}
        search={t('merge.managers.person.search')}
        testId="merge.managers.person"
      />
      <button type="submit" className={`${PRIMARY} self-start`} disabled={busy} data-testid="merge.managers.save">
        {t('merge.managers.save')}
      </button>
    </form>
  );
}

export function MergeManagersSection({
  org,
  wg,
  admin,
  candidates,
}: {
  readonly org: string;
  /** The workgroup whose settings show the section: the way back of the list page. */
  readonly wg: string;
  /** Whether the reader is an admin of the organization, who gives and ends the right; the hub decides again. */
  readonly admin: boolean;
  /** The members of the organization a right may name. */
  readonly candidates: readonly string[];
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const headingId = useId();
  const [managers, setManagers] = useState<Load<ManagerList>>({ kind: 'loading' });
  const { busy, failed, act } = useChange();
  const begin = useNewestRead();
  const read = useCallback(() => {
    const isNewest = begin();
    listManagers(app.tasks, org, { state: 'live', limit: OVERVIEW_LIMIT }).then(
      (value) => isNewest() && setManagers({ kind: 'ready', value }),
      (caught: unknown) => isNewest() && setManagers({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, org, begin]);
  useEffect(read, [read]);
  // the persons who are no live merge manager as far as the read ones say (module comment), known only once the list is
  // read: while it loads or after its read failed, the form offers nobody
  const free =
    managers.kind === 'ready'
      ? candidates.filter(
          (candidate) =>
            !managers.value.managers.some((item) => item.ended_at === null && item.person_id === candidate),
        )
      : [];
  const total = managers.kind === 'ready' ? managers.value.total : null;
  const all = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings/merge-managers`;
  return (
    <section
      className="flex min-w-0 flex-col gap-4 border-t border-gray-200 pt-4"
      aria-labelledby={headingId}
      data-testid="merge.managers"
    >
      {/* a row of the card under a line: its name, the number of managers and whether the reader is one */}
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h3 id={headingId} className="m-0 text-sm font-semibold text-gray-900">
          {t('merge.managers.title')}
        </h3>
        <Info topic={t('merge.managers.title')} testId="merge.managers.info">
          {t('merge.managers.intro')}
        </Info>
        {total !== null && total > 0 && (
          <span className="font-mono text-xs text-gray-500" data-testid="merge.managers.count">
            {total > ROWS_COUNTED
              ? t('calm.list.over', { count: formatNumber(ROWS_COUNTED, locale) })
              : formatNumber(total, locale)}
          </span>
        )}
        {managers.kind === 'ready' && managers.value.canManage && (
          <StateLabel label={t('merge.managers.you')} ring="ok" wrap testId="merge.managers.you" />
        )}
      </div>
      {managers.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-600">
          {t('merge.managers.loading')}
        </p>
      )}
      {managers.kind === 'failed' && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.managers.failed" data-code={managers.code}>
          {t('merge.managers.failed')} <Again onClick={read} testId="merge.managers.retry" />
        </p>
      )}
      {managers.kind === 'ready' && (
        <Overview
          total={managers.value.total}
          bound={ROWS_COUNTED}
          more={managers.value.next !== null}
          allTo={`${all}?state=live`}
          remainder={{ label: t('merge.managers.former'), to: `${all}?state=ended` }}
          testId="merge.managers.overview"
        >
          {managers.value.managers.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="merge.managers.none">
              {t('merge.managers.none')}
            </p>
          ) : (
            <ManagerTable
              items={managers.value.managers.map((manager) => ({
                org,
                manager,
                admin,
                busy,
                onEnd: (id: string) => void act(() => endManager(app.tasks, org, id), read),
              }))}
            />
          )}
        </Overview>
      )}
      {failed !== null && <ChangeFailed failure={failed} testId="merge.managers.action_failed" />}
      {admin ? (
        free.length > 0 && (
          <ManagerForm
            key={free.join(',')}
            candidates={free}
            org={org}
            busy={busy}
            onSet={(person) => void act(() => setManager(app.tasks, org, person), read)}
          />
        )
      ) : (
        // the read-only note, one quiet line
        <p className="text-xs text-gray-500" data-testid="merge.managers.read_only">
          {t('merge.managers.read_only')}
        </p>
      )}
    </section>
  );
}
