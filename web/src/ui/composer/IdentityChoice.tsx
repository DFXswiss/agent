// The GitHub identity of a task (ADR-078 section 3, ADR-113, ADR-628): "Automatic" (the workgroup's or organization's
// default when it is enabled for the workgroup, else the task owner's primary account where the owner released it to
// the workgroup (ADR-636), else the operator's) or one of
// the identities the task may choose, as the hub lists them for the workgroup (`choices`, E-58) – the viewer's own
// accounts and the company accounts of the organization enabled for the workgroup. `ownerId` is the task's owner
// (absent: a new task, whose creator is its owner); for a task of another owner the hub's `usable_others` apply, which
// hold no own account of the viewer (ADR-628), so a writer of another person's task never sees one the hub would refuse. Shown only when there is
// a choice, or with `always` (a task with a stored choice, which stays listed as the current value when it is not
// offered, so a writer can keep or clear it). In a private organization only the owner's own accounts are offered and
// the (i) beside the label says that GitHub actions always use the task owner's released own account. With a company
// account chosen the same (i) says that the company account commits and opens the pull request. Who is named as co-author
// stands in the open below the choice: the person who gave the instruction (when that person has an own GitHub account),
// for text typed into the task's window the task owner (ADR-636).
import { useId } from 'react';
import { usableIdentities } from '../../core/github/identities';
import { Info, InfoRow } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useIdentities, useIdentityText } from '../settings/sections/github/identities';
import { useOrgView } from '../screens/tasks/hooks';
import '../../core/i18n/lazy/identities';

export const AUTOMATIC = '';

/** The identities a task of `org`/`wg` owned by `ownerId` may choose (absent: a new task of the viewer). */
function useUsableIdentities(org: string, wg: string, ownerId?: string) {
  const { app } = useAppEnv();
  const viewer = useStore((state) => state.me.userId, app.store);
  const { state: log } = useOrgView(org);
  const { state } = useIdentities();
  // the hub names what the workgroup may use; an organization whose log is not verified yet offers nothing but the
  // own accounts
  const isPrivate = log === null || log.private;
  // a task of another owner takes the hub's list for such tasks (`usable_others`: no own account of the viewer)
  const others = ownerId !== undefined && ownerId !== viewer;
  return usableIdentities(state.identities, state.choices, { wg, private: isPrivate, others });
}

export function IdentityChoice({
  org,
  wg,
  orgName,
  value,
  onChange,
  disabled = false,
  testId,
  ownerId,
  always = false,
}: {
  readonly org: string;
  readonly wg: string;
  readonly orgName: string | null;
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled?: boolean;
  readonly testId: string;
  readonly ownerId?: string;
  /** Show the choice also without a usable identity, so a stored choice can be cleared. */
  readonly always?: boolean;
}) {
  const { t } = useI18n();
  const id = useId();
  const { state: log } = useOrgView(org);
  const { state } = useIdentities();
  const text = useIdentityText(orgName);
  const usable = useUsableIdentities(org, wg, ownerId);
  if (usable.length === 0 && !always) return null;
  const company = usable.some((item) => item.id === value && item.status === 'company');
  // a stored choice that is not offered (the owner's own account seen by another writer, or an account the task may
  // no longer use) stays visible as the current value until a writer picks another one
  const stored = value !== AUTOMATIC && !usable.some((item) => item.id === value);
  const known = stored ? state.identities.find((item) => item.id === value) : undefined;
  const isPrivate = log !== null && log.private;
  return (
    <div className="flex flex-col gap-1">
      <InfoRow
        info={
          (isPrivate || company) && (
            <Info topic={t('identities.task.label')} testId={`${testId}.info`}>
              {isPrivate && t('identities.task.private')}
              {company && t('identities.task.company.about')}
            </Info>
          )
        }
      >
        <label htmlFor={id} className="text-sm">
          {t('identities.task.label')}
        </label>
      </InfoRow>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-400 px-4"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        data-testid={testId}
      >
        <option value={AUTOMATIC}>{t('identities.task.automatic')}</option>
        {stored && <option value={value}>{known === undefined ? t('identities.other') : text(known)}</option>}
        {usable.map((item) => (
          <option key={item.id} value={item.id}>
            {text(item)}
          </option>
        ))}
      </select>
      {/* whose name the choice shows at GitHub is a consent: it stays in the open (C15) */}
      {company && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.co-author`}>
          {t('identities.task.co-author')}
        </p>
      )}
    </div>
  );
}
