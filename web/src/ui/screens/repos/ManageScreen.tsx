// The watched list of an organization (ADR-1035 section 1): `/o/:org/repos/manage` - every watched repository with the
// time or error of its newest read; an org admin adds a repository (sealed here under the key of the chosen workgroup,
// by default the default workgroup, whose readers are every member) and removes one. Others only read the list.
import '../../../core/i18n/lazy/repos';
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { addWatch, loadWatches, removeWatch, type WatchRow } from '../../../core/repos/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { useOrgView } from '../tasks/hooks';
import { repoPath } from './parts';

function Manage({ org, wg, admin }: { readonly org: string; readonly wg: string; readonly admin: boolean }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const changes = useStore((state) => state.repos.changes[org] ?? 0, app.store);
  const [watches, setWatches] = useState<WatchRow[] | null>(null);
  const [name, setName] = useState('');
  const [note, setNote] = useState<string | null>(null);
  const read = useCallback(() => {
    loadWatches(app.tasks, org).then(setWatches, (failure: unknown) =>
      setNote(t('repos.failed', { error: sendErrorCode(failure) })),
    );
  }, [app, org, t]);
  useEffect(() => read(), [read, changes]);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setNote(null);
    addWatch(app.tasks, org, wg, name, watches ?? []).then(
      (outcome) => {
        if (outcome === 'listed') setNote(t('repos.manage.listed', { repo: name }));
        setName('');
        read();
      },
      (failure: unknown) =>
        setNote(
          failure instanceof Error && failure.message === 'header_invalid'
            ? t('repos.manage.invalid')
            : t('repos.manage.failed', { error: sendErrorCode(failure) }),
        ),
    );
  };
  const remove = (watch: string) => {
    removeWatch(app.tasks, org, watch).then(read, (failure: unknown) =>
      setNote(t('repos.manage.failed', { error: sendErrorCode(failure) })),
    );
  };
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 p-4" data-testid="repos.manage.screen">
      <Link className="inline-flex min-h-11 items-center text-sm text-blue-800 underline" to={repoPath(org)}>
        ← {t('repos.title')}
      </Link>
      <h1 className="text-2xl font-semibold">{t('repos.manage.title')}</h1>
      {admin ? (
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
          <button type="submit" className="min-h-11 rounded bg-blue-700 px-4 text-white" data-testid="repos.manage.add">
            {t('repos.manage.add')}
          </button>
        </form>
      ) : (
        <p className="text-sm text-gray-700">{t('repos.manage.admins')}</p>
      )}
      {note !== null && (
        <p role="status" className="text-sm text-gray-800" data-testid="repos.manage.note">
          {note}
        </p>
      )}
      <ul
        className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200"
        data-testid="repos.manage.list"
      >
        {(watches ?? []).map((item) => (
          <li key={item.id} className="flex items-center justify-between gap-2 p-2" data-testid="repos.manage.item">
            <span>{item.repo ?? t('repos.locked')}</span>
            {admin && (
              <button
                type="button"
                className="min-h-11 text-sm text-red-800 underline"
                onClick={() => remove(item.id)}
                data-testid="repos.manage.remove"
              >
                {t('repos.manage.remove')}
              </button>
            )}
          </li>
        ))}
      </ul>
    </main>
  );
}

export function ManageScreen() {
  const { org } = useParams() as { readonly org: string };
  const { state, userId } = useOrgView(org);
  if (state === null || userId === null) return null;
  return (
    <Unlocking org={org} wg={state.defaultWg}>
      <Manage org={org} wg={state.defaultWg} admin={state.isAdmin(userId)} />
    </Unlocking>
  );
}
