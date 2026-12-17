// The overview of one pull request opened by its GitHub-shaped address (PR-DEEP-LINK, 06-web.md section 5.6b, a calm
// page of ADR-796): `/github/:owner/:repo/pull/:number` on this origin names the same pull request as the same path on
// github.com, and shows it inside the app, whatever organization the app has selected.
//
// - The heading names the pull request (`owner/name#n` as the address spells it) with "Open on GitHub" (https only).
// - Its links in every organization and workgroup the user reads (`core/pulls/deeplink.ts` `findPull`), newest first,
//   each with its organization and workgroup (a link to that workgroup's pull requests) and the one row of a link
//   (`PullRow`: the state - also merged or closed as the hub keeps it -, the conflict state, the linked task, the
//   responsible person, the review verdict, auto-merge and the actions the user's rights allow), the first
//   `OVERVIEW_LIMIT`, then how many more.
// - Per organization that names it, who is responsible and the other tasks that took part (`ResponsibleAnswer`).
// - A pull request no task of a readable workgroup touched, and one the user has no access to, read the same: nothing
//   tells them apart, so the page never discloses that an inaccessible workgroup knows it.
// - What could not be searched is said in one line each: links that did not verify, workgroups still being unlocked,
//   organizations whose read failed (with "Try again").
// - A malformed address (no owner, a name GitHub would not allow, a number that is no pull request number) says so
//   and offers the way into the app; nothing is read.
//
// Nothing is kept across loads: every visit, reload and "Try again" reads anew.
import { useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { formatNumber } from '../../../core/i18n';
import { pullKey, pullLabel, type PullRef, pullUrl } from '../../../core/pulls/address';
import { type DeepLinkFound, type DeepLinkHit, deepLinkRef, findPull } from '../../../core/pulls/deeplink';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PullRow } from '../../pulls/PullRow';
import { ResponsibleAnswer } from '../../pulls/Responsible';
import { useAppEnv } from '../../shell/context';
import { useDirectory } from '../tasks/hooks';
import '../../../core/i18n/lazy/pulls';

const LINK =
  'inline-flex min-h-11 items-center text-blue-800 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const BUTTON = 'min-h-11 self-start rounded border border-gray-300 px-4';

/** The state of the read; a failure is no state of its own: `findPull` names every organization it could not search in
 *  `unchecked` and never rejects. */
type Status = { readonly kind: 'loading' } | { readonly kind: 'ready'; readonly found: DeepLinkFound };

export function PullDeepLinkScreen() {
  const { owner, repo, number } = useParams();
  const ref = useMemo(() => deepLinkRef({ owner, repo, number }), [owner, repo, number]);
  if (ref === null) return <Invalid />;
  return <Lookup key={pullKey(ref)} pull={ref} />;
}

/** A malformed address (module comment). */
function Invalid() {
  const { t } = useI18n();
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-3 p-4" data-testid="deeplink.invalid">
      <h1 className="text-xl font-semibold">{t('pulls.deeplink.invalid.title')}</h1>
      <p className="text-sm text-gray-700">{t('pulls.deeplink.invalid.text')}</p>
      <Link className={`${LINK} self-start`} to="/app" data-testid="deeplink.home">
        {t('pulls.deeplink.home')}
      </Link>
    </main>
  );
}

/** The organization and workgroup of a link, the workgroup's name a link to its pull requests. */
function Place({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const place = t('pulls.deeplink.place', {
    org: directory.orgName ?? t('pulls.deeplink.org.unnamed'),
    wg: directory.workgroups.get(wg) ?? t('pulls.wg.unnamed'),
  });
  return (
    <Link
      className={`${LINK} self-start text-sm [overflow-wrap:anywhere]`}
      to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/pulls`}
      data-testid="deeplink.place"
      data-org={org}
      data-wg={wg}
    >
      {place}
    </Link>
  );
}

/** The name of an organization (for the responsible part of each organization). */
function OrgName({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  return (
    <h2 className="text-base font-semibold [overflow-wrap:anywhere]" data-testid="deeplink.org" data-org={org}>
      {directory.orgName ?? t('pulls.deeplink.org.unnamed')}
    </h2>
  );
}

function Hit({ hit }: { readonly hit: DeepLinkHit }) {
  const { link } = hit;
  return (
    <li
      className="flex min-w-0 flex-col gap-1 px-3 py-2"
      data-testid="deeplink.hit"
      data-org={hit.org}
      data-wg={link.wg}
      data-task={link.taskId}
    >
      <Place org={hit.org} wg={link.wg} />
      <PullRow org={hit.org} link={link} writer={hit.writer} showTask />
    </li>
  );
}

function Found({ found, onRetry }: { readonly found: DeepLinkFound; readonly onRetry: () => void }) {
  const { t, locale } = useI18n();
  const { hits, tasks, unverified, locked, unchecked } = found;
  const shown = hits.slice(0, OVERVIEW_LIMIT);
  return (
    <>
      {hits.length === 0 && tasks.length === 0 && (
        <p className="text-sm text-gray-800" data-testid="deeplink.none">
          {t('pulls.deeplink.none')}
        </p>
      )}
      {hits.length > 0 && (
        <section className="flex flex-col gap-2" aria-label={t('pulls.deeplink.links')} data-testid="deeplink.links">
          <h2 className="text-base font-semibold">{t('pulls.deeplink.links')}</h2>
          <ul className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white">
            {shown.map((hit) => (
              <Hit key={`${hit.org} ${hit.link.wg} ${hit.link.epoch} ${hit.link.tag}`} hit={hit} />
            ))}
          </ul>
          {hits.length > shown.length && (
            <p className="text-sm text-gray-700" data-testid="deeplink.links.more">
              {t('pulls.deeplink.links.more', { count: formatNumber(hits.length - shown.length, locale) })}
            </p>
          )}
        </section>
      )}
      {tasks.map(({ org, responsible }) => (
        <section key={org} className="flex flex-col gap-1" data-testid="deeplink.tasks" data-org={org}>
          <OrgName org={org} />
          {/* every other task that took part is named here, whatever its workgroup; what did not verify is counted
              once below for the whole page */}
          <ResponsibleAnswer org={org} wg={null} found={{ ...responsible, unverified: 0 }} />
        </section>
      ))}
      {unverified > 0 && (
        <p className="text-sm text-amber-900" data-testid="deeplink.unverified">
          {t('pulls.involved.unverified', { count: formatNumber(unverified, locale) })}
        </p>
      )}
      {locked > 0 && (
        <p role="status" className="text-sm text-gray-700" data-testid="deeplink.locked">
          {t('pulls.deeplink.locked', { count: formatNumber(locked, locale) })}
        </p>
      )}
      {unchecked.length > 0 && (
        <div className="flex flex-col gap-2" role="alert" data-testid="deeplink.unchecked">
          <p className="text-sm text-red-800" data-codes={unchecked.map((item) => item.code).join(' ')}>
            {t('pulls.deeplink.unchecked', { count: formatNumber(unchecked.length, locale) })}
          </p>
          <button type="button" className={BUTTON} onClick={onRetry} data-testid="deeplink.retry">
            {t('pulls.reload')}
          </button>
        </div>
      )}
    </>
  );
}

/** Reads the pull request over every organization of the user (module comment). */
function Lookup({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  // the organizations as one text, so a new profile object with the same organizations reads nothing anew
  const orgs = meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
  // whether the organizations are known yet (the profile of `GET /v1/me`)
  const known = profile !== null;
  const [attempt, setAttempt] = useState(0);
  // the read the page shows: an answer counts only for the read it was asked for (the attempt and the organizations)
  const request = `${attempt} ${orgs}`;
  const [answer, setAnswer] = useState<{ readonly request: string; readonly found: DeepLinkFound } | null>(null);
  useEffect(() => {
    if (!known) return undefined;
    let live = true;
    void findPull(app.tasks, pull, orgs === '' ? [] : orgs.split(' ')).then((found) => {
      // an answer for an address or attempt left already is dropped
      if (live) setAnswer({ request, found });
    });
    return () => {
      live = false;
    };
  }, [app, pull, orgs, request, known]);
  const status: Status =
    known && answer !== null && answer.request === request
      ? { kind: 'ready', found: answer.found }
      : { kind: 'loading' };
  const retry = () => setAttempt((value) => value + 1);
  return (
    <main
      className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-3 p-4"
      data-testid="deeplink.screen"
      data-pull={pullLabel(pull)}
      data-status={status.kind}
    >
      <div className="flex min-w-0 flex-col gap-1">
        <h1 className="text-xl font-semibold [overflow-wrap:anywhere]" data-testid="deeplink.title">
          {t('pulls.deeplink.title', { name: pullLabel(pull) })}
        </h1>
        <a
          className={`${LINK} self-start text-sm`}
          href={pullUrl(pull)}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="deeplink.github"
        >
          {t('pulls.deeplink.github')}
        </a>
      </div>
      {status.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700" data-testid="deeplink.loading">
          {t('pulls.deeplink.loading')}
        </p>
      )}
      {status.kind === 'ready' && <Found found={status.found} onRetry={retry} />}
    </main>
  );
}
