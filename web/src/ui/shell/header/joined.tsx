// Confirmation after joining an organization from an invitation (KOR-36): a status row across the header, "You are now
// a member of <org>", shown while the user works in that org until closed. The invitation screen sets it
// (`noteJoined`) right before it opens the org.
import { createContext, type ReactNode, useContext } from 'react';
import { createPortal } from 'react-dom';
import { dismissJoined } from '../../../core/store/slices/joined';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../context';

export const HeaderNoticeSlot = createContext<HTMLElement | null | undefined>(undefined);

/** A notice uses the header's row when present and stays in place in an isolated component render. */
export function HeaderNotice({ children }: { readonly children: ReactNode }) {
  const slot = useContext(HeaderNoticeSlot);
  if (slot === undefined) return children;
  return slot === null ? null : createPortal(children, slot);
}

export function JoinedNotice() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const notice = useStore((state) => state.joined.notice, app.store);
  const active = useStore((state) => state.session.activeOrg, app.store);
  if (notice === null || notice.org !== active) return null;
  return (
    <HeaderNotice>
      <div
        role="status"
        className="flex w-full items-center gap-3 bg-green-50 px-3 py-2 text-green-900"
        data-testid="shell.joined"
        data-org={notice.org}
      >
        <span className="mr-auto">
          {t('invite-org.joined', { org: notice.orgName || t('invite-org.org-unnamed') })}
        </span>
        <button
          type="button"
          className="min-h-11 min-w-11 underline"
          onClick={() => dismissJoined(app.store)}
          aria-label={t('invite-org.joined.close')}
          data-testid="shell.joined.close"
        >
          ×
        </button>
      </div>
    </HeaderNotice>
  );
}

export const headerItem = { id: 'joined', order: 5, Component: JoinedNotice };
