// The list page of every step of the rollout of a release (ADR-1821 section 11;
// `/github/:owner/:repo/pull/:number/release-steps/:org/:wg`), below the release section of the pull request's page,
// which shows the newest ten (`RolloutSteps.tsx`): the steps the target reported, in their order, read again while the
// rollout goes on. Before a request is ordered it says that nothing is reported; while the hub has the switch
// `merge_requests` off the page says so and reads nothing, and a malformed address names no release.
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import type { Row } from '../../core/release/rollout';
import { pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { mergeRequestsOn } from '../../core/work/features';
import { FullListPage } from '../calm/FullListPage';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ListState } from '../merges/parts';
import { type PullPlace, releasePlace, usePullPlace } from '../merges/place';
import { useAppEnv } from '../shell/context';
import { stepKey, StepRow, useRollout } from './RolloutSteps';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

const NONE = { pull: { repo: RELEASE_REPOSITORY, number: 0 }, org: '', wg: '' };

export function RolloutStepsAllScreen() {
  const { place, key } = usePullPlace();
  return <Steps key={key} place={releasePlace(place)} />;
}

/** The page of one rollout; `place` null: the address names none. */
function Steps({ place }: { readonly place: PullPlace | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const { pull, org, wg } = place ?? NONE;
  const { rollout, read, failed } = useRollout(org, wg, pull.number, '', on && place !== null);
  const name = place === null ? '' : pullLabel(pull);
  const cut = rollout?.cut === true;
  const status = read ? 'ready' : failed ? 'failed' : 'loading';
  return (
    <FullListPage<Row>
      title={t('release.steps.title', { name })}
      back={{
        to: place === null ? '/app' : deepLinkPath(pull),
        label: t(place === null ? 'merge.history.back.app' : 'merge.history.back', { name }),
      }}
      listId="release.steps"
      items={rollout?.records.rows ?? []}
      getKey={stepKey}
      Row={StepRow}
      // the read ended at its bound: the page says so and states no number of the steps
      hasMore={cut}
      {...(read &&
        (failed || cut) && {
          intro: (
            <>
              {failed && (
                <p role="alert" className="m-0 text-sm text-red-800" data-testid="release.steps.stale">
                  {t('release.rollout.failed')}
                </p>
              )}
              {cut && (
                <p className="m-0 text-sm text-amber-900" data-testid="release.steps.cut">
                  {t('release.rollout.cut')}
                </p>
              )}
            </>
          ),
        })}
      ready={read}
      testId="release.steps"
      empty={
        place === null ? (
          <p className="text-sm text-gray-700" data-testid="release.steps.invalid">
            {t('release.brings.invalid')}
          </p>
        ) : (
          <ListState
            on={on}
            read={{ status, code: null }}
            words={{ loading: 'release.steps.loading', failed: 'release.rollout.failed', none: 'release.steps.none' }}
            testId="release.steps"
          />
        )
      }
    />
  );
}
