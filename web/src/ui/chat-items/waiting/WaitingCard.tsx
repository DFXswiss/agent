// The waiting card in a task's chat (06-web.md section 5.2, KOR-25, ADR-066): a `session.status` event of the state
// `waiting` (folded per reason and addressee by `core/github/waiting.ts`) asks the addressee (`for_user`: since
// KONZEPT E-72 / ADR-636 the task owner, whose access the task's agent acts with; the task owner for a body without
// it) to connect GitHub so that a held operation goes on. The owner connects right in the card (device flow or an
// existing token, the same `GithubConnect` as the settings section; it stacks on a phone); the connection is stored
// released to the task's workgroup (`release_wg`), so the held operation goes on with it. A stored connection older
// than the waiting item is the one the runner could not use, so the card says "connect again". There is no approval card: a repository outside a
// workgroup's optional list is refused as before (ADR-054).
//
// A `github_access` card (KOR-65, rule E-29): the connection does not reach the repository. It names the one next step
// the runner found (`next`): "connect" offers the OAuth App's sign-in right in the card, on a device that runs it (it
// reaches every repository of the account); "new_token" the link to create a token pre-filled for the owner plus the token way in the card; every
// other step (install the GitHub App for the owner, request the organisation's approval, authorise SSO, open the
// repository) is one link that opens GitHub in a new tab. Once the step is done at GitHub the runner sees it by itself
// and the operation goes on; the card turns "done" when the operation is registered.
//
// Everybody else sees "waiting for <name>" and no control. The card shows only the platform's own texts, the
// operation type (its catalog label, a known type or the dotted type the contract's pattern checked) and the repository
// name the contract's pattern checked – never text of the session. It turns into a short "done" row once GitHub is
// connected or every operation of the card is registered, into "expired" after `until`.
import '../../../core/i18n/lazy/github';
import { useEffect, useMemo } from 'react';
import { loadGithub } from '../../../core/github/connection';
import { type NextStep, waitStatus, type WaitingCard as Card } from '../../../core/github/waiting';
import type { TimelineItem } from '../../../core/chat/timeline';
import { ensureOperations } from '../../../core/operations/load';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useDirectory, useOrgView, useOwner, useTitles } from '../../screens/tasks/hooks';
import { GithubConnect } from '../../settings/sections/github/Connect';
import { useAppEnv } from '../../shell/context';
import { EventTime } from '../../task-tabs/chat/EventTime';
import { useTypeLabel } from '../operation/Card';
import { knownPersonName } from '../../names/names';

const LINK = 'min-h-11 self-start rounded bg-blue-700 px-4 py-2 text-white';

/** The one next step of an access card for its addressee (module comment). */
export function AccessStep({ step, releaseWg }: { readonly step: NextStep; readonly releaseWg?: string }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-2" data-testid="waiting.step" data-action={step.action}>
      <p className="text-sm">{t(`github.waiting.access.${step.action}`, { owner: step.owner })}</p>
      {step.url !== null && (
        <a className={LINK} href={step.url} target="_blank" rel="noopener noreferrer" data-testid="waiting.step.link">
          {t(`github.waiting.access.link.${step.action}`, { owner: step.owner })}
        </a>
      )}
      {step.action === 'connect' && <GithubConnect app="oauth_app" releaseWg={releaseWg} />}
      {step.action === 'new_token' && <GithubConnect releaseWg={releaseWg} />}
    </div>
  );
}

/**
 * What a waiting card shows (module comment): its status, kind, addressee and their name, whether the reader is the
 * addressee, whether a stored connection is stale, and the clock; shared by the chat's card and the tab "Claude Code".
 */
export function useWaiting(card: Card, task: TaskRow) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { state, userId } = useOrgView(task.org_id);
  const tasks = useMemo(() => [task], [task]);
  useTitles(tasks);
  const owner = useOwner(task);
  const directory = useDirectory(task.org_id, state !== null);
  const addressee = card.forUser ?? owner;
  const isOwner = addressee !== null && addressee === userId;
  const github = useStore((store) => store.github, app.store);
  const rows = useStore((store) => store.operations.rows, app.store);
  const now = useNow(true, 1000);
  useEffect(() => {
    ensureOperations(app.tasks, task.task_id).catch(() => undefined);
  }, [app, task.task_id]);
  useEffect(() => {
    if (isOwner && github.status === 'unknown') loadGithub(app.tasks).catch(() => undefined);
  }, [app, isOwner, github.status]);
  const created = isOwner && github.status === 'connected' ? Date.parse(github.createdAt) : NaN;
  const connectedAt = Number.isNaN(created) ? null : created;
  const status = waitStatus(card, { now, connectedAt, rows });
  const access = card.reason === 'github_access';
  const kind = access ? 'access' : 'connection';
  // a nameless addressee reads as the task owner only when it is the owner; an older runner's card may name another
  // person (ADR-628 runners always name the owner)
  const ownerName =
    knownPersonName(t, directory, addressee) ??
    t(
      card.forUser === null || card.forUser === owner
        ? 'github.waiting.owner.unknown'
        : 'github.waiting.person.unknown',
    );
  const stale = github.status === 'unverifiable' || connectedAt !== null;
  return { status, access, kind, isOwner, ownerName, stale, now };
}

function TaskCard({ item, card, task }: { readonly item: TimelineItem; readonly card: Card; readonly task: TaskRow }) {
  const { t } = useI18n();
  const typeLabel = useTypeLabel();
  const { status, access, kind, isOwner, ownerName, stale, now } = useWaiting(card, task);
  if (status !== 'open')
    return (
      <p
        className="text-center text-xs text-gray-600"
        role="status"
        data-testid="waiting.card"
        data-reason={card.reason}
        data-status={status}
      >
        {t(`github.waiting.${status}.${kind}`)} <EventTime at={item.at} />
      </p>
    );
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-lg border border-amber-300 bg-amber-50 p-4 sm:p-4"
      aria-label={t('github.waiting.label')}
      data-testid="waiting.card"
      data-reason={card.reason}
      data-status={status}
      data-owner={isOwner}
    >
      <h3 className="font-semibold" data-testid="waiting.title">
        {t(`github.waiting.${kind}.title`)}
      </h3>
      {isOwner ? (
        <p className="text-sm">{t(`github.waiting.${kind}.body`)}</p>
      ) : (
        <p className="text-sm" data-testid="waiting.other">
          {t(`github.waiting.other.${kind}`, { owner: ownerName })}
        </p>
      )}
      <dl className="grid grid-cols-[auto_1fr] gap-x-2 text-sm">
        <dt className="text-gray-700">{t('github.waiting.operation')}</dt>
        <dd className="break-words" data-testid="waiting.operation" data-type={card.operationType}>
          {typeLabel(card.operationType)}
        </dd>
        {card.repo !== null && (
          <>
            <dt className="text-gray-700">{t('github.waiting.repo')}</dt>
            <dd className="break-all font-mono" data-testid="waiting.repo">
              {card.repo}
            </dd>
          </>
        )}
      </dl>
      <p className="text-xs text-gray-700" data-testid="waiting.until">
        {card.operations.length > 1 && `${t('github.waiting.count', { count: card.operations.length })} `}
        {t('github.waiting.until', { minutes: Math.max(1, Math.ceil((card.until - now) / 60_000)) })}{' '}
        <EventTime at={item.at} />
      </p>
      {isOwner && access && card.next !== null && <AccessStep step={card.next} releaseWg={task.wg_id} />}
      {isOwner && !access && (
        <>
          {stale && (
            <p className="text-sm" data-testid="waiting.reconnect">
              {t('github.waiting.connection.reconnect')}
            </p>
          )}
          <GithubConnect releaseWg={task.wg_id} />
        </>
      )}
    </section>
  );
}

/** The task of a waiting item's session, while it is in the store. */
export function useWaitingTask(item: TimelineItem): TaskRow | undefined {
  const { app } = useAppEnv();
  return useStore((store) => {
    const id = store.tasks.sessions[item.sessionId ?? '']?.row.task_id;
    return id === undefined ? undefined : store.tasks.tasks[id];
  }, app.store);
}

/** The card of a folded waiting item; null while the item's task is not in the store. */
export function WaitingCard({ item, card }: { readonly item: TimelineItem; readonly card: Card }) {
  const task = useWaitingTask(item);
  return task === undefined ? null : <TaskCard item={item} card={card} task={task} />;
}
