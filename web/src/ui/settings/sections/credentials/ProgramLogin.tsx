// The login of the own subscription of either agent program (06-web.md section 8.2; the owner's order of 2026-12-27:
// both are treated the same): one control, which opens the login flow (`LoginFlow.tsx`) on a device that can run it,
// manual or automatic with a stored mailbox. A finished login closes the flow, and the address of the account it
// connected stands above the control. A device keeps the use the record had, so the control also says when that use
// leaves the own sessions out: the login is stored then and serves none of them until its use is chosen again. The one
// of the second program is shown only while the hub has `multi_agent` on (its caller).
import { useCallback, useEffect, useState } from 'react';
import type { Program } from '../../../../core/credentials/subscriptions';
import { useI18n } from '../../../i18n';
import { PRIMARY } from './DevicePicker';
import { LoginFlow, testIdOf } from './LoginFlow';
import { loginLabel, type LoginState } from './loginState';
import '../../../../core/i18n/lazy/credentials';

/** `asked` (a link that asks for the login, `RENEW_PARAM`) opens the flow at once; a login that is running stays. Either
 *  way the request is answered (`onOpened`: its holder clears it, and what it said of an earlier login), so it opens
 *  nothing a second time, also after this control was away. */
export function ProgramLogin({
  program,
  login,
  automatic,
  connected,
  unused,
  asked,
  onOpened,
  onDone,
}: {
  readonly program: Program;
  readonly login: LoginState;
  /** A mailbox is stored: the automatic mode may be chosen. */
  readonly automatic: boolean;
  /** The address of the account the last login here connected, null when it is not known; undefined: no login here. */
  readonly connected: string | null | undefined;
  /** The use kept in the record this login wrote does not name the own sessions. */
  readonly unused: boolean;
  readonly asked: boolean;
  /** A stable function. */
  readonly onOpened: (program: Program) => void;
  /** A stable function: the login is stored; `email` is the address the device named, if it did. */
  readonly onDone: (program: Program, email: string | null) => void;
}) {
  const { t } = useI18n();
  const id = testIdOf(program);
  const [open, setOpen] = useState(false);
  if (asked && !open) setOpen(true);
  useEffect(() => {
    if (asked) onOpened(program);
  }, [asked, onOpened, program]);
  // stable: the login reports its end from an effect, which must not run again because this control rendered
  const finish = useCallback(
    (email: string | null) => {
      setOpen(false);
      onDone(program, email);
    },
    [onDone, program],
  );
  if (open)
    return (
      <LoginFlow
        program={program}
        automatic={automatic}
        stored={login.stored}
        onDone={finish}
        onClose={() => setOpen(false)}
      />
    );
  return (
    <>
      {connected !== undefined && (
        <p role="status" data-testid={`${id}.connected`}>
          {connected === null
            ? t('credentials.login.connected')
            : t('credentials.login.connected-as', { email: connected })}
        </p>
      )}
      {connected !== undefined && unused && (
        <p role="status" data-testid={`${id}.choose-use`}>
          {t('credentials.login.choose-use')}
        </p>
      )}
      <button
        type="button"
        className={PRIMARY}
        onClick={() => {
          onOpened(program);
          setOpen(true);
        }}
        data-testid={`${id}.connect`}
        data-renew={login.ended}
      >
        {t(loginLabel(login))}
      </button>
    </>
  );
}
