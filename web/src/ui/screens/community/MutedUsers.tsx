// The muted users of the community for moderators (14-community.md section 6): each with the last known name (from the
// loaded messages) and the sender mark, else the mark alone, the time of the mute and "Unmute". The dialog reads and
// shows the newest ten with the hub's number of all; "Show all {n}" leads to their list page (`MutesScreen.tsx`,
// `/community/mutes`), which shows the same rows.
import { useCallback, useEffect, useState } from 'react';
import { codeOf, MUTES_COUNTED } from '../../../core/community/codes';
import type { Community, Mute, MutesPage } from '../../../core/community/engine';
import type { CommunityMessage } from '../../../core/store/slices/community';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Sheet } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { BUTTON } from '../task/look';
import { fullTime, Mark } from './parts';

/** The list page of the muted users. */
export const MUTES_PATH = '/community/mutes';

/** The newest display name of `user` among the loaded messages, null without one. */
export function lastName(messages: readonly CommunityMessage[], user: string): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]!;
    if (message.author === user && message.name !== null) return message.name;
  }
  return null;
}

/** One row: the mute, the name if one is known, and what "Unmute" needs. */
export interface MuteItem {
  readonly mute: Mute;
  readonly name: string | null;
  readonly busy: boolean;
  readonly onUnmute: (user: string) => void;
}

export const muteKey = (item: MuteItem): string => item.mute.user;

export function MuteRow({ item }: RowProps<MuteItem>) {
  const { t, locale } = useI18n();
  const { mute, name, busy, onUnmute } = item;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      {name !== null && (
        <span className="break-all font-medium" data-testid="community.mutes.name">
          {name}
        </span>
      )}
      <Mark user={mute.user} testId="community.mutes.mark" />
      {mute.mutedAt > 0 && (
        <span className="text-xs text-gray-600" data-testid="community.mutes.time">
          {t('community.mutes.since', { time: fullTime(mute.mutedAt, locale) })}
        </span>
      )}
      <button
        type="button"
        className={`${BUTTON} ml-auto`}
        disabled={busy}
        onClick={() => onUnmute(mute.user)}
        data-testid="community.mutes.unmute"
      >
        {t('community.mutes.unmute')}
      </button>
    </div>
  );
}

/** The rows of `mutes` with the last known names, and "Unmute": `done` runs after one, `code` is a refusal's. */
export function useMuteItems(engine: Community, mutes: readonly Mute[], done: () => void) {
  const { app } = useAppEnv();
  const messages = useStore((state) => state.community.messages, app.store);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const onUnmute = useCallback(
    (user: string) => {
      setBusy(true);
      setCode(null);
      engine
        .setMuted(user, false)
        .then(done, (failure: unknown) => setCode(codeOf(failure)))
        .finally(() => setBusy(false));
    },
    [engine, done],
  );
  const items = mutes.map((mute): MuteItem => ({ mute, name: lastName(messages, mute.user), busy, onUnmute }));
  return { items, code };
}

const NONE: readonly Mute[] = [];

function MutedList({ engine }: { readonly engine: Community }) {
  const { t, error } = useI18n();
  const [mutes, setMutes] = useState<MutesPage | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  // bumped after an unmute: the list is read again
  const [version, setVersion] = useState(0);
  const again = useCallback(() => setVersion((count) => count + 1), []);
  useEffect(() => {
    // an answer that a newer read replaced, or that comes after the sheet closed, changes nothing
    let live = true;
    engine.mutes(OVERVIEW_LIMIT).then(
      (page) => {
        if (!live) return;
        setMutes(page);
        setFailed(null);
      },
      (failure: unknown) => live && setFailed(codeOf(failure)),
    );
    return () => {
      live = false;
    };
  }, [engine, version]);
  const { items, code: refused } = useMuteItems(engine, mutes?.rows ?? NONE, again);
  const code = refused ?? failed;
  return (
    <>
      {code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="community.mutes.error">
          {error(code).title}
        </p>
      )}
      {mutes === null && code === null && <p data-testid="community.mutes.loading">{t('community.mutes.loading')}</p>}
      {mutes?.rows.length === 0 && <p data-testid="community.mutes.empty">{t('community.mutes.empty')}</p>}
      {mutes !== null && mutes.rows.length > 0 && (
        <Overview
          total={mutes.total}
          bound={MUTES_COUNTED}
          more={mutes.nextBefore !== null}
          limit={OVERVIEW_LIMIT}
          allTo={MUTES_PATH}
          testId="community.mutes"
        >
          <OverviewList<MuteItem>
            items={items}
            getKey={muteKey}
            Row={MuteRow}
            label={t('community.mutes.title')}
            testId="community.mutes.list"
            rowAttributes={() => ({ 'data-testid': 'community.mutes.item' })}
          />
        </Overview>
      )}
    </>
  );
}

export function MutedUsers({ engine }: { readonly engine: Community }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={BUTTON}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="community.mutes.open"
      >
        {t('community.mutes.open')}
      </button>
      {open && (
        // the one dialog pattern with its single closing button
        <Sheet
          title={t('community.mutes.title')}
          testId="community.mutes"
          onClose={() => setOpen(false)}
          dismiss={t('community.close')}
          dismissTestId="community.mutes.close"
        >
          <MutedList engine={engine} />
        </Sheet>
      )}
    </>
  );
}
