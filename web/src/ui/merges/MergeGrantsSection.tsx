// The merge grants of a workgroup and the merge freeze of its organization (ADR-1660 sections 1 and 6;
// contracts/changes/HUB-MERGE-REQUESTS.md): a section of the workgroup's settings, shown only while the hub has the
// switch `merge_requests` on. Every reader sees who may ask the hub to merge which repository into which base, and
// whether merges are frozen; nothing is granted by a role or by GitHub.
//
// Setting and revoking a grant and freezing merges is a separate right the hub decides (ADR-1660 names `org:admin`;
// the owner may give it a right of its own): the controls are shown to `manage`, which the settings page passes as
// the hub's answer of who may manage merges (today the admins of the organization), and the hub refuses everyone else.
// A grant for a release base (`staging`, `main`) is a release grant, said so beside the form.
//
// The look is the DFX Work design's, as the other cards of the settings page: one card (`CARD_SECTION`), the grants as
// the kit's card table (person, repository and base, until, the state as ring and word, Revoke in the row's menu), the
// design's form below it (fields one under the other, at most 560 px, the primary button left below them) and the
// freeze as one row with its state as ring and word and its action.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { type GrantList, listGrants, loadFreeze, revokeGrant, setFreeze, setGrant } from '../../core/merges/api';
import { isBranch, isReleaseBase, type MergeFreeze, type MergeGrant } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { NameWithId } from '../calm/NameWithId';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { RowMenu } from '../calm/RowMenu';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { useI18n } from '../i18n';
import { knownPersonName } from '../names/names';
import { BUTTON as KIT_BUTTON, PRIMARY } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/merge';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

/** A grant of the table with what its row needs from the section. */
interface GrantItem {
  readonly org: string;
  readonly grant: MergeGrant;
  readonly manage: boolean;
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
}

const grantKey = (item: GrantItem): string => item.grant.id;

/** The name of a person, or the words for one whose name the browser does not know (calm pages C9: never the bare
 *  ID); the ID only on demand, behind the shared copy control. */
export function PersonName({
  org,
  id,
  testId,
}: {
  readonly org: string;
  readonly id: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const known = knownPersonName(t, directory, id);
  if (known !== undefined) return <span data-testid={testId}>{known}</span>;
  return <NameWithId name={t('merge.person.unknown')} id={id} testId={testId} />;
}

/** Revoke in the row's menu, named with the person, the repository and the base. */
function GrantMenu({ item }: { readonly item: GrantItem }) {
  const { org, grant, busy, onRevoke } = item;
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const person = knownPersonName(t, directory, grant.person_id) ?? t('merge.person.unknown');
  return (
    <RowMenu
      name={`${person}, ${grant.repo}, ${grant.base}`}
      items={[
        {
          id: 'revoke',
          label: t('merge.grants.revoke'),
          danger: true,
          disabled: busy,
          onSelect: () => onRevoke(grant.id),
          testId: 'merge.grants.revoke',
        },
      ]}
      testId="merge.grants.menu"
    />
  );
}

/** The columns of the grants table (the kit's card table). */
function useGrantColumns(): readonly Column<GrantItem>[] {
  const { t } = useI18n();
  return [
    {
      id: 'person',
      header: t('merge.grants.person'),
      kind: 'title',
      cell: ({ org, grant }) => <PersonName org={org} id={grant.person_id} testId="merge.grants.person.name" />,
    },
    {
      id: 'target',
      header: t('merge.grants.col.target'),
      cell: ({ grant }) => (
        <span
          className={`font-mono text-xs ${grant.revoked_at === null ? 'text-gray-900' : 'text-gray-500 line-through'}`}
        >
          {t('merge.grants.target', { repo: grant.repo, base: grant.base })}
        </span>
      ),
    },
    {
      id: 'until',
      header: t('merge.grants.col.until'),
      kind: 'time',
      cell: ({ grant }) =>
        grant.until !== null && grant.revoked_at === null ? (
          <span className="inline-flex items-center gap-1" data-testid="merge.grants.until.line">
            {/* the header names the column from `md`; on a phone the word stands before the time */}
            <span className="md:sr-only">{t('merge.grants.until')}</span>
            <TimeLabel at={Date.parse(grant.until)} testId="merge.grants.until" />
          </span>
        ) : null,
    },
    {
      id: 'state',
      header: t('merge.grants.col.state'),
      kind: 'status',
      cell: ({ grant }) =>
        grant.revoked_at !== null ? (
          <span className="inline-flex flex-wrap items-center gap-x-2" data-testid="merge.grants.revoked.line">
            <StateLabel label={t('merge.grants.revoked')} ring="cancel" code="revoked" testId="merge.grants.state" />
            <TimeLabel at={Date.parse(grant.revoked_at)} testId="merge.grants.revoked" />
          </span>
        ) : grant.release ? (
          <StateLabel label={t('merge.grants.release.state')} ring="merge" code="release" testId="merge.grants.state" />
        ) : (
          <StateLabel label={t('merge.grants.active')} ring="ok" code="active" testId="merge.grants.state" />
        ),
    },
    {
      id: 'menu',
      header: t('merge.grants.actions'),
      kind: 'menu',
      cell: (item) => (item.manage && item.grant.revoked_at === null ? <GrantMenu item={item} /> : null),
    },
  ];
}

const grantRow = (item: GrantItem) => ({
  'data-testid': 'merge.grants.row',
  'data-grant': item.grant.id,
  'data-revoked': String(item.grant.revoked_at !== null),
});

/** The first ten grants in the card table, the rest in place on request (calm pages C3). */
function GrantTable({ items }: { readonly items: readonly GrantItem[] }) {
  const { t } = useI18n();
  const columns = useGrantColumns();
  const rest = items.slice(OVERVIEW_LIMIT);
  return (
    <>
      {/* the table reaches the card's edges, as the profiles table of the same page */}
      <div className="-mx-4 border-y border-gray-200">
        <ResponsiveTable<GrantItem>
          label={t('merge.grants.title')}
          columns={columns}
          rows={items}
          getKey={grantKey}
          rowAttributes={grantRow}
          testId="merge.grants.list"
        />
      </div>
      {rest.length > 0 && (
        <Disclosure summary={t('merge.grants.all', { count: String(items.length) })} testId="merge.grants.all">
          <div className="-mx-4 border-y border-gray-200">
            <ResponsiveTable<GrantItem>
              label={t('merge.grants.title')}
              columns={columns}
              rows={rest}
              limit={rest.length}
              getKey={grantKey}
              rowAttributes={grantRow}
              testId="merge.grants.rest"
            />
          </div>
        </Disclosure>
      )}
    </>
  );
}

/** One person a grant may name, as a choice of the form's searchable picker (ADR-086: the members grow with the
 *  organization). */
interface PersonChoice {
  readonly id: string;
  readonly name: string;
  readonly group: string;
  readonly chosen: boolean;
  readonly choose: (id: string) => void;
}

const choiceKey = (item: PersonChoice): string => item.id;
const choiceText = (item: PersonChoice): string => item.name;

function PersonRow({ item }: RowProps<PersonChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="radio"
        name={item.group}
        checked={item.chosen}
        onChange={() => item.choose(item.id)}
        data-testid="merge.grants.person.choice"
      />
      {item.name}
    </label>
  );
}

function GrantForm({
  candidates,
  org,
  busy,
  onGrant,
}: {
  readonly candidates: readonly string[];
  readonly org: string;
  readonly busy: boolean;
  readonly onGrant: (person: string, repo: string, base: string, until: string | null) => void;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const id = useId();
  const [person, setPerson] = useState(candidates[0] ?? '');
  const [repo, setRepo] = useState('');
  const [base, setBase] = useState('develop');
  // the end as the browser's local date and time (`datetime-local`), sent as UTC; empty: no end
  const [until, setUntil] = useState('');
  const untilAt = until === '' ? null : new Date(until);
  const untilValid = untilAt === null || !Number.isNaN(untilAt.getTime());
  const valid = candidates.includes(person) && REPO.test(repo) && isBranch(base) && untilValid;
  const choices = useMemo(
    () =>
      candidates.map((candidate) => ({
        id: candidate,
        name: knownPersonName(t, directory, candidate) ?? t('merge.person.unknown'),
        group: `${id}-person`,
        chosen: candidate === person,
        choose: setPerson,
      })),
    [candidates, t, directory, id, person],
  );
  return (
    <form
      className={CARD_FORM}
      aria-label={t('merge.grants.add')}
      data-testid="merge.grants.form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !busy) onGrant(person, repo, base, untilAt === null ? null : untilAt.toISOString());
      }}
    >
      {/* Enter in the picker's search field narrows the list, never submits the grant form (implicit submission) */}
      <fieldset
        className="flex min-w-0 max-w-[560px] flex-col gap-1"
        data-testid="merge.grants.person"
        onKeyDown={(event) => {
          if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.type === 'search') {
            event.preventDefault();
          }
        }}
      >
        <legend className="text-xs text-gray-600">{t('merge.grants.person')}</legend>
        <Picker
          items={choices}
          getKey={choiceKey}
          text={choiceText}
          Row={PersonRow}
          testId="merge.grants.person"
          label={t('merge.grants.person.search')}
        />
      </fieldset>
      <label className={FORM_LABEL}>
        {t('merge.grants.repo')}
        <input
          className={FORM_FIELD}
          value={repo}
          onChange={(event) => setRepo(event.target.value.trim())}
          autoComplete="off"
          spellCheck={false}
          data-testid="merge.grants.repo"
        />
      </label>
      <label className={FORM_LABEL}>
        {t('merge.grants.base')}
        <input
          className={FORM_FIELD}
          value={base}
          onChange={(event) => setBase(event.target.value.trim())}
          autoComplete="off"
          spellCheck={false}
          data-testid="merge.grants.base"
        />
      </label>
      <label className={FORM_LABEL}>
        {t('merge.grants.until.label')}
        <input
          type="datetime-local"
          className={FORM_FIELD}
          value={until}
          onChange={(event) => setUntil(event.target.value)}
          data-testid="merge.grants.until.input"
        />
      </label>
      {isReleaseBase(base) && (
        <StateLabel
          label={t('merge.grants.release')}
          ring="merge"
          wrap
          testId="merge.grants.release"
          data={{ 'data-release': base }}
        />
      )}
      <button
        type="submit"
        className={`${PRIMARY} self-start`}
        disabled={!valid || busy}
        data-testid="merge.grants.save"
      >
        {t('merge.grants.save')}
      </button>
    </form>
  );
}

/** The freeze of the organization: one row, its state as ring and word and the action that changes it. */
function Freeze({ org, manage }: { readonly org: string; readonly manage: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [freeze, setFreezeState] = useState<Load<MergeFreeze>>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    loadFreeze(app.tasks, org).then(
      (value) => live && setFreezeState({ kind: 'ready', value }),
      (caught: unknown) => live && setFreezeState({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, attempt]);
  const change = async (frozen: boolean) => {
    setBusy(true);
    setFailed(null);
    try {
      setFreezeState({ kind: 'ready', value: await setFreeze(app.tasks, org, frozen) });
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  const ROW = 'flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 border-t border-gray-200 pt-4';
  const NAME = 'text-sm font-semibold text-gray-900';
  if (freeze.kind === 'loading') return null;
  if (freeze.kind === 'failed')
    return (
      <div role="alert" className={ROW} data-testid="merge.freeze.read_failed" data-code={freeze.code}>
        <span className={NAME}>{t('merge.freeze.title')}</span>
        <span className="text-sm text-red-800">{t('merge.freeze.failed')}</span>
        <button
          type="button"
          className={`${BUTTON} ml-auto`}
          onClick={() => setAttempt((value) => value + 1)}
          data-testid="merge.freeze.retry"
        >
          {t('merge.freeze.retry')}
        </button>
      </div>
    );
  const { frozen } = freeze.value;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className={ROW} data-testid="merge.freeze" data-frozen={frozen}>
        <span className={NAME}>{t('merge.freeze.title')}</span>
        <StateLabel
          role="status"
          label={t(frozen ? 'merge.freeze.on' : 'merge.freeze.off')}
          tone={frozen ? 'bad' : 'good'}
          code={frozen ? 'frozen' : 'open'}
          wrap
          testId="merge.freeze.state"
        />
        {manage && (
          <button
            type="button"
            className={`${BUTTON} ml-auto`}
            disabled={busy}
            onClick={() => void change(!frozen)}
            data-testid="merge.freeze.toggle"
          >
            {t(frozen ? 'merge.freeze.unset' : 'merge.freeze.set')}
          </button>
        )}
      </div>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.freeze.failed" data-code={failed}>
          {t('merge.failed')}
        </p>
      )}
    </div>
  );
}

export function MergeGrantsSection({
  org,
  wg,
  manage,
  candidates,
}: {
  readonly org: string;
  readonly wg: string;
  /** Whether the person may set and revoke grants and freeze merges (module comment); the hub decides again. */
  readonly manage: boolean;
  /** The persons a grant may name: the members with write access to the workgroup (ADR-1660 section 2). */
  readonly candidates: readonly string[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const headingId = useId();
  const [grants, setGrants] = useState<Load<GrantList>>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const read = useCallback(() => {
    listGrants(app.tasks, wg).then(
      (value) => setGrants({ kind: 'ready', value }),
      (caught: unknown) => setGrants({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, wg]);
  useEffect(read, [read]);
  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setFailed(null);
    try {
      await work();
      read();
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  const count = grants.kind === 'ready' && grants.value.grants.length > 0 ? grants.value.grants.length : null;
  return (
    <section className={CARD_SECTION} aria-labelledby={headingId} data-testid="merge.grants">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <h2 id={headingId} className={CARD_TITLE}>
          {t('merge.grants.title')}
        </h2>
        {count !== null && (
          <span className="font-mono text-xs text-gray-500" data-testid="merge.grants.count">
            {count}
          </span>
        )}
      </div>
      {grants.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-600">
          {t('merge.grants.loading')}
        </p>
      )}
      {grants.kind === 'failed' && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.grants.failed" data-code={grants.code}>
          {t('merge.grants.failed')}
        </p>
      )}
      {grants.kind === 'ready' &&
        (grants.value.grants.length === 0 ? (
          <p className="text-sm text-gray-600" data-testid="merge.grants.none">
            {t('merge.grants.none')}
          </p>
        ) : (
          <GrantTable
            items={grants.value.grants.map((grant) => ({
              org,
              grant,
              manage,
              busy,
              onRevoke: (id: string) => void act(() => revokeGrant(app.tasks, wg, id)),
            }))}
          />
        ))}
      {grants.kind === 'ready' && grants.value.cut && <p className="text-xs text-gray-500">{t('merge.grants.cut')}</p>}
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.grants.action_failed" data-code={failed}>
          {t('merge.failed')}
        </p>
      )}
      {manage ? (
        <GrantForm
          candidates={candidates}
          org={org}
          busy={busy}
          onGrant={(personId, repo, base, until) =>
            void act(() => setGrant(app.tasks, wg, { personId, repo, base, until }))
          }
        />
      ) : (
        // the read-only note, one quiet line
        <p className="text-xs text-gray-500" data-testid="merge.grants.read_only">
          {t('merge.grants.read_only')}
        </p>
      )}
      <Freeze org={org} manage={manage} />
    </section>
  );
}
