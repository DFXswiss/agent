// "Views" of the task dashboard (ADR-455 section 6): the saved views the user sees – their own and the shared ones of
// the organization – to apply, and for the user's own view save (its current filters, mode, columns, order and widths),
// rename, share or keep private and delete; "Save as" saves the current dashboard as a new view (also a copy of a
// shared view of someone else). Views are sealed `view.profile` events on the hub (the same views in every browser).
import { useEffect, useId, useMemo, useState } from 'react';
import { sendErrorCode } from '../../../core/tasks/send';
import {
  changeView,
  deleteView,
  loadViews,
  patchView,
  saveView,
  type SavedView,
  selectViews,
  VIEW_KIND,
  VIEW_NAME_MAX,
  type ViewBody,
} from '../../../core/tasks/views';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { NO_REFS, readError, useNewest, valueError } from './fieldkit';
import '../../../core/i18n/lazy/ticketing';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm disabled:opacity-50';
const INPUT = 'min-h-11 min-w-0 rounded border border-gray-300 px-2';
const CHOICE =
  'min-h-11 rounded border border-gray-300 px-3 text-left text-sm aria-pressed:border-blue-700 aria-pressed:bg-blue-50 disabled:opacity-50';

/** One saved view to choose (a row of the `Picker`). */
interface Choice {
  readonly view: SavedView;
  readonly text: string;
  readonly disabled: boolean;
  readonly pick: () => void;
}

function ViewChoice({ item }: RowProps<Choice>) {
  return (
    <button
      type="button"
      className={CHOICE}
      disabled={item.disabled}
      onClick={item.pick}
      data-testid="views.option"
      data-view={item.view.id}
    >
      {item.text}
    </button>
  );
}

/** The views `user` sees in `org`; pulls them once. */
export function useViews(org: string, user: string | null): readonly SavedView[] {
  const { app } = useAppEnv();
  useEffect(() => {
    loadViews(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectViews(org, user), [org, user]);
  return useStore(select, app.store);
}

type Naming = { readonly kind: 'save-as' | 'rename'; readonly name: string; readonly shared: boolean };

export function ViewsBar({
  org,
  userId,
  current,
  active,
  onApply,
  onActive,
  orderKept,
}: {
  readonly org: string;
  readonly userId: string;
  /** The dashboard as a view body now (its name and sharing are taken from the active view or the form). */
  readonly current: Omit<ViewBody, 'name' | 'shared'>;
  /** The applied view's ID (null: none). */
  readonly active: string | null;
  readonly onApply: (view: SavedView) => void;
  readonly onActive: (id: string | null) => void;
  /** The dashboard's order is one a view keeps (false: a list order by consumption, saved as the default order). */
  readonly orderKept: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const views = useViews(org, userId);
  const chosen = views.find((view) => view.id === active) ?? null;
  const own = chosen !== null && chosen.author === userId;
  const [naming, setNaming] = useState<Naming | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  // the forms belong to the view they were opened on: another applied view (back, forward, a reload of the address)
  // closes them, so "Rename" or "Delete" never acts on a view it was not opened for (state derived during render)
  const [formOf, setFormOf] = useState<string | null>(chosen?.id ?? null);
  if (formOf !== (chosen?.id ?? null)) {
    setFormOf(chosen?.id ?? null);
    setNaming(null);
    setConfirm(false);
  }
  const pick = (view: SavedView | null) => {
    setNaming(null);
    setConfirm(false);
    if (view === null) onActive(null);
    else onApply(view);
  };
  const textOf = (view: SavedView): string =>
    view.author === userId
      ? view.shared
        ? t('ticketing.views.own-shared', { name: view.name })
        : view.name
      : t('ticketing.views.shared', { name: view.name });
  // the applied view is named once, by the line above the picker: the picker offers the others
  const choices = views
    .filter((view) => view !== chosen)
    .map((view): Choice => ({ view, text: textOf(view), disabled: busy, pick: () => pick(view) }));
  const [code, setCode] = useState<string | null>(null);
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setCode(null);
    try {
      await action();
      return true;
    } catch (failure) {
      setCode(sendErrorCode(failure));
      return false;
    } finally {
      setBusy(false);
    }
  };
  // the own view's newest version is read from the hub before it can be changed (every change reads it again and
  // builds on it, `changeView`)
  const newest = useNewest(org, VIEW_KIND, own ? [chosen.id] : NO_REFS);
  const blocked = busy || (own && newest.status !== 'ready');
  const submitName = async (form: Naming) => {
    const done = await run(async () => {
      if (form.kind === 'rename') {
        await patchView(app.tasks, org, chosen!.id, { name: form.name });
      } else {
        onActive(await saveView(app.tasks, org, { ...current, name: form.name, shared: form.shared }));
      }
    });
    if (done) setNaming(null);
  };
  return (
    <div className="flex flex-col gap-2" data-testid="views">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex w-full min-w-0 flex-col gap-1 sm:w-auto">
          <span id={`${id}-view`} className="text-sm">
            {t('ticketing.views.label')}
          </span>
          {/* the applied view, named once and outside the Picker (which offers the other views): Save, Rename, Share
              and Delete act on it */}
          {chosen !== null && (
            <p className="text-sm font-medium" aria-current="true" data-testid="views.applied" data-view={chosen.id}>
              {t('ticketing.views.applied', { name: textOf(chosen) })}
            </p>
          )}
          {/* a list order a view cannot keep (by consumption): saved with the default order, said once */}
          {!orderKept && (
            <p className="text-xs text-gray-700" data-testid="views.order-not-kept">
              {t('ticketing.views.order-not-kept')}
            </p>
          )}
          {/* the saved views as the shared searchable Picker (at most PICKER_LIMIT at a time, ADR-086 section 1) */}
          <div
            role="group"
            aria-labelledby={`${id}-view`}
            className="flex flex-col gap-1 sm:max-w-xs"
            data-testid="views.select"
            data-active={chosen?.id ?? ''}
          >
            {/* pressed while no view is applied: also while the address names a view that is not (or no longer) one
                of the views read */}
            <button
              type="button"
              className={CHOICE}
              aria-pressed={chosen === null}
              disabled={busy}
              onClick={() => pick(null)}
              data-testid="views.none"
            >
              {t('ticketing.views.none')}
            </button>
            {choices.length > 0 && (
              <Picker
                items={choices}
                getKey={(item) => item.view.id}
                text={(item) => item.view.name}
                Row={ViewChoice}
                testId="views.picker"
                label={t('ticketing.views.search')}
              />
            )}
          </div>
        </div>
        {own && (
          <button
            type="button"
            className={BUTTON}
            disabled={blocked}
            onClick={() =>
              void run(() =>
                changeView(app.tasks, org, chosen.id, (view) => ({ ...current, name: view.name, shared: view.shared })),
              )
            }
            data-testid="views.save"
          >
            {t('ticketing.views.save')}
          </button>
        )}
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => setNaming({ kind: 'save-as', name: '', shared: false })}
          data-testid="views.save-as"
        >
          {t('ticketing.views.save-as')}
        </button>
        {own && (
          <>
            <button
              type="button"
              className={BUTTON}
              disabled={blocked}
              onClick={() => setNaming({ kind: 'rename', name: chosen.name, shared: chosen.shared })}
              data-testid="views.rename"
            >
              {t('ticketing.views.rename')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={blocked}
              onClick={() => {
                const shared = !chosen.shared;
                void run(() => patchView(app.tasks, org, chosen.id, { shared }));
              }}
              data-testid="views.share"
              data-shared={chosen.shared}
            >
              {t(chosen.shared ? 'ticketing.views.unshare' : 'ticketing.views.share')}
            </button>
            {confirm ? (
              <span className="flex flex-wrap items-center gap-2" role="group">
                <span className="text-sm">{t('ticketing.views.delete.confirm', { name: chosen.name })}</span>
                <button
                  type="button"
                  className="min-h-11 rounded bg-red-700 px-3 text-sm text-white disabled:opacity-50"
                  disabled={blocked}
                  onClick={async () => {
                    if (await run(() => deleteView(app.tasks, org, chosen))) {
                      setConfirm(false);
                      onActive(null);
                    }
                  }}
                  data-testid="views.delete.yes"
                >
                  {t('ticketing.views.delete.yes')}
                </button>
                <button
                  type="button"
                  className={BUTTON}
                  disabled={busy}
                  onClick={() => setConfirm(false)}
                  data-testid="views.delete.no"
                >
                  {t('ticketing.views.delete.no')}
                </button>
              </span>
            ) : (
              <button
                type="button"
                className={BUTTON}
                disabled={blocked}
                onClick={() => setConfirm(true)}
                data-testid="views.delete"
              >
                {t('ticketing.views.delete')}
              </button>
            )}
          </>
        )}
      </div>
      {naming !== null && (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void submitName(naming);
          }}
          data-testid="views.form"
        >
          <div className="flex min-w-40 flex-1 flex-col gap-1">
            <label htmlFor={`${id}-name`} className="text-sm">
              {t('ticketing.views.name')}
            </label>
            <input
              id={`${id}-name`}
              className={INPUT}
              value={naming.name}
              maxLength={VIEW_NAME_MAX}
              disabled={busy}
              onChange={(event) => setNaming({ ...naming, name: event.target.value })}
              data-testid="views.name"
            />
          </div>
          {naming.kind === 'save-as' && (
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="h-5 w-5"
                checked={naming.shared}
                disabled={busy}
                onChange={(event) => setNaming({ ...naming, shared: event.target.checked })}
                data-testid="views.shared"
              />
              {t('ticketing.views.shared-label')}
            </label>
          )}
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={(naming.kind === 'rename' ? blocked : busy) || naming.name.trim() === ''}
            data-testid="views.submit"
          >
            {t(naming.kind === 'rename' ? 'ticketing.views.rename' : 'ticketing.views.save')}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            onClick={() => setNaming(null)}
            data-testid="views.cancel"
          >
            {t('ticketing.value.cancel')}
          </button>
        </form>
      )}
      {own && newest.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="views.loading">
          {t('ticketing.newest.loading')}
        </p>
      )}
      {/* the newest version could not be read: a failed read, never a failed save */}
      {own && newest.status === 'error' && (
        <p className="text-sm text-red-800" role="alert" data-testid="views.load-error" data-code={newest.code}>
          {readError(t, (failed) => error(failed).title, newest.code)}
        </p>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="views.error" data-code={code}>
          {valueError(t, (failed) => error(failed).title, code, {
            invalid: 'ticketing.views.invalid',
            failed: 'ticketing.views.failed',
          })}
        </p>
      )}
    </div>
  );
}
