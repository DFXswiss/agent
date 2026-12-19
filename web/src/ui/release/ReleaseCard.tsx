// The card "Production release" of the pull request pages: the entry of the one-step production release, shown whether
// or not a release pull request is open. Calm (ADR-796): one sentence and one control; the approval keys open in a
// dialog and are read only then (`ApprovalKeys`), so the landing page sends no request for them.
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { Card } from '../calm/Card';
import { useI18n } from '../i18n';
import { Sheet } from '../responsive/Sheet';
import { BUTTON } from '../screens/members/ActionDialog';
import { ApprovalKeys } from './ApprovalKeys';
import '../../core/i18n/lazy/release';

export function ReleaseCard() {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <Card title={t('release.title')} testId="release.card">
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <p className="text-sm text-gray-700">{t('release.intro')}</p>
        <button
          type="button"
          className={`${BUTTON} self-start`}
          aria-haspopup="dialog"
          onClick={() => setOpen(true)}
          data-testid="release.keys.open"
        >
          {t('release.keys.open')}
        </button>
      </div>
      {open &&
        createPortal(
          <Sheet
            title={t('release.keys.title')}
            testId="release.keys.dialog"
            onClose={() => setOpen(false)}
            dismiss={t('release.keys.close')}
            dismissTestId="release.keys.close"
          >
            <ApprovalKeys />
          </Sheet>,
          document.body,
        )}
    </Card>
  );
}
