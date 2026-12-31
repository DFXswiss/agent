// Org switcher (06-web.md section 7.5): a header control listing every org of `GET /v1/me` with its decrypted name
// (`org.profile`, verified); choosing one navigates to `/o/:org`, which makes it the active org and reconnects the live
// channel with the new `org` parameter (`AppSession.activate`). "Create organization" is available to every user: a
// non-private genesis with a new default workgroup (`prepareOrg`, `POST /v1/orgs`); such an org cannot use platform
// devices until the operator grants platform access (ADR-026), which the dialog says. Private organizations are only
// created from a platform invitation.
import { type ComponentType, type ReactNode, Suspense, useCallback, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { orgEntry } from '../../../core/store/slices/orgs';
import { useLeave } from '../../hooks/useLeave';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import { Sheet } from '../../responsive/Sheet';
import { noneChosen, Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { useDirectory } from '../../screens/tasks/hooks';
import { useOrgNames } from '../../subscriptions/orgNames';
import { useAppEnv } from '../context';
// the header items load with the first signed-in screen, in the chunk of the screens (`../HeaderSignedIn.tsx`), which
// holds the dialog as well: a static import (a dialog passed in, as in tests, may still be loaded lazily)
import CreateOrgDialog from '../CreateOrgDialog';

export interface CreateOrgDialogProps {
  readonly onClose: () => void;
}

function CreateDialogState({ children, onClose }: { readonly children: ReactNode; readonly onClose: () => void }) {
  const { t } = useI18n();
  return (
    <Sheet title={t('orgs.create.title')} testId="org-switcher.create.chunk" onClose={onClose}>
      {children}
      <button
        type="button"
        className="min-h-11 rounded border border-gray-300 px-4"
        onClick={onClose}
        data-testid="org-switcher.create.chunk.cancel"
      >
        {t('orgs.create.cancel')}
      </button>
    </Sheet>
  );
}

function CreateDialogLoading({ onClose }: CreateOrgDialogProps) {
  const { t } = useI18n();
  return (
    <CreateDialogState onClose={onClose}>
      <p role="status" aria-busy="true" data-testid="org-switcher.create.loading">
        {t('app.loading')}
      </p>
    </CreateDialogState>
  );
}

function CreateDialogUnavailable({ onClose }: CreateOrgDialogProps) {
  const { t } = useI18n();
  return (
    <CreateDialogState onClose={onClose}>
      <p role="alert" data-testid="org-switcher.create.unavailable">
        {t('orgs.create.title')}: {t('app.screen-unavailable.title')}
      </p>
    </CreateDialogState>
  );
}

interface OrgItem {
  readonly org: string;
  readonly name: string;
  readonly own: boolean;
  readonly active: boolean;
  readonly onChoose: () => void;
}

const itemKey = (item: OrgItem): string => item.org;
const itemText = (item: OrgItem): string => item.name;

/** The organizations as entries of the menu, each by its name. */
function useOrgItems(orgs: ReturnType<typeof meOrgs>, active: string | null, onChoose: () => void): OrgItem[] {
  const { t } = useI18n();
  const names = new Map(useOrgNames(orgs.map((org) => org.org_id)));
  return orgs.map((org) => ({
    org: org.org_id,
    name: names.get(org.org_id) || t('orgs.unnamed'),
    own: org.private,
    active: org.org_id === active,
    onChoose,
  }));
}

function OrgRow({ item }: RowProps<OrgItem>) {
  const { t } = useI18n();
  return (
    <Link
      className="flex min-h-11 items-center rounded px-4 text-sm font-medium text-gray-900 hover:bg-gray-100 aria-[current=true]:text-blue-800"
      to={`/o/${encodeURIComponent(item.org)}`}
      aria-current={item.active}
      onClick={item.onChoose}
      data-testid="org-switcher.item"
      data-org={item.org}
    >
      {item.name}
      {item.own && <span className="ml-2 text-sm text-gray-600">{t('orgs.private')}</span>}
    </Link>
  );
}

export function OrgSwitcher({
  createDialog: Dialog = CreateOrgDialog,
}: {
  readonly createDialog?: ComponentType<CreateOrgDialogProps>;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  const active = useStore((state) => state.session.activeOrg, app.store);
  const [creating, setCreating] = useState(false);
  const [openKey, setOpenKey] = useState(0);
  const orgs = meOrgs(profile);
  const activeVerified = useStore((state) => active !== null && orgEntry(state.orgs, active).log !== null, app.store);
  const activeDirectory = useDirectory(active ?? '', activeVerified);
  const activeName = active === null ? t('orgs.switcher.label') : (activeDirectory.orgName ?? t('orgs.unnamed'));
  const activeLabel = active === null ? activeName : `${t('orgs.switcher.label')}: ${activeName}`;
  const close = () => setOpenKey((key) => key + 1);
  const items = useOrgItems(orgs, active, close);
  const root = useRef<HTMLDetailsElement>(null);
  const leave = useCallback(() => {
    root.current!.open = false;
  }, []);
  useLeave(root, leave);
  return (
    <>
      <details ref={root} key={openKey} className="relative min-w-0" data-testid="org-switcher">
        {/* the design's organization switch: the ghost button with the organization's name at the header's left - the
            surface with a 1 px line, radius 8, 14 px medium, 16 px at the sides; 36 px high from `md`, 44 px below */}
        <summary
          className="flex h-11 min-w-0 max-w-[12rem] cursor-pointer list-none items-center rounded border border-gray-200 bg-theme-ghost-surface px-4 text-sm font-medium text-gray-900 hover:border-gray-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 sm:max-w-[16rem] md:h-9 [&::-webkit-details-marker]:hidden"
          data-testid="org-switcher.current"
          aria-label={activeLabel}
        >
          <span className="min-w-0 truncate">{activeName}</span>
        </summary>
        {/* the design's menu: radius 12, a 1 px line and no shadow, entries of 44 px */}
        <div className="absolute left-0 top-full z-40 mt-2 flex w-64 max-w-[calc(100vw-2rem)] flex-col rounded-lg border border-gray-200 bg-white p-2">
          <Picker
            items={items}
            getKey={itemKey}
            text={itemText}
            Row={OrgRow}
            testId="org-switcher"
            label={t('lists.picker.orgs')}
            chosen={noneChosen}
            list={t('orgs.switcher.label')}
          />
          <button
            type="button"
            className="flex min-h-11 items-center rounded px-4 text-left text-sm font-medium text-gray-900 hover:bg-gray-100"
            onClick={() => {
              close();
              setCreating(true);
            }}
            data-testid="org-switcher.create.open"
          >
            {t('orgs.create.open')}
          </button>
        </div>
      </details>
      {creating && (
        <ChunkBoundary fallback={<CreateDialogUnavailable onClose={() => setCreating(false)} />}>
          <Suspense fallback={<CreateDialogLoading onClose={() => setCreating(false)} />}>
            <Dialog onClose={() => setCreating(false)} />
          </Suspense>
        </ChunkBoundary>
      )}
    </>
  );
}

export const headerItem = { id: 'org-switcher', order: 10, Component: OrgSwitcher };
