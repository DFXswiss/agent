// Whether the hub holds the merge rules of the workgroup's newest settings (`loadConstraints`, ADR-1316 D-7): while it
// does not, it merges nothing for the workgroup, so the settings page says so as soon as it opens, with the cause and
// the step that repairs it, and never calls settings saved whose merge rules were not published.
//
// - `useConstraints`: the state as the hub answers it, read when the page opens, after a publication that failed and on
//   every signal of the live channel, never by an interval: newer settings arrived, the hub reports a change (frame
//   `merge_constraints`), the channel is back after a gap. While an own save or publication runs (`during`,
//   `publish`), a signal waits for its end: the hub streams the own settings event before its merge rules are
//   published. And the outcome of the last publication, of a save (`settled`) or of "publish again" (`publish`, which
//   writes no new settings event).
// - `ConstraintsNotice`: nothing while the hub holds the newest merge rules. Otherwise the warning, for a writer with
//   "publish again" where that can help. It has one place at a time: below the form for the outcome of a save, else at
//   the top of the card.
import { useCallback, useEffect, useRef, useState } from 'react';
import { pullEvents } from '../../../core/tasks/pull';
import {
  type ConstraintsState,
  KIND,
  loadConstraints,
  type Publication,
  PUBLICATION_REASONS,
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

/** Failures publishing again cannot repair: a new save by this person does. */
const NEEDS_SAVE: ReadonlySet<string> = new Set(['constraints_mismatch', 'not_settings_author', 'settings_unread']);

export type Place = 'top' | 'save';

type Kept =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'known'; readonly state: ConstraintsState };

type Outcome = { readonly kind: 'published' } | { readonly kind: 'failed'; readonly reason: string } | null;

export interface Constraints {
  readonly wg: string;
  readonly kept: Kept;
  readonly outcome: Outcome;
  readonly place: Place;
  readonly busy: boolean;
  readonly read: () => Promise<void>;
  readonly publish: () => Promise<void>;
  /** Runs a save; a signal that arrives meanwhile is read after it. */
  readonly during: <T>(save: () => Promise<T>) => Promise<T>;
  /** Takes the outcome of the publication a save made. */
  readonly settled: (publication: Publication) => Promise<void>;
}

/** The merge rules of `wg` at the hub (module comment); `latest`: the signed order of the newest settings here, null
 *  while they are not loaded yet. */
export function useConstraints(org: string, wg: string, latest: string | null): Constraints {
  const { app } = useAppEnv();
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
      // the failure is over once the hub holds the newest merge rules, also where only its answer was lost
      if (found.kind === 'known' && found.state === 'current') {
        const over = (last: Outcome) => last?.kind === 'failed' && last.reason !== 'settings_stale';
        setOutcome((last) => (over(last) ? { kind: 'published' } : last));
      }
    };
    return loadConstraints(app.tasks, wg).then(
      ({ state }) => show({ kind: 'known', state }),
      (caught: unknown) => show({ kind: 'failed', code: errorCode(caught) }),
    );
  }, [app, wg]);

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
    if (newer || before.changes !== changes) signalled();
  }, [latest, changes, signalled]);

  useLiveReload(app.store, signalled);

  const take = async (publication: Publication) => {
    const signal = missed.current;
    missed.current = false;
    if (publication.published) {
      turn.current += 1; // an older read must not bring the warning back
      setKept({ kind: 'known', state: 'current' });
      setOutcome({ kind: 'published' });
      if (signal) void read(); // perhaps a dispute or newer settings since
      return;
    }
    setOutcome({ kind: 'failed', reason: publication.reason });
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
      await take(await during(() => publishNewest(app.tasks, org, wg)));
    } finally {
      setBusy(false);
    }
  };

  const settled = async (publication: Publication) => {
    setPlace('save');
    await take(publication);
    if (publication.published) setOutcome(null); // the form itself says that the settings are saved
  };

  return { wg, kept, outcome, place, busy, read, publish, during, settled };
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
  const { wg, kept, outcome, place, busy, read, publish } = constraints;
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
      ? t(`wg-settings.constraints.reason.${code}`)
      : error(code).title;
  // a failed publication says already that the hub merges nothing; only newer settings leave the state itself to say
  const byState = failure === null || superseded;
  const warned = byState && state !== null && state !== 'current' ? state : null;
  const unread = byState && kept.kind === 'failed' ? kept.code : null;
  if (failure === null && warned === null && unread === null) return null;
  const publishable =
    writer &&
    (byState
      ? warned === 'stale' || warned === 'unpublished'
      : !NEEDS_SAVE.has(failure) && state !== 'disputed');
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
          <p data-testid="wg-settings.constraints.unread">
            {t('wg-settings.constraints.unread', { reason: error(unread).title })}
          </p>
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
