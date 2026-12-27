// The line above the content of every page of the platform overview (06-web.md section 7.6): "Live" while the shown
// answer is current, else - the hub marked it `outdated`, or no current answer came since the page was shown again or
// since a read failed (`useFleet.ts`) - a quiet status that it is being updated, with the time the hub built it for
// (`built_at`, as the page shows times). The age is the hub's word, never the client's.
import '../../../core/i18n/lazy/platform-fleet';
import { type Fleet, isOutdated } from '../../../core/platform/fleet';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { POLL_MS } from './useFleet';

export function LiveLine({ fleet }: { readonly fleet: Fleet | null }) {
  const { t } = useI18n();
  if (!isOutdated(fleet))
    return (
      <p className="text-xs text-gray-600" data-testid="platform-fleet.live">
        {t('platform-fleet.live', { seconds: String(POLL_MS / 1000) })}
      </p>
    );
  return (
    <p className="text-xs text-gray-600" role="status" data-testid="platform-fleet.outdated">
      {t('platform-fleet.outdated')} <TimeLabel at={Date.parse(fleet.built_at)} testId="platform-fleet.outdated.time" />
    </p>
  );
}
