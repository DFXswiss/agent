// The merge managers of an organization (the owner's decision of 2026-12-18, amending ADR-1660 sections 1 and 6): the
// people who set merge grants and the merge freeze, a dedicated right an admin of the organization gives and ends. A
// part of the merge section of the workgroup's settings, shown only while the hub has the switch `merge_requests` on.
//
// Every reader sees who manages merges and whether the reader does (the hub's `can_manage`); the form and the end of
// a manager are shown to an admin of the organization (the signed organization log), and the hub decides again and
// refuses everyone else. A right is ended, never deleted (rule E-66), so ended managers stay listed with their end.
import { useCallback, useEffect, useId, useState } from 'react';
import { endManager, listManagers, type ManagerList, setManager } from '../../core/merges/api';
import type { MergeManager } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { TimeLabel } from '../calm/TimeLabel';
import type { RowProps } from '../lists/WindowedList';
import { useI18n } from '../i18n';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ConfirmDanger } from './ConfirmDanger';
import { type ChangeFailure, ChangeFailed, changeFailure, PersonName } from './parts';
import '../../core/i18n/lazy/merge';

const BUTTON =
  'min-h-11 self-start rounded border border-gray-400 px-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 disabled:opacity-60';
const FIELD = 'min-h-11 rounded border border-gray-400 px-2';

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

interface ManagerItem {
  readonly org: string;
  readonly manager: MergeManager;
  readonly admin: boolean;
  readonly busy: boolean;
  readonly onEnd: (id: string) => void;
}

const managerKey = (item: ManagerItem): string => item.manager.id;

function ManagerRow({ item }: RowProps<ManagerItem>) {
  const { org, manager, admin, busy, onEnd } = item;
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const person = knownPersonName(t, directory, manager.person_id) ?? t('names.person.unknown');
  const ended = manager.ended_at !== null;
  return (
    <div
      className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm"
      data-testid="merge.managers.row"
      data-manager={manager.id}
      data-ended={ended}
    >
      <span className={ended ? 'text-gray-600 line-through' : ''}>
        <PersonName org={org} id={manager.person_id} testId="merge.managers.person.name" />
      </span>
      {!ended && (
        <span className="text-gray-700">
          {t('merge.managers.since')} <TimeLabel at={Date.parse(manager.set_at)} testId="merge.managers.since" />
        </span>
      )}
      {ended && (
        <span className="font-medium text-gray-800" data-testid="merge.managers.ended.line">
          {t('merge.managers.ended')} <TimeLabel at={Date.parse(manager.ended_at!)} testId="merge.managers.ended" />
        </span>
      )}
      {admin && !ended && (
        <ConfirmDanger
          label={t('merge.managers.end')}
          menuLabel={`${t('merge.managers.end')}: ${person}`}
          question={t('merge.managers.end.question', { person })}
          busy={busy}
          onConfirm={() => onEnd(manager.id)}
          testId="merge.managers.end"
        />
      )}
    </div>
  );
}

/** The first ten managers, the rest in place on request (calm pages C3). */
function ManagerRows({ items }: { readonly items: readonly ManagerItem[] }) {
  const { t } = useI18n();
  const rest = items.slice(OVERVIEW_LIMIT);
  return (
    <div className="flex flex-col gap-2">
      <OverviewList
        items={items}
        getKey={managerKey}
        Row={ManagerRow}
        label={t('merge.managers.title')}
        testId="merge.managers.list"
      />
      {rest.length > 0 && (
        <Disclosure summary={t('merge.managers.all', { count: String(items.length) })} testId="merge.managers.all">
          <OverviewList
            items={rest}
            getKey={managerKey}
            Row={ManagerRow}
            label={t('merge.managers.title')}
            limit={rest.length}
            testId="merge.managers.rest"
          />
        </Disclosure>
      )}
    </div>
  );
}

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
  const directory = useDirectory(org, true);
  const id = useId();
  const [person, setPerson] = useState(candidates[0] ?? '');
  const valid = candidates.includes(person);
  return (
    <form
      className="flex flex-col gap-2"
      data-testid="merge.managers.form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !busy) onSet(person);
      }}
    >
      <h4 className="text-sm font-semibold">{t('merge.managers.add')}</h4>
      <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-person`}>
        {t('merge.managers.person')}
        <select
          id={`${id}-person`}
          className={FIELD}
          value={person}
          onChange={(event) => setPerson(event.target.value)}
          data-testid="merge.managers.person"
        >
          {candidates.map((candidate) => (
            <option key={candidate} value={candidate}>
              {/* an option holds text only: a person without a known name is told apart by the ID beside the words */}
              {knownPersonName(t, directory, candidate) ??
                `${t('names.person.unknown')} · ${t('names.id.value', { id: candidate })}`}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" className={BUTTON} disabled={!valid || busy} data-testid="merge.managers.save">
        {t('merge.managers.save')}
      </button>
    </form>
  );
}

export function MergeManagersSection({
  org,
  admin,
  candidates,
}: {
  readonly org: string;
  /** Whether the reader is an admin of the organization, who gives and ends the right; the hub decides again. */
  readonly admin: boolean;
  /** The members of the organization a right may name. */
  readonly candidates: readonly string[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const headingId = useId();
  const [managers, setManagers] = useState<Load<ManagerList>>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<ChangeFailure | null>(null);
  const read = useCallback(() => {
    listManagers(app.tasks, org).then(
      (value) => setManagers({ kind: 'ready', value }),
      (caught: unknown) => setManagers({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, org]);
  useEffect(read, [read]);
  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setFailed(null);
    try {
      await work();
      read();
    } catch (caught) {
      setFailed(changeFailure(caught));
    } finally {
      setBusy(false);
    }
  };
  const live = managers.kind === 'ready' ? managers.value.managers.filter((item) => item.ended_at === null) : [];
  const free = candidates.filter((candidate) => !live.some((item) => item.person_id === candidate));
  return (
    <section className="flex flex-col gap-3" aria-labelledby={headingId} data-testid="merge.managers">
      <h3 id={headingId} className="text-base font-semibold">
        {t('merge.managers.title')}
      </h3>
      <p className="text-sm text-gray-800">{t('merge.managers.intro')}</p>
      {managers.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700">
          {t('merge.managers.loading')}
        </p>
      )}
      {managers.kind === 'failed' && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.managers.failed" data-code={managers.code}>
          {t('merge.managers.failed')}
        </p>
      )}
      {managers.kind === 'ready' &&
        (managers.value.managers.length === 0 ? (
          <p className="text-sm text-gray-800" data-testid="merge.managers.none">
            {t('merge.managers.none')}
          </p>
        ) : (
          <ManagerRows
            items={managers.value.managers.map((manager) => ({
              org,
              manager,
              admin,
              busy,
              onEnd: (id: string) => void act(() => endManager(app.tasks, org, id)),
            }))}
          />
        ))}
      {managers.kind === 'ready' && managers.value.cut && (
        <p className="text-xs text-gray-700">{t('merge.managers.cut')}</p>
      )}
      {managers.kind === 'ready' && managers.value.canManage && (
        <p className="text-sm text-gray-800" data-testid="merge.managers.you">
          {t('merge.managers.you')}
        </p>
      )}
      {admin ? (
        free.length > 0 && (
          <ManagerForm
            key={free.join(',')}
            candidates={free}
            org={org}
            busy={busy}
            onSet={(person) => void act(() => setManager(app.tasks, org, person))}
          />
        )
      ) : (
        <p className="text-sm text-gray-700" data-testid="merge.managers.read_only">
          {t('merge.managers.read_only')}
        </p>
      )}
      {failed !== null && <ChangeFailed failure={failed} testId="merge.managers.action_failed" />}
    </section>
  );
}
