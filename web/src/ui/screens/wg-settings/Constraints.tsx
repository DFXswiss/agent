// Whether the hub holds the merge rules of the workgroup's newest settings (`loadConstraints`, ADR-1316 D-7): while it
// does not, it merges nothing for the workgroup, so the settings page says so as soon as it opens, with the cause and
// the step that repairs it, and never calls settings saved whose merge rules were not published.
//
// - `useConstraints`: the state as the hub answers it, read when the page opens, after a publication that failed and on
//   every signal of the live channel, never by an interval: newer settings arrived, the hub reports a change (frame
//   `merge_constraints`), the channel is back after a gap. While an own save or publication runs (`during`,
//   `publish`), a signal waits for its end: the hub streams the own settings event before its merge rules are
//   published. The state is only ever the hub's answer, also after an own publication, never worked out here (KONZEPT
//   E-101). Merge rules the hub calls current are compared with the settings this browser holds of that event
//   (`loadCompared`): on a difference a writer's page publishes the held ones, the hub answers with the dispute, and
//   the page shows it.
//   Apart from it, the outcome of the page's own last publication, of a save (`settled`) or of "publish again"
//   (`publish`, which writes no new settings event), with the settings event it was for; `settle` says how long that
//   holds.
// - `ConstraintsNotice`: nothing while the hub holds the newest merge rules. Otherwise the own failure and the hub's
//   state beside each other, for a writer with "publish again" where that can help; a dispute is never hidden by an own
//   failure. It has one place at a time: below the form for the outcome of a save, else at the top of the card.
import { useCallback, useEffect, useRef, useState } from 'react';
import { pullEvents } from '../../../core/tasks/pull';
import {
  type KeptConstraints,
  keptDiffers,
  KIND,
  loadCompared,
  PUBLICATION_REASONS,
  type PublicationOf,
  publishNewest,
} from '../../../core/wg-settings/settings';
import '../../../core/i18n/lazy/wg-settings';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;

/** The command of the agent tool that publishes the merge rules of `wg` again. */
const commandOf = (wg: string): string => `agent-platform wg settings publish --wg ${wg}`;

/** Failures publishing again cannot repair: a new save by this person, or by their connected agent, does. Merge rules
 *  that are not those of their settings event (`constraints_not_of_event`) are among them: this page publishes the
 *  ones of the settings it holds of that event, and the hub answers the same again. */
const NEEDS_SAVE: ReadonlySet<string> = new Set([
  'constraints_mismatch',
  'constraints_not_of_event',
  'not_settings_author',
  'settings_event_unbound',
  'settings_unread',
]);

export type Place = 'top' | 'save';

type Kept =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | ({ readonly kind: 'known' } & KeptConstraints);

/** The page's own last publication; `seq`: the `scope_seq` of its settings event, null when nobody could say it. */
type Outcome =
  | { readonly kind: 'published'; readonly seq: number | null }
  | { readonly kind: 'failed'; readonly seq: number | null; readonly reason: string }
  | null;

/** What is left of the own last publication once the hub answered: it ends with a newer settings event, and a failure
 *  also when the hub holds the merge rules of its event after all (only the answer was lost). `current` of another
 *  event ends no failure. That newer settings overtook an own save stays said until the next own publication: the newer
 *  event is what it reports. */
function settle(last: Outcome, { state, newestSeq }: KeptConstraints): Outcome {
  if (last === null || (last.kind === 'failed' && last.reason === 'settings_stale')) return last;
  if (last.seq === null || newestSeq > last.seq) return null;
  return state === 'current' && newestSeq === last.seq ? { kind: 'published', seq: last.seq } : last;
}

export interface Constraints {
  readonly wg: string;
  readonly kept: Kept;
  readonly outcome: Outcome;
  readonly place: Place;
  readonly busy: boolean;
  /** The `scope_seq` of the newest settings here when they are known to be another person's, else null: the hub takes
   *  their merge rules only from that person and their connected agent, so this page offers no publication of them
   *  while they are the hub's newest too. A later event at the hub may be this person's own: the page offers the
   *  publication then, which fetches that event first. */
  readonly foreign: number | null;
  readonly read: () => Promise<void>;
  readonly publish: () => Promise<void>;
  /** Runs a save; a signal that arrives meanwhile is read after it. */
  readonly during: <T>(save: () => Promise<T>) => Promise<T>;
  /** Takes the outcome of the publication a save made. */
  readonly settled: (own: PublicationOf) => Promise<void>;
}

/** The merge rules of `wg` at the hub (module comment); `latest`: the signed order of the newest settings here, null
 *  while they are not loaded yet; `writer`: whether this person may publish merge rules; `foreign`: the `scope_seq` of
 *  the newest settings here when they are known to be another person's (`Constraints.foreign`). */
export function useConstraints(
  org: string,
  wg: string,
  latest: string | null,
  writer = false,
  foreign: number | null = null,
): Constraints {
  const { app } = useAppEnv();
  const answered = useRef<unknown>(null); // the hub's last answer, compared once the settings are loaded
  const [kept, setKept] = useState<Kept>({ kind: 'loading' });
  const [outcome, setOutcome] = useState<Outcome>(null);
  const [place, setPlace] = useState<Place>('top');
  const [busy, setBusy] = useState(false);
  const turn = useRef(0);
  const changes = useStore((state) => state.mergeConstraints.changes[wg] ?? 0, app.store);
  const followed = useRef({ latest, changes });
  const running = useRef(false); // an own save or publication
  const missed = useRef(false); // a signal arrived while it ran

  const read = useCallback((): Promise<void> => {
    turn.current += 1;
    const own = turn.current;
    const show = (found: Kept) => {
      if (turn.current !== own) return; // a newer read or a publication answered since
      setKept(found);
      if (found.kind === 'known') setOutcome((last) => settle(last, found));
    };
    return loadCompared(app.tasks, wg, writer).then(
      ({ answer, ...found }) => {
        if (turn.current === own) answered.current = answer;
        show({ kind: 'known', ...found });
      },
      (caught: unknown) => show({ kind: 'failed', code: errorCode(caught) }),
    );
  }, [app, wg, writer]);

  useEffect(() => {
    void read();
  }, [read]);

  const signalled = useCallback(() => {
    if (running.current) missed.current = true;
    else void read();
  }, [read]);

  useEffect(() => {
    const before = followed.current;
    followed.current = { latest, changes };
    // the first loaded settings are no newer ones
    const newer = before.latest !== null && latest !== null && before.latest !== latest;
    // the settings loaded after the hub answered: the answer is compared with them now, and read again on a difference
    const differs = before.latest === null && latest !== null && keptDiffers(app.tasks, wg, answered.current);
    if (newer || before.changes !== changes || differs) signalled();
  }, [app, wg, latest, changes, signalled]);

  useLiveReload(app.store, signalled);

  /** Takes the outcome of an own publication and reads what the hub holds now, which covers every missed signal. */
  const take = async ({ scopeSeq: seq, publication }: PublicationOf, announced: boolean) => {
    missed.current = false;
    if (publication.published) {
      setKept({ kind: 'loading' }); // the state from before the publication says nothing any more
      setOutcome(announced ? { kind: 'published', seq } : null);
      await read();
      return;
    }
    setOutcome({ kind: 'failed', seq, reason: publication.reason });
    if (publication.reason === 'settings_stale') {
      // the settings the hub holds as the newest; a failed pull leaves the shown ones, and the read says what holds
      await pullEvents(app.tasks, org, wg, { kinds: [KIND] }).catch(() => undefined);
    }
    await read();
  };

  const during = async <T,>(work: () => Promise<T>): Promise<T> => {
    running.current = true;
    try {
      const done = await work();
      running.current = false;
      return done; // `take` reads what was missed
    } catch (caught) {
      running.current = false;
      if (missed.current) {
        missed.current = false;
        void read();
      }
      throw caught;
    }
  };

  const publish = async () => {
    setBusy(true);
    try {
      const own = await during(() => publishNewest(app.tasks, org, wg));
      // without an answer of the hub: the event whose state this page showed when it was asked to publish
      const shown = kept.kind === 'known' ? kept.newestSeq : null;
      await take({ ...own, scopeSeq: own.scopeSeq ?? shown }, true);
    } finally {
      setBusy(false);
    }
  };

  const settled = async (own: PublicationOf) => {
    setPlace('save');
    await take(own, false); // the form itself says that the settings are saved
  };

  return { wg, kept, outcome, place, busy, foreign, read, publish, during, settled };
}

export function ConstraintsNotice({
  constraints,
  at,
  writer,
}: {
  readonly constraints: Constraints;
  readonly at: Place;
  readonly writer: boolean;
}) {
  const { t, error } = useI18n();
  const { wg, kept, outcome, place, busy, foreign, read, publish } = constraints;
  if (place !== at) return null;
  const state = kept.kind === 'known' ? kept.state : null;
  if (outcome?.kind === 'published' && state === 'current') {
    return (
      <p role="status" data-testid="wg-settings.constraints.published">
        {t('wg-settings.constraints.published')}
      </p>
    );
  }
  const failure = outcome?.kind === 'failed' ? outcome.reason : null;
  const superseded = failure === 'settings_stale';
  const reason = (code: string) =>
    PUBLICATION_REASONS.some((known) => known === code)
      ? t(`wg-settings.constraints.reason.${code}`, { command: commandOf(wg) })
      : error(code).title;
  const unpublished = state === 'stale' || state === 'unpublished';
  // A failure holds only while its event is the newest, and its text says already that these merge rules are missing at
  // the hub and why. Everything else the hub says stands beside it, a dispute above all.
  const byState = failure === null || superseded;
  const warned = state !== null && state !== 'current' && (byState || !unpublished) ? state : null;
  const unread =
    kept.kind === 'failed'
      ? t('wg-settings.constraints.unread', { reason: error(kept.code).title })
      : kept.kind === 'known' && state === null
        ? t('wg-settings.constraints.state-unknown')
        : null;
  if (failure === null && warned === null && unread === null) return null;
  // somebody else's settings are published by a new save of this person alone, as the text beside says; they are the
  // ones in question unless the hub is known to hold a later event as the newest
  const theirs = foreign !== null && !(kept.kind === 'known' && kept.newestSeq > foreign);
  const own = writer && !theirs;
  const publishable = own && (byState ? unpublished : !NEEDS_SAVE.has(failure) && state !== 'disputed');
  return (
    <div
      role="alert"
      className="flex max-w-[560px] flex-col gap-2 rounded-lg border border-amber-400 p-4"
      data-testid="wg-settings.constraints"
      data-state={state ?? ''}
      data-reason={failure ?? ''}
    >
      {superseded && (
        <p data-testid="wg-settings.constraints.superseded">{t('wg-settings.constraints.reason.settings_stale')}</p>
      )}
      {failure !== null && !superseded && (
        <p data-testid="wg-settings.constraints.failed">
          {place === 'save'
            ? t('wg-settings.constraints.stored', { reason: reason(failure) })
            : t('wg-settings.constraints.not-published', { reason: reason(failure) })}
        </p>
      )}
      {warned !== null && (
        <p className="break-words" data-testid="wg-settings.constraints.state">
          {t(`wg-settings.constraints.${warned}`, { command: commandOf(wg) })}
        </p>
      )}
      {warned !== null && !writer && (
        <p data-testid="wg-settings.constraints.reader">{t('wg-settings.constraints.reader')}</p>
      )}
      {unread !== null && (
        <>
          <p data-testid="wg-settings.constraints.unread">{unread}</p>
          <button
            type="button"
            className={BUTTON}
            onClick={() => void read()}
            data-testid="wg-settings.constraints.read-again"
          >
            {t('wg-settings.constraints.read-again')}
          </button>
        </>
      )}
      {publishable && (
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => void publish()}
          data-testid="wg-settings.constraints.publish"
        >
          {busy
            ? t('wg-settings.constraints.publishing')
            : state === 'unpublished'
              ? t('wg-settings.constraints.publish.defaults')
              : t('wg-settings.constraints.publish')}
        </button>
      )}
    </div>
  );
}
