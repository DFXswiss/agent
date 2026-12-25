// The canary task of the release on the release pull request's page (ADR-1821 section 13, `core/release/canary.ts`): a
// warning before the approval while the person has no model access the canary could run on; after the person's approval
// its creation, which starts by itself, with its reason and "Try again" when it failed. After a reload the hub says
// whether the request has its canary; without one the page offers it. Nothing here touches the approval.
import { useCallback, useState } from 'react';
import { CanaryFailed, createCanary } from '../../core/release/canary';
import type { ApprovalRequest, CanaryFacts } from '../../core/release/releaseApproval';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/release';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
/** The hub's refusals of a canary with a sentence of their own; every other failure says its catalog text. */
const REASONS: readonly string[] = ['request_void', 'release_approval_required'];

type Created =
  | { readonly requestId: string; readonly kind: 'creating' | 'created' }
  | { readonly requestId: string; readonly kind: 'failed'; readonly code: string; readonly reason: string | null };

/** What this page did about the canary of a request, and the step itself: `create` never rejects. */
export function useCanary(org: string, wg: string) {
  const { app } = useAppEnv();
  const [made, setMade] = useState<Created | null>(null);
  const create = useCallback(
    async (requestId: string) => {
      setMade({ requestId, kind: 'creating' });
      try {
        await createCanary(app.tasks, { org, wg, requestId });
        setMade({ requestId, kind: 'created' });
      } catch (caught) {
        const { code, reason } = caught as CanaryFailed;
        setMade({ requestId, kind: 'failed', code, reason });
      }
    },
    [app, org, wg],
  );
  return { made, create };
}

export function CanaryStep({
  requestId,
  facts,
  approval,
  wanted,
  expired,
  made,
  onCreate,
}: {
  readonly requestId: string;
  /** Null from an older hub, which takes no canary: then nothing is shown. */
  readonly facts: CanaryFacts | null;
  readonly approval: ApprovalRequest | null;
  /** Whether the page still asks for an approval of the request. */
  readonly wanted: boolean;
  /** Whether the release text is past its validity: the hub ends a canary no rollout took until then. */
  readonly expired: boolean;
  readonly made: Created | null;
  readonly onCreate: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const me = useStore((state) => state.me.userId, app.store);
  if (facts === null) return null;
  const own = made?.requestId === requestId ? made : null;
  const kind = facts.created.includes(requestId) ? 'created' : (own?.kind ?? 'none');
  // only a person whose own approval counts creates it: another one's approval offers nothing here
  const given =
    approval !== null && approval.state !== 'void' && approval.approvals.some((item) => item.personId === me);
  const open = given && !expired && kind !== 'created';
  const warned = kind !== 'created' && !facts.modelAccess && (wanted || open);
  return (
    <>
      {warned && (
        <p className="m-0 text-sm text-amber-900" data-testid="release.canary.model_access">
          {t('release.canary.model_access')}
        </p>
      )}
      {kind === 'created' && (
        <p role="status" className="m-0 text-sm text-gray-800" data-testid="release.canary" data-state={kind}>
          {t('release.canary.created')}
        </p>
      )}
      {open && (
        <div className="flex min-w-0 flex-col gap-2" data-testid="release.canary" data-state={kind}>
          <div role={kind === 'failed' ? 'alert' : 'status'} className="flex flex-col gap-1 text-sm">
            <p className={kind === 'failed' ? 'm-0 text-red-800' : 'm-0 text-gray-800'}>
              {t(`release.canary.${kind}`)}
            </p>
            {own?.kind === 'failed' && kind === 'failed' && (
              <p
                className="m-0 text-red-800"
                data-testid="release.canary.reason"
                data-code={own.code}
                data-reason={own.reason ?? ''}
              >
                {own.reason !== null && REASONS.includes(own.reason)
                  ? t(`release.canary.reason.${own.reason}`)
                  : error(own.code).title}
              </p>
            )}
          </div>
          {kind !== 'creating' && (
            <button type="button" className={BUTTON} onClick={onCreate} data-testid="release.canary.create">
              {t(kind === 'failed' ? 'release.canary.retry' : 'release.canary.create')}
            </button>
          )}
        </div>
      )}
    </>
  );
}
