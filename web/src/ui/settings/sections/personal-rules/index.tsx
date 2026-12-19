// Settings section "Personal rules" (06-web.md section 8.2a, ADR-344, rule E-48): the user's standing instructions for
// every new session of theirs, edited as Markdown in one field. The rules are a credential record of the user
// (`core/credentials/rules.ts`), sealed in the browser under the user's `CK`; the hub stores ciphertext only. "Save"
// stores the text (a new version), "Remove rules" deletes the record. A record that does not open is named with its
// code and never shown; saving new rules replaces it.
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { RULES_MAX_CHARS, isRulesText } from '../../../../core/credentials/records';
import {
  loadPersonalRules,
  type PersonalRules,
  removePersonalRules,
  savePersonalRules,
} from '../../../../core/credentials/rules';
import { requestErrorCode } from '../../../../core/requests/client';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON } from '../credentials/DevicePicker';
import { CARD_BODY, QUIET } from '../../../screens/task/look';
import { SectionHead } from '../../SectionHead';
import { useReason } from '../github/reason';
import '../../../../core/i18n/lazy/credentials';

type Loaded = { readonly kind: 'loading' } | { readonly kind: 'failed'; readonly code: string } | PersonalRules;

type Status =
  'idle' | 'saving' | 'saved' | 'removing' | 'removed' | { readonly action: 'save' | 'remove'; readonly code: string };

export function PersonalRulesSection() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useReason();
  // "nicht prüfbar" with the code; for rules whose author is no writer any more the error catalog's text, which names
  // the repair (ADR-082 §9.14) - removing them would lose what `credentials rotate --force` re-signs
  const unverifiable = (code: string): string =>
    code === 'author_not_writer'
      ? t('credentials.unverifiable.why', { code, why: `${error(code).body} ${error(code).action}` })
      : t('settings.rules.unverifiable', { code });
  const [loaded, setLoaded] = useState<Loaded>({ kind: 'loading' });
  const [text, setText] = useState('');
  const [status, setStatus] = useState<Status>('idle');
  const load = useCallback(
    () =>
      loadPersonalRules(app.tasks).then(
        (found) => {
          setLoaded(found);
          setText(found.status === 'stored' ? found.text : '');
        },
        (error: unknown) => setLoaded({ kind: 'failed', code: requestErrorCode(error) }),
      ),
    [app],
  );
  useEffect(() => {
    void load();
  }, [load]);
  const reload = () => {
    setLoaded({ kind: 'loading' });
    void load();
  };
  if ('kind' in loaded && loaded.kind === 'loading')
    return (
      <>
        <SectionHead id="personal-rules" title={t('settings.rules.title')} />
        <p className={`${CARD_BODY} text-sm text-gray-700`} data-testid="rules.loading">
          {t('settings.rules.loading')}
        </p>
      </>
    );
  if ('kind' in loaded)
    return (
      <div className="flex flex-col">
        <SectionHead id="personal-rules" title={t('settings.rules.title')} />
        <div className={CARD_BODY}>
          <p role="alert" data-testid="rules.load-failed" data-code={loaded.code}>
            {t('settings.rules.load-failed', { reason: reason(loaded.code) })}
          </p>
          <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid="rules.reload">
            {t('settings.rules.retry')}
          </button>
        </div>
      </div>
    );
  const busy = status === 'saving' || status === 'removing';
  const count = [...text].length;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setStatus('saving');
    try {
      const version = await savePersonalRules(app.tasks, text);
      setLoaded({ status: 'stored', text: text.trimEnd(), version });
      setText(text.trimEnd());
      setStatus('saved');
    } catch (error) {
      setStatus({ action: 'save', code: requestErrorCode(error) });
    }
  };
  const remove = async () => {
    setStatus('removing');
    try {
      await removePersonalRules(app.tasks);
      setLoaded({ status: 'none' });
      setText('');
      setStatus('removed');
    } catch (error) {
      setStatus({ action: 'remove', code: requestErrorCode(error) });
    }
  };
  const near = count > RULES_MAX_CHARS * 0.9;
  return (
    // the design's card: "Remove rules" and "Save rules" as the tools of its head, the field below
    <form
      className="flex min-w-0 flex-col"
      onSubmit={(event) => void save(event)}
      data-testid="rules.section"
      data-status={loaded.status}
    >
      <SectionHead id="personal-rules" title={t('settings.rules.title')}>
        {loaded.status !== 'none' && (
          <button
            type="button"
            className={QUIET}
            onClick={() => void remove()}
            disabled={busy}
            data-testid="rules.remove"
          >
            {t('settings.rules.remove')}
          </button>
        )}
        <button
          type="submit"
          className={QUIET}
          disabled={busy || !isRulesText(text.trimEnd())}
          data-testid="rules.save"
        >
          {t('settings.rules.save')}
        </button>
      </SectionHead>
      <div className={CARD_BODY}>
        {loaded.status === 'unverifiable' && (
          <p role="alert" className="text-sm text-red-800" data-testid="rules.unverifiable" data-code={loaded.code}>
            {unverifiable(loaded.code)}
          </p>
        )}
        <div className="flex min-w-0 flex-col gap-2">
          <label htmlFor="personal-rules-input" className="text-xs text-gray-500">
            {t('settings.rules.label')}
          </label>
          <textarea
            id="personal-rules-input"
            className="min-h-48 rounded-[10px] border border-gray-300 bg-white px-4 py-2 font-mono text-sm"
            spellCheck={false}
            value={text}
            onChange={(event) => setText(event.target.value)}
            disabled={busy}
            data-testid="rules.input"
          />
          {/* the count only near the limit (the design shows none) */}
          {near && (
            <span
              className={count > RULES_MAX_CHARS ? 'text-sm text-red-800' : 'font-mono text-xs text-gray-500'}
              aria-live="polite"
              data-testid="rules.count"
            >
              {t('settings.rules.count', { count, max: RULES_MAX_CHARS })}
            </span>
          )}
          {loaded.status === 'stored' && (
            <span className="text-xs text-gray-500" data-testid="rules.version">
              {t('settings.rules.version', { version: loaded.version })}
            </span>
          )}
        </div>
        {status === 'saved' && (
          <p role="status" className="text-sm text-gray-700" data-testid="rules.saved">
            {t('settings.rules.saved')}
          </p>
        )}
        {status === 'removed' && (
          <p role="status" className="text-sm text-gray-700" data-testid="rules.removed">
            {t('settings.rules.removed')}
          </p>
        )}
        {typeof status === 'object' && (
          <p
            role="alert"
            className="text-sm text-red-800"
            data-testid={`rules.${status.action}-failed`}
            data-code={status.code}
          >
            {t(`settings.rules.${status.action}-failed`, { reason: reason(status.code) })}
          </p>
        )}
      </div>
    </form>
  );
}

export const section: SettingsSection = {
  id: 'personal-rules',
  page: 'preferences',
  order: 30,
  titleKey: 'settings.rules.title',
  ownHead: true,
  Component: PersonalRulesSection,
};
