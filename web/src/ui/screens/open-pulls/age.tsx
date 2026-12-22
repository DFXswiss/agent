// The age filter at the top of the one page "Pull Requests" (ADR-1516 section 11, the owner's order of 2026-12-22; the
// feature `pulls_age_filter`, `core/pulls/age.ts`): the choice in the address and its control. The page, the chart,
// the page of one repository and the links between them read the choice from here; the hub filters and counts.
import '../../../core/i18n/lazy/repos';
import { AGE_CHOICES, AGE_KEY, type AgeChoice, ageOf } from '../../../core/pulls/age';
import { pullsAgeFilterActive } from '../../../core/work/features';
import { Segmented } from '../../calm/Segmented';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/** The age the address names: `choice` the chosen value ('' for "All"; the former `stale` reads as `24h`) and `age` the
 *  query `age` of the reads (null for "All", and always null while the hub has the feature `pulls_age_filter` or the
 *  one page `pulls_one_page` off, `pullsAgeFilterActive`, so every read and every part of the pages stay as before). */
export function useAgeChoice(): { readonly choice: '' | AgeChoice; readonly age: AgeChoice | null } {
  const { app } = useAppEnv();
  const on = useStore(pullsAgeFilterActive, app.store);
  const [value] = useQueryParam(AGE_KEY);
  const age = on ? ageOf(value) : null;
  return { choice: age ?? '', age };
}

/** The values of the age filter, "All" first. */
const AGE_VALUES: readonly ('' | AgeChoice)[] = ['', ...AGE_CHOICES];

/** The filter "Age" beside "Responsible person" at the top of the one page: the segmented control of the calm blocks,
 *  always visible, one choice at a time and one click - "All", "> 24h", "> 3d", "> 7d". The choice is written into
 *  the address as a new entry (`AGE_KEY`; "All" removes it), so back, a reload and a shared link show it again.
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
        onChange={(value) => write(value === '' ? null : value, 'push')}
        testId="open-pulls.age.choice"
        data={{ 'data-age': choice }}
      />
    </div>
  );
}
