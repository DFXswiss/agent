// The mailboxes could not be read: the reason and "Try again", in the section and on its list page.
import { useI18n } from '../../../i18n';
import { BUTTON } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';

export function LoadFailed({ code, onRetry }: { readonly code: string; readonly onRetry: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <p role="alert" data-testid="mailboxes.failed" data-code={code}>
        {t('mailbox.load-failed', { reason: reason(code) })}
      </p>
      <button type="button" className={BUTTON} onClick={onRetry} data-testid="mailboxes.retry">
        {t('mailbox.retry')}
      </button>
    </div>
  );
}
