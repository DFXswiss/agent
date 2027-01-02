// The other organizations whose tasks a number of the situations counts (06-web.md section 4.0), beside the shown one:
// the one link "In other organizations" with their number (`ElsewhereLink`; the page shows a whole list below it, so no
// second one) and the rows of the page of all of them (`ElsewhereScreen.tsx`). Every number, also how many they are, is
// the hub's (`GET /v1/me/attention/organizations`, `useElsewhere.ts`).
import '../../../core/i18n/lazy/home';
import { Link } from 'react-router-dom';
import type { OrgTasks } from '../../../core/attention/organizations';
import type { Tile } from '../../../core/attention/tiles';
import { addressWith } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { orgEntry } from '../../../core/store/slices/orgs';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useDirectory } from '../tasks/hooks';
import { useElsewhere } from './useElsewhere';

function OrgName({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org, verified);
  return <>{directory.orgName ?? t('attention.overview.org.unnamed')}</>;
}

/** Another organization whose tasks a number counts: the hub's number of it and the same view there. */
export interface Elsewhere {
  readonly org: string;
  readonly count: number;
  readonly to: string;
}

/** What the other organizations are counted for: the tasks of a situation (`show`), or every open task, grouped by
 *  person (`by`). The situation "With a person" is named `person` as well, so the two never share one value. */
export type ElsewhereOf = { readonly by: 'person' } | { readonly show: Tile };

/** Every open task, grouped by person. */
export const BY_PERSON: ElsewhereOf = { by: 'person' };

/** A row of the hub's list `of` with the way to the same view of its organization. */
export function elsewhereItem({ org, tasks }: OrgTasks, of: ElsewhereOf): Elsewhere {
  return {
    org,
    count: tasks,
    to:
      'by' in of ? `/o/${encodeURIComponent(org)}/people` : `/o/${encodeURIComponent(org)}/situation?show=${of.show}`,
  };
}

export const elsewhereKey = (item: Elsewhere): string => item.org;

/** One other organization: the link to the same view there with the hub's number. */
export function ElsewhereRow({ item }: RowProps<Elsewhere>) {
  const { t, locale } = useI18n();
  return (
    <Link
      className="flex min-h-11 items-center gap-1 text-sm underline"
      to={item.to}
      data-testid="overview.elsewhere.org"
      data-org={item.org}
      data-count={item.count}
    >
      {t('attention.overview.other', { count: formatNumber(item.count, locale) })}: <OrgName org={item.org} />
    </Link>
  );
}

/** The other organizations whose tasks a number counts (a detail of the summary, C6): one link with the hub's number of
 *  them to the page of all of them (`ElsewhereScreen.tsx`); nothing where there is none, and nothing while it is not
 *  known. */
export function ElsewhereLink({ org, of }: { readonly org: string; readonly of: ElsewhereOf }) {
  const { t, locale } = useI18n();
  const { total } = useElsewhere(org, of);
  if (total === null || total === 0) return null;
  return (
    <Link
      className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
      to={addressWith(`/o/${encodeURIComponent(org)}/situation/organizations`, { ...of })}
      data-testid="overview.elsewhere"
      data-total={total}
    >
      {t('attention.overview.elsewhere', { count: formatNumber(total, locale) })}
    </Link>
  );
}
