// The milestones on Home (ADR-1049 section 9, rule E-61): one link line, not a view - "Milestones: 1 overdue, 2 at
// risk, 3 open" from the hub's `counts` of one read of the list (`limit=1`), leading to the one place of the
// milestones. Hidden while the hub has the feature off and while no milestone is open (the read lists none); a failed
// read hides it as well (Home is no place of milestones). Read when Home opens and again after a reconnect.
import '../../../core/i18n/lazy/milestone';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { milestonesOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useMilestoneList } from '../milestones/parts';

const QUERY = { state: 'open', limit: 1 } as const;

export function MilestoneLine({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const on = useStore(milestonesOn, app.store);
  return on ? <Line org={org} /> : null;
}

function Line({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const read = useMilestoneList(org, QUERY);
  const page = read.value;
  if (page === null || page.items.length === 0) return null;
  const { counts } = page;
  return (
    <Link
      className="flex min-h-11 items-center self-start text-sm underline"
      to={`/o/${encodeURIComponent(org)}/milestones`}
      data-testid="home.milestones"
      data-overdue={counts.overdue}
      data-at-risk={counts.at_risk}
      data-open={counts.open}
    >
      {t('milestone.home', {
        overdue: formatNumber(counts.overdue, locale),
        at_risk: formatNumber(counts.at_risk, locale),
        open: formatNumber(counts.open, locale),
      })}
    </Link>
  );
}
