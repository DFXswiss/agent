// The control of the age filter at the top of the one page "Pull Requests" and of the page of one repository (ADR-1516
// section 11; the feature `pulls_age_filter`, `core/pulls/age.ts`). The choice itself, with the default of the one page,
// comes from `filters.ts`; the hub filters and counts.
import '../../../core/i18n/lazy/repos';
import { AGE_CHOICES, AGE_KEY, type AgeChoice } from '../../../core/pulls/age';
import { ALL } from '../../../core/pulls/filters';
import { pullsAgeFilterActive } from '../../../core/work/features';
import { Segmented } from '../../calm/Segmented';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useAgeChoice } from './filters';

/** The values of the age filter, "All" first. */
const AGE_VALUES: readonly ('' | AgeChoice)[] = ['', ...AGE_CHOICES];

/** The filter "Age" beside "Responsible person" at the top of the one page: the segmented control of the calm blocks,
 *  always visible, one choice at a time and one click - "All", "> 24h", "> 3d", "> 7d". Every choice is written into
 *  the address as a new entry (`AGE_KEY`; "All" as `all`, because an address without an age means the default of the
 *  one page), so back, a reload and a shared link show it again.
 *  Nothing while the hub has the feature `pulls_age_filter` or the one page `pulls_one_page` off. */
export function AgeFilter() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const on = useStore(pullsAgeFilterActive, app.store);
  const { choice } = useAgeChoice();
  const [, write] = useQueryParam(AGE_KEY);
  if (!on) return null;
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="open-pulls.age">
      <span className="text-xs text-gray-600" aria-hidden="true">
        {t('repos.open.age.label')}
      </span>
      <Segmented
        value={choice}
        values={AGE_VALUES}
        label={t('repos.open.age.label')}
        text={(value) => t(value === '' ? 'repos.open.age.all' : `repos.open.age.${value}`)}
        onChange={(value) => write(value === '' ? ALL : value, 'push')}
        testId="open-pulls.age.choice"
        data={{ 'data-age': choice }}
      />
    </div>
  );
}
