// "Merge after Review 1" of one pull request (`PullMergeAfter`, its page) and of one task (`TaskMergeAfter`, the tab
// "Details"): whether an admin released it, so that the hub merges after a clean Review 1 and Review 2 follows the
// merge (ADR-1153, amendment of 2026-12-30; `core/merges/mergeAfter.ts`).
//
// - One line says what holds now, as the hub answers it, and below it who released it and when. On a pull request the
//   line also names the release of its task and the organization's setting, which hold where the pull request has no
//   release of its own.
// - An admin of the organization releases or takes back with one button; everybody else only reads. The hub decides who
//   may, and a refusal is said in words with its code.
// - Both cards are live: another person's change shows without a reload (`useRelease`). When such a read fails, the card
//   keeps its last answer and says so with "Try again". A late answer of the own change never hides a newer read.
// - A pull request that takes no release (into `staging` or `main`) and one the hub does not keep have no card.
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { meOrgs } from '../../core/account/session';
import {
  loadPullRelease,
  loadTaskRelease,
  type PullRelease,
  type Release,
  savePullRelease,
  saveTaskRelease,
  type SetBy,
} from '../../core/merges/mergeAfter';
import { HubError } from '../../core/net/signedFetch';
import type { PullRef } from '../../core/pulls/address';
import type { DeepLinkFound } from '../../core/pulls/deeplink';
import { requestErrorCode } from '../../core/requests/client';
import type { TaskRow } from '../../core/store/slices/tasks';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useLiveReload } from '../hooks/useLiveReload';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useChanges } from '../screens/repos/hooks';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { Again, ChangeFailed, PersonName, useChange } from './parts';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/pulls';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;

interface Load<T> {
  /** The last answer, null without one. */
  readonly value: T | null;
  /** The code of the newest read when it failed, null after one that succeeded and after a saved change. */
  readonly failed: string | null;
}

const NOTHING = { value: null, failed: null };

/** The answer of `read`, nothing for what the hub does not keep, with "read again" and the answer of a change. It is
 *  read again on every live frame `pulls` of `org`, which the hub sends after each change of a release, of a pull request
 *  as of a task, and after every reconnect, since missed frames are not replayed. The answer shown stays until a newer
 *  one arrives; when reading again fails it stays with the failure beside it. Only an answer of another `read` is never
 *  kept.
 *
 *  `begin` is called when a change is sent and gives what takes its answer. That answer may arrive late, after a read
 *  that saw another person's newer change: it never takes the place of a read that began after the change was sent, and a
 *  change that overlapped a read is followed by a new one, so the last word is always what the hub holds then. */
function useRelease<T>(org: string, read: () => Promise<T>) {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [load, setLoad] = useState<Load<T>>(NOTHING);
  const [attempt, setAttempt] = useState(0);
  const answered = useRef<typeof read | null>(null);
  /** The reads so far: what the newest one reads, its number, whether it still waits, and the newest one answered. */
  const reads = useRef({ of: read, begun: 0, waiting: false, answered: 0 });
  useEffect(() => {
    let live = true;
    const turn = reads.current.begun + 1;
    reads.current = { ...reads.current, of: read, begun: turn, waiting: true };
    read().then(
      (value) => {
        if (!live) return;
        answered.current = read;
        reads.current = { ...reads.current, waiting: false, answered: turn };
        setLoad({ value, failed: null });
      },
      (caught: unknown) => {
        if (!live) return;
        // a failure is an answer too: a late answer of an older change never brings back what this read took away
        reads.current = { ...reads.current, waiting: false, answered: turn };
        const none = caught instanceof HubError && caught.code === 'not_found';
        const same = answered.current === read;
        setLoad((last) => (none ? NOTHING : { value: same ? last.value : null, failed: requestErrorCode(caught) }));
      },
    );
    return () => {
      live = false;
    };
  }, [read, attempt, changes]);
  const again = useCallback(() => setAttempt((value) => value + 1), []);
  useLiveReload(app.store, again);
  const begin = useCallback(() => {
    const before = reads.current;
    return (value: T) => {
      const now = reads.current;
      if (now.of !== read) return; // the card shows another pull request or task by now
      if (now.answered <= before.begun) setLoad({ value, failed: null });
      if (before.waiting || now.begun !== before.begun) again();
    };
  }, [read, again]);
  return { ...load, again, begin };
}

/** Whether the person is an admin of the organization by its verified log. */
function useAdmin(org: string): boolean {
  const { state, userId } = useOrgView(org);
  return state !== null && userId !== null && state.isAdmin(userId);
}

/** Who released it and when. */
function By({ org, set }: { readonly org: string; readonly set: SetBy }) {
  const { t } = useI18n();
  return (
    <p className="m-0 flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm text-gray-600" data-testid="merge.after.by">
      {t('merge.after.by')}
      <PersonName org={org} id={set.by} testId="merge.after.person" />
      <TimeLabel at={Date.parse(set.at)} testId="merge.after.at" />
    </p>
  );
}

/** The card's frame: its title, the line of what holds, who set it and the admin's button. */
function AfterCard({
  title,
  beside,
  info,
  line,
  by,
  children,
}: {
  readonly title: string;
  readonly beside?: string | null;
  readonly info: string;
  readonly line: { readonly key: string; readonly holds: boolean } | null;
  readonly by?: ReactNode;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const heading = useId();
  return (
    <section className={CARD_SECTION} aria-labelledby={heading} data-testid="merge.after">
      <InfoRow
        info={
          <Info topic={title} testId="merge.after.info">
            {info}
          </Info>
        }
      >
        <h2 id={heading} className={`${CARD_TITLE} flex min-w-0 flex-wrap items-baseline gap-x-2`}>
          {title}
          {beside != null && (
            <span className="min-w-0 text-xs font-normal tracking-normal text-gray-500" data-testid="merge.after.org">
              {beside}
            </span>
          )}
        </h2>
      </InfoRow>
      {line !== null && (
        <StateLabel
          label={t(`merge.after.line.${line.key}`)}
          ring={line.holds ? 'ok' : 'wait'}
          wrap
          code={line.key}
          testId="merge.after.line"
        />
      )}
      {by}
      {children}
    </section>
  );
}

/** "Release" or "Take back" for an admin, with the failure of the change. */
function Change<T extends Release>({
  value,
  save,
  begin,
}: {
  readonly value: T;
  readonly save: (released: boolean) => Promise<T>;
  /** What takes the answer of a change sent now (`useRelease`). */
  readonly begin: () => (value: T) => void;
}) {
  const { t } = useI18n();
  const { busy, failed, act } = useChange();
  return (
    <>
      <button
        type="button"
        className={BUTTON}
        disabled={busy}
        onClick={() => void act(() => save(!value.released), begin())}
        data-testid={value.released ? 'merge.after.take_back' : 'merge.after.release'}
      >
        {t(value.released ? 'merge.after.take_back' : 'merge.after.release')}
      </button>
      {failed !== null && <ChangeFailed failure={failed} testId="merge.after.failed" />}
    </>
  );
}

/** The failed newest read, with "Try again"; beside it stays the last answer, if there is one. */
function Failed({ code, again }: { readonly code: string; readonly again: () => void }) {
  const { t } = useI18n();
  return (
    <p role="alert" className="m-0 text-sm text-red-800" data-testid="merge.after.unread" data-code={code}>
      {t('merge.after.unread')} <Again onClick={again} testId="merge.after.retry" />
    </p>
  );
}

/** The card of each organization of the user that keeps the pull request, those that link or name it first. */
export function PullMergeAfter({ pull, found }: { readonly pull: PullRef; readonly found: DeepLinkFound }) {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  const { hits, tasks } = found;
  const named = useMemo(() => new Set([...hits, ...tasks].map((item) => item.org)), [hits, tasks]);
  const orgs = useMemo(() => [...new Set([...named, ...meOrgs(profile).map((me) => me.org_id)])], [named, profile]);
  return (
    <>
      {orgs.map((org) => (
        <OrgMergeAfter key={org} org={org} pull={pull} named={named.has(org)} several={orgs.length > 1} />
      ))}
    </>
  );
}

function OrgMergeAfter({
  org,
  pull,
  named,
  several,
}: {
  readonly org: string;
  readonly pull: PullRef;
  /** The organization links or names the pull request: only then a failed first read says so. */
  readonly named: boolean;
  readonly several: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const admin = useAdmin(org);
  const { repo, number } = pull;
  const read = useCallback(() => loadPullRelease(app.tasks, org, repo, number), [app, org, repo, number]);
  const { value, failed, again, begin } = useRelease<PullRelease>(org, read);
  if (value === null ? failed === null || !named : !value.releasable && !value.released) return null;
  const set = value === null ? null : value.level === 'pull' ? value.set : value.level === 'task' ? value.task : null;
  return (
    <AfterCard
      title={t('merge.after.title')}
      beside={several ? (directory.orgName ?? t('pulls.deeplink.org.unnamed')) : null}
      info={t('merge.after.pull.info')}
      line={value === null ? null : { key: value.level ?? 'both', holds: value.level !== null }}
      by={set !== null && <By org={org} set={set} />}
    >
      {failed !== null && <Failed code={failed} again={again} />}
      {value !== null && admin && (
        <Change
          value={value}
          save={(released) => savePullRelease(app.tasks, org, repo, number, released)}
          begin={begin}
        />
      )}
    </AfterCard>
  );
}

/** The card of the task (module comment). */
export function TaskMergeAfter({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { task_id: task, org_id: org } = row;
  const admin = useAdmin(org);
  const read = useCallback(() => loadTaskRelease(app.tasks, task), [app, task]);
  const { value, failed, again, begin } = useRelease<Release>(org, read);
  if (value === null && failed === null) return null;
  return (
    <AfterCard
      title={t('merge.after.title')}
      info={t('merge.after.task.info')}
      line={value === null ? null : { key: value.released ? 'released' : 'inherit', holds: value.released }}
      by={value !== null && value.released && value.set !== null && <By org={org} set={value.set} />}
    >
      {failed !== null && <Failed code={failed} again={again} />}
      {value !== null && admin && (
        <Change value={value} save={(released) => saveTaskRelease(app.tasks, task, released)} begin={begin} />
      )}
    </AfterCard>
  );
}
