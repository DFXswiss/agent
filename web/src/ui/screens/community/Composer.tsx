// The composer of the community (14-community.md section 6): a textarea, Enter sends, Shift+Enter breaks the line, a
// send button (phones), a character counter near the limit. Before the first own post it shows the display name
// (from `Community.defaultName`, editable, remembered per user in this browser) with the notice that the name is
// visible to all users and that community messages are not confidential; afterwards "You write as …" with a button
// to change the name. A refused post keeps the text; `429` shows the wait time, everything else the error catalog. The
// field, the keys, the counter and the refusals are the shared `TextComposer` (also the composer of a conversation of
// direct messages); the name is this composer's own.
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { type Community, codeOf } from '../../../core/community/engine';
import { cleanName } from '../../../core/crypto/community';
import { type ComposerTexts, TextComposer } from '../../composer/TextComposer';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

const length = (text: string): number => [...text].length;

const TEXTS: ComposerTexts = {
  label: 'community.composer.label',
  placeholder: 'community.composer.placeholder',
  send: 'community.composer.send',
  offline: 'community.composer.offline',
  hint: 'community.composer.hint',
  left: 'community.composer.left',
  over: 'community.composer.over',
  rate: 'community.rate',
  rateShort: 'community.rate.short',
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
        <div
          className="flex flex-col gap-2 rounded border border-amber-300 bg-amber-50 p-3"
          data-testid="community.notice"
        >
          <p data-testid="community.notice.text">{t('community.name.notice')}</p>
          <Link className="self-start text-sm underline" to="/security" data-testid="community.notice.security">
            {t('community.name.more')}
          </Link>
          <label htmlFor={nameId} className="font-medium">
            {t('community.name.label')}
          </label>
          <input
            id={nameId}
            className="min-h-11 rounded border border-gray-400 bg-white px-3"
            value={name}
            maxLength={nameChars * 2}
            autoComplete="name"
            onChange={(event) => setTypedName(event.target.value)}
            aria-invalid={!nameValid}
            data-testid="community.name"
          />
          {!nameValid && (
            <p className="text-sm text-red-800" data-testid="community.name.missing">
              {t('community.name.missing')}
            </p>
          )}
        </div>
      ) : (
        <p className="flex flex-wrap items-center gap-x-2 text-sm text-gray-700" data-testid="community.name.as">
          <span>{t('community.name.as', { name: cleanedName })}</span>
          <button
            type="button"
            className="min-h-11 underline"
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
