// The organization's setting of the open pull request overview (ADR-1516 section 1), route
// `/o/:org/settings/pull-overview`: the ordered list of repositories of the page "Open pull requests"
// (`/o/:org/open-pulls`), one `owner/name` per line, as the hub answers it (`GET /v1/orgs/{org}/pull-overview`, read with
// every visit and after every save, never kept). An admin of the organization edits the list and saves it whole (`PUT`);
// a member reads it. There is no default: an organization without a setting shows an empty list. A refused save names
// the lines the hub points at. A calm page (06-web.md section 12.3c): one field, no list.
import { useCallback, useEffect, useId, useState, type ReactNode } from 'react';
import { Link, useParams } from 'react-router-dom';
import '../../../core/i18n/lazy/repos';
import { requestErrorCode } from '../../../core/requests/client';
import {
  loadOverviewSetting,
  type OverviewSetting,
  parseLines,
  refusedLines,
  saveOverviewSetting,
} from '../../../core/repos/openCounts';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly value: OverviewSetting }
  | { readonly status: 'error'; readonly code: string };

/** The organization's setting (read when the page opens, again with `reload`). */
function useSetting(
  org: string,
): Read & { readonly reload: () => void; readonly put: (value: OverviewSetting) => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: Read } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadOverviewSetting(app.tasks, org).then(
      (value) => live && setRead({ org, value: { status: 'ready', value } }),
      (error: unknown) => live && setRead({ org, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  const reload = useCallback(() => {
    setRead(null);
    setRound((n) => n + 1);
  }, []);
  // the answer of a save is the setting as the hub stored it
  const put = useCallback((value: OverviewSetting) => setRead({ org, value: { status: 'ready', value } }), [org]);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload, put };
}

export function PullOverviewScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const read = useSetting(org);
  // the text the admin edits; null: the setting as read
  const [text, setText] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<{ readonly code: string; readonly lines: readonly number[] } | null>(null);
  const page = (children: ReactNode) => (
    <main
      className="mx-auto flex w-full max-w-2xl min-w-0 flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="pull-overview"
    >
      <div className="flex flex-col gap-1">
        <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="pull-overview.title">
          {t('repos.setting.title')}
        </h1>
        <p className="text-sm text-gray-700">{t('repos.setting.intro')}</p>
        <Link
          className="text-sm text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/open-pulls`}
          data-testid="pull-overview.page"
        >
          {t('repos.setting.page')}
        </Link>
      </div>
      {children}
    </main>
  );
  if (read.status === 'loading')
    return page(
      <p className="text-sm text-gray-600" data-testid="pull-overview.loading">
        {t('repos.setting.loading')}
      </p>,
    );
  if (read.status === 'error')
    return page(
      <div className="flex flex-col items-start gap-2">
        <p className="text-sm text-red-800" role="alert" data-testid="pull-overview.load-failed" data-code={read.code}>
          {t('repos.setting.load-failed', { error: reason(read.code) })}
        </p>
        <button type="button" className={BUTTON} onClick={read.reload} data-testid="pull-overview.reload">
          {t('repos.setting.reload')}
        </button>
      </div>,
    );
  const { repos, setAt } = read.value;
  const value = text ?? repos.join('\n');
  const save = async () => {
    setBusy(true);
    setFailed(null);
    setSaved(false);
    // the lines of the field, so a refusal names the line the person sees, also below blank lines
    const { repos: entries, lines } = parseLines(value);
    try {
      read.put(await saveOverviewSetting(app.tasks, org, entries));
      setText(null);
      setSaved(true);
    } catch (error) {
      setFailed({ code: requestErrorCode(error), lines: refusedLines(error, lines) });
    } finally {
      setBusy(false);
    }
  };
  return page(
    <form
      className="flex min-w-0 flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="pull-overview.form"
      data-admin={admin}
    >
      <p className="text-sm text-gray-700" data-testid="pull-overview.stored">
        {setAt === null ? (
          t('repos.setting.not-stored')
        ) : (
          <>
            {t('repos.setting.stored')} <TimeLabel at={Date.parse(setAt)} testId="pull-overview.set-at" />
          </>
        )}
      </p>
      <div className="flex min-w-0 flex-col gap-1">
        <label htmlFor={`${id}-repos`} className="text-sm font-medium">
          {t('repos.setting.field')}
        </label>
        <textarea
          id={`${id}-repos`}
          className="min-h-48 w-full min-w-0 rounded border border-gray-400 p-2 font-mono text-sm"
          value={value}
          disabled={!admin || busy}
          aria-invalid={failed !== null && failed.lines.length > 0 ? true : undefined}
          onChange={(event) => {
            setText(event.target.value);
            setSaved(false);
          }}
          data-testid="pull-overview.repos"
        />
        {failed !== null && failed.lines.length > 0 && (
          <p className="text-xs text-red-800" role="alert" data-testid="pull-overview.invalid">
            {t('repos.setting.invalid', { lines: failed.lines.join(', ') })}
          </p>
        )}
      </div>
      {admin ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={busy}
            data-testid="pull-overview.save"
          >
            {t('repos.setting.save')}
          </button>
        </div>
      ) : (
        <p className="text-sm text-gray-700" data-testid="pull-overview.readonly">
          {t('repos.setting.readonly')}
        </p>
      )}
      {saved && (
        <p className="text-sm text-gray-700" role="status" data-testid="pull-overview.saved">
          {t('repos.setting.saved')}
        </p>
      )}
      {failed !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="pull-overview.failed" data-code={failed.code}>
          {t('repos.setting.failed', { error: reason(failed.code) })}
        </p>
      )}
    </form>,
  );
}
