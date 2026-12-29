// Moving a subscription without a new login (`core/subscriptions/transfer.ts`), for both providers alike: "Move to
// an organization" for an own one (`MoveToOrg`: which organization, what changes, then the move) and "Move back to me"
// for one of an organization the user moved there (`MoveBack`). Both ask first: a move changes who manages and uses the
// subscription. A move that ended half-way is started again with the same button, which goes on with it.
// A login that could not be compared with some of the organization's records of its provider names them after the move
// (`NotComparedNote`), until the user closes that; so does a move at an older hub that did not take whom it serves,
// and a way back that left the user's own sessions without a login of its provider.
import { type ReactNode, useCallback, useState } from 'react';
import type { Subscription } from '../../core/credentials/subscriptions';
import { moveBack, type Moved, type MoveTarget, moveToOrg } from '../../core/subscriptions/transfer';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { useAdminOrgs } from './orgNames';
import { NotComparedNote } from './NotComparedNote';
import { OrgPicker } from './OrgPicker';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

/** The question, its two buttons and the failure of a move. */
function MoveForm({
  text,
  label,
  ready,
  work,
  onMoved,
  onClose,
  children,
}: {
  readonly text: string;
  readonly label: string;
  readonly ready: boolean;
  /** Moves it; what is left to say then. */
  readonly work: () => Promise<Moved>;
  readonly onMoved: () => void;
  readonly onClose: () => void;
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  const refusal = useRefusal();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [moved, setMoved] = useState<Moved | null>(null);
  const move = async () => {
    setBusy(true);
    setFailure(null);
    let done;
    try {
      done = await work();
    } catch (error) {
      setFailure(failureCode(error));
      setBusy(false);
      return;
    }
    if (done.notCompared.length > 0 || done.useNotTaken || done.noOwnLogin) setMoved(done);
    else onMoved();
  };
  // moved: the caller reads its list again once the user closed what is left to say
  if (moved !== null)
    return (
      <div className="flex flex-col gap-2" role="group" aria-label={label} data-testid="submove">
        {moved.useNotTaken && (
          <p role="status" data-testid="submove.use-not-taken">
            {t('subscription-login.move.use-not-taken')}
          </p>
        )}
        {moved.noOwnLogin && (
          <p role="status" data-testid="submove.no-own-login">
            {t('subscription-login.move.no-own-login')}
          </p>
        )}
        {moved.notCompared.length > 0 && (
          <NotComparedNote
            text={t('subscription-login.org.not-compared.move')}
            items={moved.notCompared}
            testId="submove.not-compared"
          />
        )}
        <button type="button" className={BUTTON} onClick={onMoved} data-testid="submove.close">
          {t('subscription-login.close')}
        </button>
      </div>
    );
  return (
    <div className="flex flex-col gap-2" role="group" aria-label={label} data-testid="submove">
      {children}
      <p data-testid="submove.text">{text}</p>
      <button
        type="button"
        className={PRIMARY}
        disabled={busy || !ready}
        onClick={() => void move()}
        data-testid="submove.yes"
      >
        {label}
      </button>
      <button type="button" className={BUTTON} disabled={busy} onClick={onClose} data-testid="submove.no">
        {t('subscription-login.cancel')}
      </button>
      {busy && (
        <p aria-live="polite" data-testid="submove.running">
          {t('subscription-login.move.running')}
        </p>
      )}
      {failure !== null && (
        <p role="alert" data-testid="submove.failed" data-code={failure}>
          {t('subscription-login.move.failed', { reason: refusal(failure) })}
        </p>
      )}
    </div>
  );
}

interface MoveProps {
  readonly onMoved: () => void;
  readonly onClose: () => void;
}

/** "Move to an organization" of an own subscription. */
export function MoveToOrg({
  target,
  onMoved,
  onClose,
}: MoveProps & {
  readonly target: MoveTarget & Pick<Subscription, 'primary'>;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgs = useAdminOrgs();
  const [chosen, setChosen] = useState<string | null>(null);
  const choose = useCallback((org: string) => setChosen(org), []);
  // the only organization needs no choice; one the user no longer manages is none
  const picked = chosen !== null && orgs.includes(chosen) ? chosen : null;
  const org = orgs.length === 1 ? orgs[0]! : picked;
  return (
    <MoveForm
      // the one of the own sessions leaves them without a login
      text={t(target.primary ? 'subscription-login.move.to-org.confirm.own' : 'subscription-login.move.to-org.confirm')}
      label={t('subscription-login.move.to-org')}
      ready={org !== null}
      work={() => moveToOrg(app.tasks, org!, target)}
      onMoved={onMoved}
      onClose={onClose}
    >
      {/* the only organization is named by the same choice, already made */}
      <OrgPicker
        orgs={orgs}
        value={org}
        onChange={choose}
        legend={t('subscription-login.move.which')}
        testId="submove.org"
      />
    </MoveForm>
  );
}

/** "Move back to me" of one of the organization's subscriptions. */
export function MoveBack({
  org,
  target,
  onMoved,
  onClose,
}: MoveProps & { readonly org: string; readonly target: MoveTarget }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  return (
    <MoveForm
      text={t('subscription-login.move.back.confirm')}
      label={t('subscription-login.move.back')}
      ready
      work={() => moveBack(app.tasks, org, target.provider, target.id)}
      onMoved={onMoved}
      onClose={onClose}
    />
  );
}
