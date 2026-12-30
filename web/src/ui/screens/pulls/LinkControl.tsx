// "Link a pull request": the one control that opens the form in a dialog (C11: a control, not a standing form), on the
// list of the open pull requests linked to a workgroup's tasks (`PullsHubLists.tsx`) and, while the hub has the feature
// `pulls_one_page` off, on the landing page of a workgroup (`PullsScreen.tsx`).
import '../../../core/i18n/lazy/pulls';
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '../../i18n';
import { LinkForm } from '../../pulls/LinkForm';
import { Sheet } from '../../responsive/Sheet';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import type { PullsScope } from './parts';

export function LinkControl({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={PRIMARY}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="pulls.link.open"
      >
        {t('pulls.link.title')}
      </button>
      {open &&
        createPortal(
          <Sheet title={t('pulls.link.title')} testId="pulls.link.sheet" onClose={() => setOpen(false)}>
            <LinkForm org={scope.org} wg={scope.wg} framed={false} />
            <button
              type="button"
              className={`${BUTTON} self-start`}
              onClick={() => setOpen(false)}
              data-testid="pulls.link.close"
            >
              {t('pulls.link.close')}
            </button>
          </Sheet>,
          document.body,
        )}
    </>
  );
}
