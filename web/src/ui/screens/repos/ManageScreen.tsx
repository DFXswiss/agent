// The watched list of an organization (ADR-1035 section 1): `/o/:org/repos/manage` - every watched repository the user
// reads, with its workgroup and the time or error of its newest read, searchable in the shared full-list shell. An org
// admin adds a repository (sealed here under the key of the chosen workgroup, by default the default workgroup, whose
// readers are every member) and removes one after a confirmation. Others only read the list.
import '../../../core/i18n/lazy/repos';
import { type FormEvent, useCallback, useEffect, useId, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { addWatch, loadWatches, removeWatch, type WatchRow } from '../../../core/repos/overview';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ReadState, repoPath } from './parts';

type Item = WatchRow & {
  readonly wgName: string;
  readonly admin: boolean;
  readonly onRemove: (watch: string) => Promise<void>;
};

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm';

function WatchLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const [asking, setAsking] = useState(false);
  const questionId = useId();
  return (
    <div className="flex flex-col gap-2 py-2" data-testid="repos.manage.item" data-watch={item.id}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium">{item.repo ?? t('repos.locked')}</span>
        <span className="text-sm text-gray-700" data-testid="repos.manage.wg">
          {item.wgName}
        </span>
        <span className="text-sm">
          <ReadState row={item} />
        </span>
        {item.admin && !asking && (
          <button
            type="button"
            className="min-h-11 text-sm text-red-800 underline"
            onClick={() => setAsking(true)}
            data-testid="repos.manage.remove"
          >
            {t('repos.manage.remove')}
          </button>
        )}
      </div>
      {asking && (
        <div
          className="flex flex-col gap-2"
          role="alertdialog"
          aria-labelledby={questionId}
          data-testid="repos.manage.confirm"
        >
          <p id={questionId}>{t('repos.manage.remove.confirm', { repo: item.repo ?? t('repos.locked') })}</p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-3 text-sm text-white"
              onClick={() => void item.onRemove(item.id).finally(() => setAsking(false))}
              data-testid="repos.manage.remove.yes"
            >
              {t('repos.manage.remove')}
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setAsking(false)}
              data-testid="repos.manage.remove.no"
            >
              {t('repos.manage.cancel')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function AddForm(props: {
  readonly org: string;
  readonly wgs: readonly string[];
  readonly wgName: (wg: string) => string;
  readonly watches: readonly WatchRow[];
  readonly onDone: (note: string | null) => void;
}) {
  const { org, wgs, wgName, watches, onDone } = props;
  const { t, error } = useI18n();
  const { app } = useAppEnv();
  const [name, setName] = useState('');
  // the select offers only `wgs`, the first preselected (a list changed meanwhile mounts a new form: `key` below)
  const [wg, setChosen] = useState(wgs[0]!);
  const wgId = useId();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    addWatch(app.tasks, org, wg, name, watches).then(
      (outcome) => {
        onDone(outcome === 'listed' ? t('repos.manage.listed', { repo: name }) : null);
        setName('');
      },
      (failure: unknown) =>
        onDone(
          failure instanceof Error && failure.message === 'header_invalid'
            ? t('repos.manage.invalid')
            : t('repos.manage.failed', { error: error(sendErrorCode(failure)).title }),
        ),
    );
  };
  return (
    <form className="flex flex-wrap items-end gap-2" onSubmit={submit} data-testid="repos.manage.form">
      <label className="flex flex-col gap-1 text-sm">
        {t('repos.manage.name')}
        <input
          className="min-h-11 rounded border border-gray-300 px-2"
          value={name}
          onChange={(event) => setName(event.target.value)}
          data-testid="repos.manage.name"
        />
      </label>
      {wgs.length > 1 && (
        <div className="flex flex-col gap-1 text-sm">
          <label htmlFor={wgId}>{t('repos.manage.workgroup')}</label>
          <select
            id={wgId}
            className="min-h-11 rounded border border-gray-300 px-2"
            value={wg}
            onChange={(event) => setChosen(event.target.value)}
            data-testid="repos.manage.workgroup"
          >
            {wgs.map((id) => (
              <option key={id} value={id}>
                {wgName(id)}
              </option>
            ))}
          </select>
        </div>
      )}
      <button type="submit" className="min-h-11 rounded bg-blue-700 px-4 text-white" data-testid="repos.manage.add">
        {t('repos.manage.add')}
      </button>
    </form>
  );
}

function Manage({
  org,
  wgs,
  admin,
}: {
  readonly org: string;
  readonly wgs: readonly string[];
  readonly admin: boolean;
}) {
  const { t, error } = useI18n();
  const { app } = useAppEnv();
  const changes = useStore((state) => state.repos.changes[org] ?? 0, app.store);
  const directory = useDirectory(org, true);
  const [watches, setWatches] = useState<WatchRow[] | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const read = useCallback(() => {
    loadWatches(app.tasks, org).then(setWatches, (failure: unknown) =>
      setNote(t('repos.failed', { error: error(sendErrorCode(failure)).title })),
    );
  }, [app, org, t, error]);
  useEffect(() => read(), [read, changes]);
  const wgName = useCallback(
    (wg: string) => directory.workgroups.get(wg) ?? t('repos.manage.workgroup.unnamed'),
    [directory, t],
  );
  const remove = useCallback(
    (watch: string) =>
      removeWatch(app.tasks, org, watch).then(read, (failure: unknown) =>
        setNote(t('repos.manage.failed', { error: error(sendErrorCode(failure)).title })),
      ),
    [app, org, read, t, error],
  );
  const items: Item[] = useMemo(
    () => (watches ?? []).map((item) => ({ ...item, wgName: wgName(item.wgId), admin, onRemove: remove })),
    [watches, wgName, admin, remove],
  );
  return (
    <FullListPage<Item>
      title={t('repos.manage.title')}
      back={{ to: repoPath(org), label: t('repos.title') }}
      listId="repos.watches"
      items={items}
      getKey={(item) => item.id}
      Row={WatchLine}
      text={(item) => `${item.repo ?? ''} ${item.wgName}`}
      searchLabel={t('repos.all.search')}
      ready={watches !== null}
      intro={
        <div className="flex flex-col gap-2">
          {admin ? (
            <AddForm
              key={wgs.join(' ')}
              org={org}
              wgs={wgs}
              wgName={wgName}
              watches={watches ?? []}
              onDone={(text) => {
                setNote(text);
                read();
              }}
            />
          ) : (
            <p className="text-sm text-gray-700">{t('repos.manage.admins')}</p>
          )}
          {note !== null && (
            <p role="status" className="text-sm text-gray-800" data-testid="repos.manage.note">
              {note}
            </p>
          )}
        </div>
      }
      empty={
        <p className="text-sm text-gray-600" data-testid="repos.empty">
          {watches === null ? t('repos.loading') : t('repos.empty')}
        </p>
      }
      testId="repos.manage.screen"
    />
  );
}

export function ManageScreen() {
  const { org } = useParams() as { readonly org: string };
  const { state, userId } = useOrgView(org);
  if (state === null || userId === null) return null;
  // the workgroups not archived that the user reads, the default workgroup first (`readableWorkgroups` orders it so;
  // every member reads it and it is never archived, so the list is never empty); an org admin reads every workgroup
  const wgs = readableWorkgroups(state, userId).filter((wg) => state.writable(wg));
  return (
    <Unlocking org={org} wg={state.defaultWg}>
      <Manage org={org} wgs={wgs} admin={state.isAdmin(userId)} />
    </Unlocking>
  );
}
