// The menu of a community message (14-community.md section 6): exactly the actions the hub named for the reader on
// this message (`actions`: the author's own "Delete", a moderator's "Remove" and "Mute author"), each confirmed in the
// sheet before it runs; no menu without actions. Failures are shown through the error catalog; a mute ends with a
// notice on the screen.
import { useState } from 'react';
import { codeOf } from '../../../core/community/codes';
import type { Community } from '../../../core/community/engine';
import type { CommunityMessage, MessageAction } from '../../../core/store/slices/community';
import { useI18n } from '../../i18n';
import { DialogActions, Sheet } from '../../responsive/Sheet';

export function MessageActions({
  message,
  name,
  engine,
  onNotice,
}: {
  readonly message: CommunityMessage;
  readonly name: string;
  readonly engine: Community;
  readonly onNotice: (text: string) => void;
}) {
  const { t, error } = useI18n();
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState<MessageAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const { actions } = message;
  if (actions.length === 0) return null;
  const close = () => {
    setOpen(false);
    setChosen(null);
    setCode(null);
  };
  const run = async (action: MessageAction) => {
    setBusy(true);
    setCode(null);
    try {
      if (action === 'mute') {
        await engine.setMuted(message.author, true);
        onNotice(t('community.mute.done', { name }));
      } else {
        await engine.remove(message.id);
      }
      close();
    } catch (failure) {
      setCode(codeOf(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button
        type="button"
        className="ml-auto inline-flex h-11 w-11 items-center justify-center rounded text-gray-600 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:h-8 md:w-8"
        aria-haspopup="dialog"
        aria-label={t('community.menu', { name })}
        onClick={() => setOpen(true)}
        data-testid="community.message.menu"
      >
        {/* the design's row menu: three dots, 16 px, no frame */}
        <svg viewBox="0 0 16 16" className="h-4 w-4" aria-hidden="true" focusable="false">
          <circle cx="8" cy="3.25" r="1.15" fill="currentColor" />
          <circle cx="8" cy="8" r="1.15" fill="currentColor" />
          <circle cx="8" cy="12.75" r="1.15" fill="currentColor" />
        </svg>
      </button>
      {open && (
        <Sheet title={t('community.menu.title')} testId="community.actions" busy={busy} onClose={close}>
          {chosen === null ? (
            <div className="flex flex-col gap-2">
              {actions.map((action) => (
                <button
                  key={action}
                  type="button"
                  className="min-h-11 rounded border border-gray-300 px-4 text-left"
                  onClick={() => setChosen(action)}
                  data-testid={`community.actions.${action}`}
                >
                  {t(`community.${action}`)}
                </button>
              ))}
            </div>
          ) : (
            <p data-testid="community.actions.question">{t(`community.${chosen}.confirm`, { name })}</p>
          )}
          {code !== null && (
            <p role="alert" className="text-sm text-red-800" data-testid="community.actions.error">
              {error(code).title}
            </p>
          )}
          <DialogActions>
            <button
              type="button"
              className="min-h-11 rounded border border-gray-300 px-4 font-medium"
              disabled={busy}
              onClick={close}
              data-testid="community.actions.cancel"
            >
              {t('community.cancel')}
            </button>
            {chosen !== null && (
              <button
                type="button"
                className="min-h-11 rounded bg-red-700 px-4 font-semibold text-white disabled:opacity-50"
                disabled={busy}
                onClick={() => void run(chosen)}
                data-testid="community.actions.confirm"
              >
                {t(`community.${chosen}.yes`)}
              </button>
            )}
          </DialogActions>
        </Sheet>
      )}
    </>
  );
}
