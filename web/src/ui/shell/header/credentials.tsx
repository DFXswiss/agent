// Toasts of the credential re-wrap job (06-web.md section 11 job 5): the automatic renewal runs silently (ADR-058
// section 4); only when it is blocked by records the browser cannot open does one plain sentence in a polite live region
// name them (the user deletes or replaces them in /settings). Each toast closes by itself after `TOAST_MS` or with its
// button. The toasts use the header's notice row below the action bar (06-web.md §12.1), like the bell's toasts.
import { useEffect } from 'react';
import { type CredentialRotationNotice, dismissCredentialRotation } from '../../../core/store/slices/credentials';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../context';
import { HeaderNotice } from './joined';

export const TOAST_MS = 10_000;

function Toast({ notice }: { readonly notice: CredentialRotationNotice }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { result } = notice;
  useEffect(() => {
    const timer = setTimeout(() => dismissCredentialRotation(app.store, notice.id), TOAST_MS);
    return () => clearTimeout(timer);
  }, [app, notice.id]);
  return (
    <li
      className="flex max-w-full items-center gap-3 rounded bg-gray-900 px-4 py-2 text-white shadow"
      data-testid="credential-rotation.item"
    >
      <span data-status={result.status}>
        {t('credentials-shell.rotation.blocked', {
          kinds: result.kinds.map((kind) => t(`credentials-shell.kind.${kind}`)).join(', '),
        })}
      </span>
      <button
        type="button"
        className="min-h-11 min-w-11 underline"
        onClick={() => dismissCredentialRotation(app.store, notice.id)}
        aria-label={t('credentials-shell.rotation.close')}
        data-testid="credential-rotation.close"
      >
        ×
      </button>
    </li>
  );
}

export function CredentialRotationToasts() {
  const { app } = useAppEnv();
  const notices = useStore((state) => state.credentials.notices, app.store);
  return (
    <HeaderNotice>
      <ul aria-live="polite" className="flex w-full flex-col gap-2 empty:hidden" data-testid="credential-rotation">
        {notices.map((notice) => (
          <Toast key={notice.id} notice={notice} />
        ))}
      </ul>
    </HeaderNotice>
  );
}

export const headerItem = { id: 'credentials', order: 91, Component: CredentialRotationToasts };
