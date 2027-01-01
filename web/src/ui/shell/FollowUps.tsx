// The failed follow-up writes of the person's actions (slice `followups`, ADR-4749), above every signed-in page: each with
// what is missing, its reason, "Try again" and "Close". It stays at the top while the page scrolls, because the action
// it belongs to may be far down. The first ten are listed, with the number of all when there are more; each that is
// written or closed makes room for the next. The shell loads it with the first failure (`layout.tsx`).
import { dropFollowUp } from '../../core/store/slices/followups';
import { FailedStep } from '../followups/FailedStep';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';

const SHOWN = 10;

export function FollowUps() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const failed = useStore((state) => state.followups.failed, app.store);
  if (failed.length === 0) return null;
  return (
    <div
      className="sticky top-0 z-10 flex max-h-[50vh] flex-col gap-2 overflow-y-auto border-b-2 border-red-700 bg-red-50 px-4 py-2"
      data-testid="shell.followups"
    >
      {failed.length > SHOWN && (
        <p className="text-sm text-red-800" data-testid="shell.followups.count">
          {t('followups.first', { count: failed.length, shown: SHOWN })}
        </p>
      )}
      {failed.slice(0, SHOWN).map((item) => (
        <FailedStep
          key={item.id}
          kind={item.kind}
          about={item.about}
          code={item.code}
          again={item.again}
          onClose={() => dropFollowUp(app.store, item.id)}
          testId="shell.followup"
        />
      ))}
    </div>
  );
}
