// The GitHub identity of a new task (ADR-078 section 3, ADR-113): "Automatic" (the workgroup's or organization's
// default when it is enabled for the workgroup, else the user's primary account, else the operator's) or one of the
// identities the task may choose – the user's own accounts and the company accounts of the organization enabled for
// the workgroup. Shown only when there is a choice. In a private organization only the own accounts are offered and a
// line says that GitHub actions always use the person's own account. With a company account chosen a line says what
// that means: the company account commits and opens the pull request, the person is named as co-author (when the
// person has an own GitHub account). On an existing task (`owner`) the own accounts offered are the task owner's: a
// task acts with its owner's records (KONZEPT E-59, ADR-636), so another writer sees "Automatic" and the company
// accounts only.
import { useId } from 'react';
import { usableIdentities } from '../../core/github/identities';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useIdentities, useIdentityText } from '../settings/sections/github/identities';
import { useOrgView } from '../screens/tasks/hooks';
import '../../core/i18n/lazy/identities';

export const AUTOMATIC = '';

export function IdentityChoice({
  org,
  wg,
  orgName,
  value,
  onChange,
  disabled = false,
  testId,
  owner,
}: {
  readonly org: string;
  readonly wg: string;
  readonly orgName: string | null;
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled?: boolean;
  readonly testId: string;
  /** The owner of an existing task; a new task is the user's own. */
  readonly owner?: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const me = useStore((state) => state.me.userId, app.store);
  const userId = owner ?? me;
  const { state: log } = useOrgView(org);
  const { state } = useIdentities();
  const text = useIdentityText(orgName);
  // an organization whose log is not verified yet offers nothing but the own accounts, and says nothing about being
  // private until the log is known
  const isPrivate = log === null || log.private;
  const usable = usableIdentities(state.identities, state.enablement, userId, { org, wg, private: isPrivate });
  // a chosen identity the task may no longer use (a company account no longer enabled, another writer's view of the
  // owner's account) stays shown, so the way back to "Automatic" is always there
  const stale = value !== AUTOMATIC && !usable.some((item) => item.id === value);
  if (usable.length === 0 && !stale) return null;
  const company = usable.some((item) => item.id === value && item.status === 'company');
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm">
        {t('identities.task.label')}
      </label>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-400 px-3"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        data-testid={testId}
      >
        <option value={AUTOMATIC}>{t('identities.task.automatic')}</option>
        {stale && (
          <option value={value} disabled>
            {t('identities.other')}
          </option>
        )}
        {usable.map((item) => (
          <option key={item.id} value={item.id}>
            {text(item)}
          </option>
        ))}
      </select>
      {log !== null && log.private && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.private`}>
          {t('identities.task.private')}
        </p>
      )}
      {company && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.company`}>
          {t('identities.task.company')}
        </p>
      )}
    </div>
  );
}
