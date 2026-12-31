// Header item "Credit" (12-billing.md section 9, ADR-062 section 7): the active organization's balance, in red with
// "Credit used up" when it is exhausted; a link to the page "Credit and usage" of the organization (ADR-642: the
// figure is the label of the link, the page shows the credit). Read when the organization changes
// and every `REFRESH_MS`; hidden while billing is inactive or the hub has no billing (an older release).
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd, loadOrgBilling, type OrgBilling } from '../../../core/billing/billing';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../context';
import { ShellIcon } from '../icons';

export const REFRESH_MS = 60_000;

export function CreditBadge() {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const [billing, setBilling] = useState<OrgBilling | null>(null);
  useEffect(() => {
    if (org === null) return undefined;
    let live = true;
    const read = () => {
      // the figures alone: one row of each list is the least the hub answers
      loadOrgBilling(app.tasks, org, 1).then(
        (found) => live && setBilling(found),
        () => live && setBilling(null),
      );
    };
    read();
    const timer = setInterval(read, REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, org]);
  if (org === null || billing === null || !billing.active) return null;
  const label = billing.exhausted
    ? t('billing.exhausted.header')
    : t('billing.balance.header', { amount: formatUsd(billing.balanceMicroUsd, locale) });
  return (
    <Link
      to={`/o/${encodeURIComponent(org)}/billing`}
      // from `sm` as wide as its words; below `lg` the grid column lets a bar without room cut them, down to a touch
      // target, from `lg` the search gives up the width instead (`HeaderWork.tsx`)
      className={`flex h-11 w-11 min-w-11 items-center justify-center px-2 py-2 sm:w-auto sm:max-w-40 sm:max-lg:grid sm:max-lg:grid-cols-[minmax(0,max-content)] lg:shrink-0 ${
        billing.exhausted ? 'font-semibold text-red-700' : ''
      }`}
      aria-label={label}
      data-testid="credit.badge"
      data-exhausted={billing.exhausted ? 'yes' : 'no'}
    >
      <ShellIcon id="ai" className="h-5 w-5 sm:hidden" />
      <span className="hidden min-w-0 truncate sm:inline">{label}</span>
    </Link>
  );
}

export const headerItem = { id: 'credit', order: 15, Component: CreditBadge };
