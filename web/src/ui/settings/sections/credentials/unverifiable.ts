// The text of a credential record that does not verify (06-web.md section 8.2), the same wherever the record is shown
// (the stored credentials, the section "Telegram"): "nicht prüfbar" with the code; for a record whose author is no
// writer any more the error catalog's text, which names the repair (ADR-082 §9.14) - deleting or replacing it would
// lose what `credentials rotate --force` re-signs -, for every other code the caller's `fallback`.
import { useI18n } from '../../../i18n';
import '../../../../core/i18n/lazy/credentials';

export function useUnverifiable(): (code: string, fallback: string) => string {
  const { t, error } = useI18n();
  return (code, fallback) =>
    t('credentials.unverifiable.why', {
      code,
      why: code === 'author_not_writer' ? `${error(code).body} ${error(code).action}` : fallback,
    });
}
