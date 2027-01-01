// The other organizations whose tasks a number of the situations counts (06-web.md section 4.0), beside the shown one:
// the one link "In other organizations" with their number (`ElsewhereLink`; the page shows a whole list below it, so no
// second one) and the rows of the page of all of them (`ElsewhereScreen.tsx`). Every number is the hub's
// (`GET /v1/me/attention/summary`).
import '../../../core/i18n/lazy/home';
import { Link } from 'react-router-dom';
import { TILE_FIELD, type Tile } from '../../../core/attention/tiles';
import { addressWith } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import type { AttentionAcross } from '../../../core/store/slices/attention';
import { orgEntry } from '../../../core/store/slices/orgs';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useDirectory } from '../tasks/hooks';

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

/** The other organizations of `org` with the hub's number of `of` (none at 0), in the hub's order. */
export function elsewhereOf(org: string, across: AttentionAcross | null, of: ElsewhereOf): Elsewhere[] {
  return (across?.orgs ?? [])
    .filter((entry) => entry.org_id !== org)
    .map((entry) => ({
      org: entry.org_id,
      // 0 for a counter an older hub does not name (ADR-4759), as in the tile
      count: 'by' in of ? entry.summary.open_total : (entry.summary[TILE_FIELD[of.show]] ?? 0),
      to:
        'by' in of
          ? `/o/${encodeURIComponent(entry.org_id)}/people`
          : `/o/${encodeURIComponent(entry.org_id)}/situation?show=${of.show}`,
    }))
    .filter((item) => item.count > 0);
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

/** The other organizations whose tasks a number counts (a detail of the summary, C6): one link with their number to the
 *  page of all of them (`ElsewhereScreen.tsx`); nothing where there is none. */
export function ElsewhereLink({
  org,
  across,
  of,
}: {
  readonly org: string;
  readonly across: AttentionAcross | null;
  readonly of: ElsewhereOf;
}) {
  const { t, locale } = useI18n();
  const count = elsewhereOf(org, across, of).length;
  if (count === 0) return null;
  return (
    <Link
      className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
      to={addressWith(`/o/${encodeURIComponent(org)}/situation/organizations`, { ...of })}
      data-testid="overview.elsewhere"
      data-total={count}
    >
      {t('attention.overview.elsewhere', { count: formatNumber(count, locale) })}
    </Link>
  );
}
