// "Sign in on a device" for the second agent program's subscription (`program.login`, 06-web.md section 8.2; the owner
// decision of 2026-12-14): the button, then the login flow of the first program (`LoginFlow.tsx`) on a device that can
// run it, manual or automatic with the stored mailbox (the owner's order of 2026-12-27). Shown only while the hub has
// `multi_agent` on (its caller, `ProgramSubscription.tsx`, is).
import { useState } from 'react';
import { useI18n } from '../../../i18n';
import { PRIMARY } from './DevicePicker';
import { LoginFlow } from './LoginFlow';
import '../../../../core/i18n/lazy/credentials';

export function ProgramLogin({
  stored,
  automatic,
  onDone,
}: {
  readonly stored: boolean;
  /** A mailbox is stored: the automatic mode may be chosen. */
  readonly automatic: boolean;
  readonly onDone: () => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  if (open) return <LoginFlow program="openai" automatic={automatic} onDone={onDone} onClose={() => setOpen(false)} />;
  return (
    <button type="button" className={PRIMARY} onClick={() => setOpen(true)} data-testid="openai-login.connect">
      {stored ? t('credentials.program-login.reconnect') : t('credentials.program-login.connect')}
    </button>
  );
}
