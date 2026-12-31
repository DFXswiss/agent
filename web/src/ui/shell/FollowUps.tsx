// The failed follow-up writes of the person's actions (slice `followups`, ADR-4749), above every signed-in page: each with
// what is missing, its reason, "Try again" and "Close". It stays at the top while the page scrolls, because the action
// it belongs to may be far down. The shell loads it with the first failure (`layout.tsx`).
import { dropFollowUp } from '../../core/store/slices/followups';
import { FailedStep } from '../followups/FailedStep';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from './context';

export function FollowUps() {
  const { app } = useAppEnv();
  const failed = useStore((state) => state.followups.failed, app.store);
  if (failed.length === 0) return null;
  return (
    <div
      className="sticky top-0 z-10 flex max-h-[50vh] flex-col gap-2 overflow-y-auto border-b-2 border-red-700 bg-red-50 px-4 py-2"
      data-testid="shell.followups"
    >
      {failed.map((item) => (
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
