// The merge grants of a workgroup and the merge freeze of its organization (ADR-1660 sections 1 and 6;
// contracts/changes/HUB-MERGE-REQUESTS.md): a section of the workgroup's settings, shown only while the hub has the
// switch `merge_requests` on. Every reader sees whose word lets the hub merge which repository into which base, and
// whether merges are frozen; an admin of the organization needs no grant for a base that is no release branch.
//
// Setting and revoking a grant and freezing merges is the right of every admin and of a merge manager of the
// organization (the owner's decisions of 2026-12-18 and 2026-12-29, amending ADR-1660; `MergeManagersSection`): the
// controls are shown when the hub says so (`can_manage` of the grants and of the freeze), never by a role the browser
// reads itself, and the hub refuses everyone else with the reason `not_merge_manager`, shown in words.
// A grant for a release base (`staging`, `main`) is a release grant, said so beside the form.
//
// The look is the DFX Work design's, as the other cards of the settings page: one card (`CARD_SECTION`), the grants as
// the kit's card table (person, repository and base, until, the state as ring and word, Revoke in the row's menu behind
// its confirmation) - the newest ten open ones with the links to every open and to the revoked ones on their list page
// (`MergeGrantsAll.tsx`) -, the design's form below it (fields one under the other, at most 560 px, the primary button
// left below them), the freeze as one row with its state as ring and word and its action, and the merge managers last.
import { useCallback, useEffect, useId, useState } from 'react';
import { formatNumber } from '../../core/i18n';
import {
  type GrantList,
  listGrants,
  loadFreeze,
  revokeGrant,
  ROWS_COUNTED,
  setFreeze,
  setGrant,
} from '../../core/merges/api';
import { isBranch, isReleaseBase, type MergeFreeze, type MergeGrant } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Info } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { ConfirmDanger } from './ConfirmDanger';
import { MergeManagersSection } from './MergeManagersSection';
import { useNewestRead } from './pages';
import { Again, type ChangeFailure, ChangeFailed, changeFailure, PersonName, PersonPicker, useChange } from './parts';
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

/** A grant with what its row needs from the section or the list page. */
export interface GrantItem {
  readonly org: string;
  readonly grant: MergeGrant;
  readonly manage: boolean;
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
}

export const grantKey = (item: GrantItem): string => item.grant.id;

/** Revoke in the row's menu, named with the person, the repository and the base, behind the confirmation that says
 *  exactly what is revoked. */
function GrantMenu({ item }: { readonly item: GrantItem }) {
  const { org, grant, busy, onRevoke } = item;
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  // the menu and the question name the person; one without a known name by the words and the ID, so the grants of
  // two such persons for one repository and base are never mistaken for each other
  const person =
    knownPersonName(t, directory, grant.person_id) ??
    `${t('names.person.unknown')} · ${t('names.id.value', { id: grant.person_id })}`;
  return (
    <ConfirmDanger
      label={t('merge.grants.revoke')}
      name={`${person}, ${grant.repo}, ${grant.base}`}
      row
      question={t('merge.grants.revoke.question', { person, repo: grant.repo, base: grant.base })}
      busy={busy}
      onConfirm={() => onRevoke(grant.id)}
      testId="merge.grants.revoke"
    />
  );
}

/** The columns of the grants table (the kit's card table); `headless`: no header names them (a row of the list
 *  page). */
export function useGrantColumns(headless = false): readonly Column<GrantItem>[] {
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
            <span className={headless ? '' : 'md:sr-only'}>{t('merge.grants.until')}</span>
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

export const grantRow = (item: GrantItem) => ({
  'data-testid': 'merge.grants.row',
  'data-grant': item.grant.id,
  'data-revoked': String(item.grant.revoked_at !== null),
});

/** The newest open grants in the card table. */
function GrantTable({ items }: { readonly items: readonly GrantItem[] }) {
  const { t } = useI18n();
  const columns = useGrantColumns();
  return (
    // the table reaches the card's edges, as the profiles table of the same page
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
  const [person, setPerson] = useState(candidates[0] ?? '');
  const [repo, setRepo] = useState('');
  const [base, setBase] = useState('develop');
  // the end as the browser's local date and time (`datetime-local`), sent as UTC; empty: no end
  const [until, setUntil] = useState('');
  const untilAt = until === '' ? null : new Date(until);
  const untilValid = untilAt === null || !Number.isNaN(untilAt.getTime());
  const valid = candidates.includes(person) && REPO.test(repo) && isBranch(base) && untilValid;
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
      <PersonPicker
        org={org}
        candidates={candidates}
        value={person}
        onChange={setPerson}
        legend={t('merge.grants.person')}
        search={t('merge.grants.person.search')}
        testId="merge.grants.person"
      />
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

/** A row of the card under a line (the freeze, the merge managers): its name and what follows it. */
const ROW = 'flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 border-t border-gray-200 pt-4';
const NAME = 'text-sm font-semibold text-gray-900';

/** The freeze of the organization: one row, its state as ring and word and the action that changes it, shown to a
 *  merge manager (the hub's `can_manage` of the freeze). */
function Freeze({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [freeze, setFreezeState] = useState<Load<MergeFreeze>>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<ChangeFailure | null>(null);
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
      const value = await setFreeze(app.tasks, org, frozen);
      // the switch is shown only to a merge manager: an answer without `can_manage` keeps that right
      setFreezeState({ kind: 'ready', value: { ...value, can_manage: value.can_manage ?? true } });
    } catch (caught) {
      setFailed(changeFailure(caught));
    } finally {
      setBusy(false);
    }
  };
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
  const manage = freeze.value.can_manage === true;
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
        {manage ? (
          <button
            type="button"
            className={`${BUTTON} ml-auto`}
            disabled={busy}
            onClick={() => void change(!frozen)}
            data-testid="merge.freeze.toggle"
          >
            {t(frozen ? 'merge.freeze.unset' : 'merge.freeze.set')}
          </button>
        ) : (
          // the read-only note, one quiet line
          <span className="basis-full text-xs text-gray-500" data-testid="merge.freeze.read_only">
            {t('merge.freeze.read_only')}
          </span>
        )}
      </div>
      {failed !== null && <ChangeFailed failure={failed} testId="merge.freeze.failed" />}
    </div>
  );
}

export function MergeGrantsSection({
  org,
  wg,
  admin,
  candidates,
  members,
}: {
  readonly org: string;
  readonly wg: string;
  /** Whether the reader is an admin of the organization, who gives and ends the right of a merge manager. */
  readonly admin: boolean;
  /** The persons a grant may name: the members with write access to the workgroup (ADR-1660 section 2). */
  readonly candidates: readonly string[];
  /** The persons who may become merge managers: the members of the organization. */
  readonly members: readonly string[];
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const headingId = useId();
  const [grants, setGrants] = useState<Load<GrantList>>({ kind: 'loading' });
  const { busy, failed, act } = useChange();
  // the hub's answer whether the reader is a merge manager; never a role of the browser's own
  const manage = grants.kind === 'ready' && grants.value.canManage;
  const begin = useNewestRead();
  const read = useCallback(() => {
    const isNewest = begin();
    listGrants(app.tasks, wg, { state: 'open', limit: OVERVIEW_LIMIT }).then(
      (value) => isNewest() && setGrants({ kind: 'ready', value }),
      (caught: unknown) => isNewest() && setGrants({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, wg, begin]);
  useEffect(read, [read]);
  const total = grants.kind === 'ready' ? grants.value.total : null;
  const all = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings/merge-grants`;
  return (
    <section className={CARD_SECTION} aria-labelledby={headingId} data-testid="merge.grants">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <h2 id={headingId} className={CARD_TITLE}>
          {t('merge.grants.title')}
        </h2>
        <Info topic={t('merge.grants.title')} testId="merge.grants.info">
          {t('merge.grants.intro')}
        </Info>
        {total !== null && total > 0 && (
          <span className="font-mono text-xs text-gray-500" data-testid="merge.grants.count">
            {total > ROWS_COUNTED
              ? t('calm.list.over', { count: formatNumber(ROWS_COUNTED, locale) })
              : formatNumber(total, locale)}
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
          {t('merge.grants.failed')} <Again onClick={read} testId="merge.grants.retry" />
        </p>
      )}
      {grants.kind === 'ready' && (
        <Overview
          total={grants.value.total}
          bound={ROWS_COUNTED}
          more={grants.value.next !== null}
          allTo={`${all}?state=open`}
          remainder={{ label: t('merge.grants.ended'), to: `${all}?state=revoked` }}
          testId="merge.grants.overview"
        >
          {grants.value.grants.length === 0 ? (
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
                onRevoke: (id: string) => void act(() => revokeGrant(app.tasks, wg, id), read),
              }))}
            />
          )}
        </Overview>
      )}
      {failed !== null && <ChangeFailed failure={failed} testId="merge.grants.action_failed" />}
      {manage ? (
        <GrantForm
          candidates={candidates}
          org={org}
          busy={busy}
          onGrant={(personId, repo, base, until) =>
            void act(() => setGrant(app.tasks, wg, { personId, repo, base, until }), read)
          }
        />
      ) : (
        grants.kind === 'ready' && (
          // the read-only note, one quiet line
          <p className="text-xs text-gray-500" data-testid="merge.grants.read_only">
            {t('merge.grants.read_only')}
          </p>
        )
      )}
      <Freeze org={org} />
      <MergeManagersSection org={org} wg={wg} admin={admin} candidates={members} />
    </section>
  );
}
