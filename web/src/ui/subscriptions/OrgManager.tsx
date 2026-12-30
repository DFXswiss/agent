// The subscriptions of an organization of both providers on "Manage subscriptions" (ADR-1892, ADR-1882 as amended
// on 2026-12-25; the twin of `agent-platform subscriptions org` with `add`, `login`, `rename`, `note`, `logout`,
// `remove` and `transfer`): one list of the first ones in the hub's order, what waits for a person first - as many as
// the own list leaves room for (`rows`), so the page stays a calm one, and never more than ten read -, whatever their
// provider, each the same row and
// actions as an own subscription (`SubscriptionCard`), "Add a subscription" for either provider and "Show all {n}" to
// the full list. Shown only to an active admin of an organization while the hub has `org_subscriptions` on
// (`useAdminOrgs`); with several organizations one is chosen first, in a line that opens on request, and only that one
// is read.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { OpenForms } from '../../core/credentials/subscriptions';
import { nextInOrder } from '../../core/subscriptions/order';
import { loadOrgManaged, type OrgManaged } from '../../core/subscriptions/orgmanage';
import type { Reading } from '../../core/subscriptions/ownmanage';
import { CopyButton } from '../calm/CopyButton';
import { Disclosure } from '../calm/Disclosure';
import { COPIED_MS } from '../calm/NameWithId';
import { Overview, OverviewList } from '../calm/Overview';
import { useI18n } from '../i18n';
import { PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { AddOrgSubscription } from './AddOrgSubscription';
import {
  AddedNote,
  compactRow,
  type Loaded,
  LoadState,
  managedKey,
  ManagedRow,
  MoreLine,
  useAdded,
  useLoaded,
  useOpenForms,
  useShortList,
} from './managed';
import { useAdminOrgs } from './orgNames';
import { OrgPicker } from './OrgPicker';
import { OrgName } from './UseEditor';
import { useListReload } from './writes';
import '../../core/i18n/lazy/calm';
import '../../core/i18n/lazy/subscription-login';

/** The organization's subscriptions, or with `first` the first ones and those with an open form (`open`), read when
 *  shown, on `reload`, after a write (`useListReload`) and after every move (`round`). */
export function useOrgManaged(
  org: string,
  first: boolean,
  round = 0,
  open?: OpenForms,
): { readonly state: Loaded<OrgManaged>; readonly reload: () => void } {
  const { app } = useAppEnv();
  const load = useCallback(
    (reading: Reading<OrgManaged>) =>
      loadOrgManaged(app.tasks, org, first, { ...reading, readAt: nextInOrder() }, open),
    [app, org, first, open],
  );
  const { state, reload } = useLoaded(load);
  const owners = useMemo(() => [org], [org]);
  useListReload(owners, reload);
  const read = useRef(round);
  useEffect(() => {
    if (read.current === round) return;
    read.current = round;
    reload();
  }, [round, reload]);
  return { state, reload };
}

/** The key of the organization waits for a rotation: in words what an admin does; the command (with the organization's
 *  ID) only behind its copy control (calm rule C9), as "My subscriptions" says it. */
function RotationDue({ org }: { readonly org: string }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm text-gray-700" data-testid="orgmanage.rotation">
      <span>{t('subscription-login.org.rotation-due')}</span>
      <CopyButton
        text={`agent-platform subscriptions org-rotate --org ${org}`}
        label={t('subscription-login.org.rotation-copy')}
        status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
        resetMs={COPIED_MS}
        testId="orgmanage.rotation.copy"
      />
    </div>
  );
}

function OrgList({
  org,
  allTo,
  room,
  round,
  onMoved,
}: {
  readonly org: string;
  readonly allTo: string;
  /** The most rows the list shows here, but never fewer than have an open form. */
  readonly room: number;
  readonly round: number;
  readonly onMoved: () => void;
}) {
  const { t } = useI18n();
  const forms = useOpenForms();
  const { state, reload } = useOrgManaged(org, true, round, forms.now);
  const [adding, setAdding] = useState(false);
  const { found } = state;
  const { waiting, expect } = useAdded(state, found?.items ?? null, found?.numbers?.unlisted ?? null, reload);
  const { count, shown, limit } = useShortList(found?.items, forms, room, reload, onMoved);
  // the hub's numbers of all; none of a list that is being read or could not be read, as for the own one
  const whole = state.kind === 'ready';
  const total = found?.numbers?.total ?? null;
  const asking = whole ? (found?.numbers?.waiting ?? null) : null;
  const more = total !== null && total > limit;
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="orgmanage.org" data-org={org}>
      {/* once the list was read; an adding never relies on it, so it is there beside a failed read, too */}
      {found !== null && !adding && (
        <button
          type="button"
          className={`${PRIMARY} self-start`}
          onClick={() => setAdding(true)}
          data-testid="orgmanage.add"
        >
          {t('subscription-login.add')}
        </button>
      )}
      {found !== null && adding && (
        <AddOrgSubscription
          org={org}
          onAdded={(ids) => {
            setAdding(false);
            expect(ids);
          }}
          onClose={() => setAdding(false)}
        />
      )}
      {found !== null && found.rotationDue && <RotationDue org={org} />}
      <AddedNote waiting={waiting} testId="orgmanage" />
      {/* a card kept for its open form is read by its ID, and that read can fail alone; while the list is read again the
          failure of the read before is over */}
      <LoadState state={state} reload={reload} testId="orgmanage" part={whole ? found : null} rows={count} />
      {whole && count === 0 && !more && waiting.length === 0 && (
        <p data-testid="orgmanage.empty">{t('subscription-login.org.empty')}</p>
      )}
      {(count > 0 || more) && (
        <Overview total={whole ? total : null} more={more} limit={limit} allTo={allTo} testId="orgmanage.overview">
          {limit > 0 && count > 0 && (
            <OverviewList
              items={shown}
              getKey={managedKey}
              Row={ManagedRow}
              label={t('subscription-login.org.list')}
              rowAttributes={compactRow}
              testId="orgmanage.list"
            />
          )}
          {more && <MoreLine waiting={asking} testId="orgmanage.order" />}
        </Overview>
      )}
    </div>
  );
}

export function OrgManager({
  allTo,
  rows,
  round,
  onMoved,
}: {
  /** The address of the full list of an organization. */
  readonly allTo: (org: string) => string;
  /** The most rows the list shows here: none leaves "Add a subscription" and the way to the full list, and a card with
   *  an open form. */
  readonly rows: number;
  /** Raised after a move of an own subscription: the list is read again. */
  readonly round: number;
  readonly onMoved: () => void;
}) {
  const { t } = useI18n();
  const orgs = useAdminOrgs();
  const [chosen, setChosen] = useState<string | null>(null);
  const choose = useCallback((org: string) => setChosen(org), []);
  if (orgs.length === 0) return null;
  const only = orgs.length === 1 ? orgs[0]! : null;
  const org = only ?? (chosen !== null && orgs.includes(chosen) ? chosen : null);
  return (
    <section className="flex min-w-0 flex-col gap-4 border-t border-gray-200 pt-4" data-testid="orgmanage">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4">
        <h3 className="font-semibold">
          {t('subscription-login.org.manage')}
          {org !== null && (
            <>
              {' – '}
              <OrgName org={org} />
            </>
          )}
        </h3>
        {/* one line however many there are; it stays open after a choice, so the arrow keys go on */}
        {only === null && (
          <Disclosure summary={t('subscription-login.org.choose')} inline testId="orgmanage.choose">
            <OrgPicker
              orgs={orgs}
              value={org}
              onChange={choose}
              legend={t('subscription-login.org.pick')}
              testId="orgmanage.pick"
            />
          </Disclosure>
        )}
      </div>
      {/* another organization is another list: nothing of the one shown before stays */}
      {org !== null && <OrgList key={org} org={org} allTo={allTo(org)} room={rows} round={round} onMoved={onMoved} />}
    </section>
  );
}
