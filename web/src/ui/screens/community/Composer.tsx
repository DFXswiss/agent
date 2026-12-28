// The composer of the community (14-community.md section 6): a textarea, Enter sends, Shift+Enter breaks the line, a
// send button (phones), a character counter near the limit. Before the first own post it shows the display name
// (from `Community.defaultName`, editable, remembered per user in this browser) with the notice that the name is
// visible to all users and that community messages are not confidential; afterwards "You write as …" with a button
// to change the name. A refused post keeps the text; `429` shows the wait time, everything else the error catalog. The
// field, the keys, the counter and the refusals are the shared `TextComposer` (also the composer of a conversation of
// direct messages); the name is this composer's own.
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { codeOf } from '../../../core/community/codes';
import type { Community } from '../../../core/community/engine';
import { cleanName } from '../../../core/crypto/community';
import { type ComposerTexts, TextComposer } from '../../composer/TextComposer';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

const length = (text: string): number => [...text].length;

const TEXTS: ComposerTexts = {
  label: 'community.composer.label',
  placeholder: 'community.composer.placeholder',
};

export function Composer({ engine, firstPost }: { readonly engine: Community; readonly firstPost: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const textChars = useStore((state) => state.community.textChars, app.store);
  const nameChars = useStore((state) => state.community.nameChars, app.store);
  // re-read the offered name when the loaded messages change (the newest own message names it)
  useStore((state) => state.community.messages, app.store);
  const [typedName, setTypedName] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const nameId = useId();
  const name = typedName ?? engine.defaultName();
  const cleanedName = cleanName(name);
  const nameValid = length(cleanedName) >= 1 && length(cleanedName) <= nameChars;
  const showName = firstPost || editing || !nameValid;

  const send = async (text: string) => {
    await engine.post(cleanedName, text);
    setTypedName(null);
    setEditing(false);
  };

  return (
    <TextComposer
      onSend={send}
      limit={textChars}
      codeOf={codeOf}
      texts={TEXTS}
      ready={nameValid}
      testId="community.composer"
    >
      {showName ? (
        // the name and the safety notice as one quiet line (the DFX Work design): the name field, the notice and its link
        // to security beside it, wrapping on a narrow screen
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2" data-testid="community.notice">
          <label className="flex min-w-0 items-center gap-2">
            <span className="whitespace-nowrap text-xs text-gray-500">{t('community.name.label')}</span>
            <input
              id={nameId}
              className="min-h-11 w-56 min-w-0 rounded-[10px] border border-gray-300 bg-white px-4 text-sm md:min-h-9"
              value={name}
              maxLength={nameChars * 2}
              autoComplete="name"
              onChange={(event) => setTypedName(event.target.value)}
              aria-invalid={!nameValid}
              data-testid="community.name"
            />
          </label>
          <p className="min-w-0 flex-1 basis-80 text-xs text-gray-500">
            <span data-testid="community.notice.text">{t('community.name.notice')}</span>{' '}
            <Link
              className="font-medium text-blue-800 hover:underline"
              to="/security"
              data-testid="community.notice.security"
            >
              {t('community.name.more')}
            </Link>
          </p>
          {!nameValid && (
            <p className="basis-full text-sm text-red-800" data-testid="community.name.missing">
              {t('community.name.missing')}
            </p>
          )}
        </div>
      ) : (
        <p className="flex flex-wrap items-center gap-x-2 text-sm text-gray-600" data-testid="community.name.as">
          <span>{t('community.name.as', { name: cleanedName })}</span>
          <button
            type="button"
            className="min-h-11 font-medium text-gray-600 hover:text-gray-900 hover:underline md:min-h-8"
            onClick={() => setEditing(true)}
            data-testid="community.name.change"
          >
            {t('community.name.change')}
          </button>
        </p>
      )}
    </TextComposer>
  );
}
