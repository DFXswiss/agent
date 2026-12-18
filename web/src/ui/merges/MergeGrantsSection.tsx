// The merge grants of a workgroup and the merge freeze of its organization (ADR-1660 sections 1 and 6;
// contracts/changes/HUB-MERGE-REQUESTS.md): a section of the workgroup's settings, shown only while the hub has the
// switch `merge_requests` on. Every reader sees who may ask the hub to merge which repository into which base, and
// whether merges are frozen; nothing is granted by a role or by GitHub.
//
// Setting and revoking a grant and freezing merges is a separate right the hub decides (ADR-1660 names `org:admin`;
// the owner may give it a right of its own): the controls are shown to `manage`, which the settings page passes as
// the hub's answer of who may manage merges (today the admins of the organization), and the hub refuses everyone else.
// A grant for a release base (`staging`, `main`) is a release grant, said so beside the form.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { type GrantList, listGrants, loadFreeze, revokeGrant, setFreeze, setGrant } from '../../core/merges/api';
import { isBranch, isReleaseBase, type MergeFreeze, type MergeGrant } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { NameWithId } from '../calm/NameWithId';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { Disclosure } from '../calm/Disclosure';
import { TimeLabel } from '../calm/TimeLabel';
import { ConfirmDanger } from './ConfirmDanger';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { useI18n } from '../i18n';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/merge';

const BUTTON =
  'min-h-11 self-start rounded border border-gray-400 px-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 disabled:opacity-60';
const FIELD = 'min-h-11 rounded border border-gray-400 px-2';
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;

type Load<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly value: T }
  | { readonly kind: 'failed'; readonly code: string };

/** A grant of the list with what its row needs from the section. */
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
  return <NameWithId name={t('names.person.unknown')} id={id} testId={testId} />;
}

function GrantRow({ item }: RowProps<GrantItem>) {
  const { org, grant, manage, busy, onRevoke } = item;
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  // the menu and the question name the person; one without a known name by the words and the ID, so the grants of
  // two such persons for one repository and base are never mistaken for each other
  const person =
    knownPersonName(t, directory, grant.person_id) ??
    `${t('names.person.unknown')} · ${t('names.id.value', { id: grant.person_id })}`;
  const revoked = grant.revoked_at !== null;
  return (
    <div
      className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm"
      data-testid="merge.grants.row"
      data-grant={grant.id}
      data-revoked={revoked}
    >
      <PersonName org={org} id={grant.person_id} testId="merge.grants.person.name" />
      <span className={revoked ? 'text-gray-600 line-through' : ''}>
        {t(grant.release ? 'merge.grants.row.release' : 'merge.grants.row', {
          repo: grant.repo,
          base: grant.base,
        })}
      </span>
      {grant.until !== null && !revoked && (
        <span className="text-gray-700" data-testid="merge.grants.until.line">
          {t('merge.grants.until')} <TimeLabel at={Date.parse(grant.until)} testId="merge.grants.until" />
        </span>
      )}
      {revoked && (
        <span className="font-medium text-gray-800" data-testid="merge.grants.revoked.line">
          {t('merge.grants.revoked')} <TimeLabel at={Date.parse(grant.revoked_at!)} testId="merge.grants.revoked" />
        </span>
      )}
      {manage && !revoked && (
        <ConfirmDanger
          label={t('merge.grants.revoke')}
          menuLabel={`${t('merge.grants.revoke')}: ${person}, ${grant.repo}, ${grant.base}`}
          question={t('merge.grants.revoke.question', { person, repo: grant.repo, base: grant.base })}
          busy={busy}
          onConfirm={() => onRevoke(grant.id)}
          testId="merge.grants.revoke"
        />
      )}
    </div>
  );
}

/** The first ten grants, the rest in place on request (calm pages C3). */
function GrantList({ items }: { readonly items: readonly GrantItem[] }) {
  const { t } = useI18n();
  const rest = items.slice(OVERVIEW_LIMIT);
  return (
    <div className="flex flex-col gap-2">
      <OverviewList
        items={items}
        getKey={grantKey}
        Row={GrantRow}
        label={t('merge.grants.title')}
        testId="merge.grants.list"
      />
      {rest.length > 0 && (
        <Disclosure summary={t('merge.grants.all', { count: String(items.length) })} testId="merge.grants.all">
          <OverviewList
            items={rest}
            getKey={grantKey}
            Row={GrantRow}
            label={t('merge.grants.title')}
            limit={rest.length}
            testId="merge.grants.rest"
          />
        </Disclosure>
      )}
    </div>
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
        // a person without a known name is told apart by the ID beside the words (as `NoName` with `showId` does in a
        // list), so a grant never goes to the wrong one of two; the search finds the ID as well
        name:
          knownPersonName(t, directory, candidate) ??
          `${t('names.person.unknown')} · ${t('names.id.value', { id: candidate })}`,
        group: `${id}-person`,
        chosen: candidate === person,
        choose: setPerson,
      })),
    [candidates, t, directory, id, person],
  );
  return (
    <form
      className="flex flex-col gap-2"
      data-testid="merge.grants.form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid && !busy) onGrant(person, repo, base, untilAt === null ? null : untilAt.toISOString());
      }}
    >
      <h4 className="text-sm font-semibold">{t('merge.grants.add')}</h4>
      {/* Enter in the picker's search field narrows the list, never submits the grant form (implicit submission) */}
      <fieldset
        className="flex flex-col gap-1 text-sm"
        data-testid="merge.grants.person"
        onKeyDown={(event) => {
          if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.type === 'search') {
            event.preventDefault();
          }
        }}
      >
        <legend>{t('merge.grants.person')}</legend>
        <Picker
          items={choices}
          getKey={choiceKey}
          text={choiceText}
          Row={PersonRow}
          testId="merge.grants.person"
          label={t('merge.grants.person.search')}
        />
      </fieldset>
      <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-repo`}>
        {t('merge.grants.repo')}
        <input
          id={`${id}-repo`}
          className={FIELD}
          value={repo}
          onChange={(event) => setRepo(event.target.value.trim())}
          autoComplete="off"
          data-testid="merge.grants.repo"
        />
      </label>
      <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-base`}>
        {t('merge.grants.base')}
        <input
          id={`${id}-base`}
          className={FIELD}
          value={base}
          onChange={(event) => setBase(event.target.value.trim())}
          autoComplete="off"
          data-testid="merge.grants.base"
        />
      </label>
      <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-until`}>
        {t('merge.grants.until.label')}
        <input
          id={`${id}-until`}
          type="datetime-local"
          className={FIELD}
          value={until}
          onChange={(event) => setUntil(event.target.value)}
          data-testid="merge.grants.until.input"
        />
      </label>
      {isReleaseBase(base) && (
        <p className="text-sm text-amber-900" data-testid="merge.grants.release">
          {t('merge.grants.release')}
        </p>
      )}
      <button type="submit" className={BUTTON} disabled={!valid || busy} data-testid="merge.grants.save">
        {t('merge.grants.save')}
      </button>
    </form>
  );
}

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
  if (freeze.kind === 'loading') return null;
  if (freeze.kind === 'failed')
    return (
      <div role="alert" className="flex flex-col gap-2" data-testid="merge.freeze.read_failed" data-code={freeze.code}>
        <h4 className="text-sm font-semibold">{t('merge.freeze.title')}</h4>
        <p className="text-sm text-red-800">{t('merge.freeze.failed')}</p>
        <button
          type="button"
          className={BUTTON}
          onClick={() => setAttempt((value) => value + 1)}
          data-testid="merge.freeze.retry"
        >
          {t('merge.freeze.retry')}
        </button>
      </div>
    );
  const { frozen } = freeze.value;
  return (
    <div className="flex flex-col gap-2" data-testid="merge.freeze" data-frozen={frozen}>
      <h4 className="text-sm font-semibold">{t('merge.freeze.title')}</h4>
      <p role="status" className={`text-sm ${frozen ? 'text-red-800' : 'text-gray-800'}`}>
        {t(frozen ? 'merge.freeze.on' : 'merge.freeze.off')}
      </p>
      {manage && (
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => void change(!frozen)}
          data-testid="merge.freeze.toggle"
        >
          {t(frozen ? 'merge.freeze.unset' : 'merge.freeze.set')}
        </button>
      )}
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
  return (
    <section className="flex flex-col gap-3" aria-labelledby={headingId} data-testid="merge.grants">
      <h2 id={headingId} className="text-lg font-semibold">
        {t('merge.grants.title')}
      </h2>
      <p className="text-sm text-gray-800">{t('merge.grants.intro')}</p>
      {grants.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700">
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
          <p className="text-sm text-gray-800" data-testid="merge.grants.none">
            {t('merge.grants.none')}
          </p>
        ) : (
          <GrantList
            items={grants.value.grants.map((grant) => ({
              org,
              grant,
              manage,
              busy,
              onRevoke: (id: string) => void act(() => revokeGrant(app.tasks, wg, id)),
            }))}
          />
        ))}
      {grants.kind === 'ready' && grants.value.cut && <p className="text-xs text-gray-700">{t('merge.grants.cut')}</p>}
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
        <p className="text-sm text-gray-700" data-testid="merge.grants.read_only">
          {t('merge.grants.read_only')}
        </p>
      )}
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="merge.grants.action_failed" data-code={failed}>
          {t('merge.failed')}
        </p>
      )}
      <Freeze org={org} manage={manage} />
    </section>
  );
}
