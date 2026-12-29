// "Sign in on a device" for the second agent program's subscription (`program.login`, 06-web.md section 8.2; the owner
// decision of 2026-12-14): the button, then the login flow of the first program (`LoginFlow.tsx`) on a device that can
// run it, manual or automatic with the stored mailbox (the owner's order of 2026-12-27). Shown only while the hub has
// `multi_agent` on (its caller, `ProgramSubscription.tsx`, is).
import { useEffect, useState } from 'react';
import { useI18n } from '../../../i18n';
import { PRIMARY } from './DevicePicker';
import { LoginFlow } from './LoginFlow';
import { loginLabel, type LoginState } from './loginState';
import '../../../../core/i18n/lazy/credentials';

/** The login of the second provider's subscription, its control named as the other one's (`loginLabel`). `asked` (a link
 *  that asks for the login, `RENEW_OPENAI`) opens the flow at once; a login that is running stays. Either way the request
 *  is answered (`onAsked`: its holder clears it), so it opens nothing a second time, also after this control was away. */
export function ProgramLogin({
  login,
  automatic,
  onDone,
  asked,
  onAsked,
}: {
  readonly login: LoginState;
  /** A mailbox is stored: the automatic mode may be chosen. */
  readonly automatic: boolean;
  readonly onDone: () => void;
  readonly asked: boolean;
  /** A stable function. */
  readonly onAsked: () => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  if (asked && !open) setOpen(true);
  useEffect(() => {
    if (asked) onAsked();
  }, [asked, onAsked]);
  if (open)
    return (
      <LoginFlow
        program="openai"
        automatic={automatic}
        stored={login.stored}
        onDone={onDone}
        onClose={() => setOpen(false)}
      />
    );
  return (
    <button
      type="button"
      className={PRIMARY}
      onClick={() => setOpen(true)}
      data-testid="openai-login.connect"
      data-renew={login.ended}
    >
      {t(loginLabel(login))}
    </button>
  );
}
