// The organization's setting of the open pull request overview (ADR-1516 section 1), route
// `/o/:org/settings/pull-overview`: the ordered list of repositories of the page "Open pull requests"
// (`/o/:org/pulls`), one `owner/name` per line, as the hub answers it (`GET /v1/orgs/{org}/pull-overview`, read with
// every visit and after every save, never kept). An admin of the organization edits the list and saves it whole (`PUT`);
// a member reads it. There is no default: an organization without a setting shows an empty list. A refused save names
// the lines the hub points at. A calm page (06-web.md section 12.3c): one field, no list. In the DFX Work design: the
// page head with the way to "Open pull requests", one card "Repositories" (the number of the stored ones) with the
// design's form (the field at most 560 px, the button left below it), no sentence under the heading.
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
import { everythingQuery } from '../../../core/pulls/filters';
import { useStore } from '../../hooks/useStore';
import { Card, CARD_BODY, CARD_FORM, FORM_AREA, FORM_LABEL } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { useOrgView } from '../tasks/hooks';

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
  const all = useStore(everythingQuery, app.store);
  const id = useId();
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const read = useSetting(org);
  // the text the admin edits; null: the setting as read
  const [text, setText] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<{ readonly code: string; readonly lines: readonly number[] } | null>(null);
  // the design's page: the head with the way to the page this list sets, one card with the form
  const page = (children: ReactNode, count?: number) => (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.setting.title')} testId="pull-overview.info">
              {t('repos.setting.intro')}
            </Info>
          }
          title={t('repos.setting.title')}
          testId="pull-overview"
          tools={
            // every pull request of the repositories this list sets, not only the reader's own
            <Link className={BUTTON} to={`/o/${encodeURIComponent(org)}/pulls${all}`} data-testid="pull-overview.page">
              {t('repos.setting.page')}
            </Link>
          }
        />
      }
      testId="pull-overview.screen"
    >
      <Card
        title={t('repos.open.repos')}
        {...(count !== undefined && { count })}
        headBelow={16}
        testId="pull-overview.card"
      >
        <div className={CARD_BODY}>{children}</div>
      </Card>
    </Page>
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
      className={CARD_FORM}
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
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-repos`}>{t('repos.setting.field')}</label>
        <textarea
          id={`${id}-repos`}
          className={`${FORM_AREA} min-h-48`}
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
          <button type="submit" className={PRIMARY} disabled={busy} data-testid="pull-overview.save">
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
    repos.length,
  );
}
