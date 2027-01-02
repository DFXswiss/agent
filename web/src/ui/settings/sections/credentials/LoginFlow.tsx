// Connecting a subscription of either agent program (06-web.md section 8.2, 05-runner.md sections 11.2 and 11.3,
// ADR-011): the device (and, with a stored mailbox, the mode "automatic"), then the `claude.login` request. Relay: the
// device answers with the authorization link (opened in a new tab), the user pastes the code shown there, which goes to
// the device as a follow-up request; the device stores the subscription token itself (CK-encrypted) and answers with
// the account's e-mail. The first program's login of the relay names no account, so its address is asked for before the
// start (ADR-1892 section 6e). Automatic: the device's progress is shown; if the automation fails
// (`login_automation_failed`) the relay continues with the link it sends. The token never reaches this page. KOR-73
// (ADR-100 section 4): a check for humans in the device's login sandbox is shown as its picture (`HumanCheck`); the
// owner's click goes to the device, "sign in myself" gives the automation up; the reason why the automation gave up is
// named with the link. Where the device offers the sandbox's screen, the button that takes it over stands below
// (ADR-106 section 3a). Only devices that can run the login and keep the name, note, use and mailbox of the record it
// replaces are offered, by one rule for both programs (`primaryLoginDevices`, never one whose login program is missing;
// 2026-12-07), with the cause when none can. The second program's login (`program.login`, the owner's order
// of 2026-12-27: both log in alike) runs through the same flow, in the same words, with the same (i) on where the login
// is stored (`OpenPage`); it differs only in how a person confirms: at the address with the code shown here
// (`Confirm`), so nothing is pasted back, and its login names the account itself.
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { isEmail } from '../../../../core/credentials/records';
import {
  primaryLoginDevices,
  type Program,
  startLogin,
  startPrimaryProgramLogin,
} from '../../../../core/credentials/subscriptions';
import {
  type LoginMode,
  loginProgress,
  screenOffered,
  sendClick,
  sendCode,
  sendRelay,
} from '../../../../core/credentials/login';
import type { AutomationReason } from '../../../../core/requests/bodies';
import { AUTOMATION_FAILED } from '../../../../core/credentials/login';
import { CODE_RE } from '../../../../core/requests/bodies';
import type { PreparedRequest } from '../../../../core/requests/client';
import { providerName } from '../../../../core/subscriptions/subscriptions';
import type { TasksContext } from '../../../../core/tasks/pull';
import { LoginTakeOver } from '../../../browser/TakeOver';
import { Info, InfoRow } from '../../../calm/Info';
import { TimeSentence } from '../../../calm/TimeSentence';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { failureCode, useRefusal } from '../../../subscriptions/refusal';
import { BUTTON, DevicePicker, PRIMARY } from './DevicePicker';
import { HumanCheck } from './HumanCheck';
import { useRequestView } from './useRequestView';
import '../../../../core/i18n/lazy/login-check';
import '../../../../core/i18n/lazy/credentials';

type Phase =
  | { readonly kind: 'pick' }
  | { readonly kind: 'starting' }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string };

/** How the login of a program starts and how a person confirms it; everything else, the words too, is the same. */
interface Flow {
  /** The end of its test IDs, which begin with the provider (`testIdOf`), and of the flow's own one. */
  readonly testId: string;
  readonly section: string;
  /** What the manual mode says of the code: pasted here, or entered at the provider. */
  readonly manual: string;
  /** Its login of the relay names no account: the person names the address first (ADR-1892 section 6e). */
  readonly asksEmail: boolean;
  readonly send: typeof startLogin;
}

const FLOWS: Readonly<Record<Program, Flow>> = {
  claude: {
    testId: '',
    section: '.flow',
    manual: 'credentials.login.mode.paste',
    asksEmail: true,
    send: startLogin,
  },
  openai: {
    testId: '-login',
    section: '',
    manual: 'credentials.login.mode.show',
    asksEmail: false,
    send: startPrimaryProgramLogin,
  },
};

export const testIdOf = (program: Program): string => `${program}${FLOWS[program].testId}`;

/** Why the automation gave up, before the person takes over. */
function GaveUp({
  id,
  failed,
  reason,
}: {
  readonly id: string;
  readonly failed: boolean;
  readonly reason: AutomationReason | null;
}) {
  const { t, error } = useI18n();
  return (
    <>
      {failed && (
        <p role="alert" data-testid={`${id}.automation-failed`} data-code={AUTOMATION_FAILED}>
          {error(AUTOMATION_FAILED).title}. {error(AUTOMATION_FAILED).action}
        </p>
      )}
      {reason !== null && (
        <p data-testid={`${id}.automation-reason`} data-reason={reason}>
          {t(`login-check.reason.${reason}`)}
        </p>
      )}
    </>
  );
}

/** The first step of a confirmation, the same for both: what to do (`text`), where the login is stored behind the (i),
 *  and the login page, opened in a new tab. */
function OpenPage({
  program,
  url,
  text,
  testId,
}: {
  readonly program: Program;
  readonly url: string;
  readonly text: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  return (
    <>
      <InfoRow
        info={
          <Info topic={t('credentials.login.title', { provider: providerName(program) })} testId="login-stored.info">
            {t('credentials.login.stored')}
          </Info>
        }
      >
        <p>{text}</p>
      </InfoRow>
      <a
        className={`${PRIMARY} flex items-center`}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        data-testid={testId}
      >
        {t('credentials.login.open')}
      </a>
    </>
  );
}

/** The second program's confirmation: the login page and the code to enter there. */
function Confirm({ url, userCode }: { readonly url: string; readonly userCode: string | undefined }) {
  const { t } = useI18n();
  const id = testIdOf('openai');
  return (
    <div className="flex flex-col gap-4" data-testid={`${id}.authorize`}>
      <OpenPage program="openai" url={url} text={t('credentials.login.authorize.show')} testId={`${id}.open`} />
      {userCode !== undefined && (
        <p>
          {t('credentials.login.code.show')}{' '}
          <code className="font-mono text-lg" data-testid={`${id}.code`}>
            {userCode}
          </code>
        </p>
      )}
    </div>
  );
}

/** The first program's confirmation: the login page and the field for the code shown there. */
function Authorize({
  url,
  sent,
  onCode,
}: {
  readonly url: string;
  readonly sent: boolean;
  readonly onCode: (code: string) => void;
}) {
  const { t } = useI18n();
  const [code, setCode] = useState('');
  const valid = CODE_RE.test(code.trim()) && code.trim().length <= 512;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onCode(code);
  };
  return (
    <form className="flex flex-col gap-4" onSubmit={submit} data-testid="claude.authorize">
      <OpenPage
        program="claude"
        url={url}
        text={t('credentials.login.authorize.paste')}
        testId="claude.authorize.open"
      />
      <label htmlFor="claude-code">{t('credentials.login.code.paste')}</label>
      <input
        id="claude-code"
        className="min-h-11 rounded border border-gray-400 px-4 font-mono"
        autoComplete="off"
        spellCheck={false}
        value={code}
        onChange={(event) => setCode(event.target.value)}
        disabled={sent}
        data-testid="claude.code"
      />
      <button type="submit" className={PRIMARY} disabled={!valid || sent} data-testid="claude.code.send">
        {sent ? t('credentials.claude.code.sent') : t('credentials.claude.code.send')}
      </button>
    </form>
  );
}

/** One login request of either program: progress, the check for humans, the link and the code, the outcome (also used
 * by the login of a further subscription, KOR-69). */
export function LoginRequest({
  program,
  prepared,
  stored = false,
  onDone,
  onRetry,
}: {
  readonly program: Program;
  readonly prepared: PreparedRequest;
  /** The automatic login of a stored subscription: only one of its own account is stored. */
  readonly stored?: boolean;
  readonly onDone: (email: string | null) => void;
  readonly onRetry: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [followUp, setFollowUp] = useState<PreparedRequest | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  // the frame the owner last clicked into (a new frame shows the outcome)
  const [clickedFrame, setClickedFrame] = useState<number | null>(null);
  const id = testIdOf(program);
  const original = useRequestView(prepared);
  const follow = useRequestView(followUp);
  const progress = original.view === null ? { step: 'waiting' as const } : loginProgress(original.view, follow.view);
  const doneEmail = progress.step === 'done' ? progress.email : undefined;
  useEffect(() => {
    if (doneEmail !== undefined) onDone(doneEmail);
  }, [doneEmail, onDone]);
  const send = async (code: string) => {
    setSendError(null);
    try {
      setFollowUp(await sendCode(app.tasks, prepared, code));
    } catch (error) {
      setSendError(failureCode(error));
    }
  };
  const click = async (frame: number, x: number, y: number) => {
    setSendError(null);
    try {
      await sendClick(app.tasks, prepared, x, y);
      setClickedFrame(frame);
    } catch (error) {
      setSendError(failureCode(error));
    }
  };
  const relay = async () => {
    setSendError(null);
    try {
      await sendRelay(app.tasks, prepared);
    } catch (error) {
      setSendError(failureCode(error));
    }
  };
  // a login the device did not store: its answer has no words of its own for that
  const notStored = stored ? 'login-check.not-stored' : 'login-check.not-stored.new';
  const words = (code: string) => (code === 'token_invalid' ? t(notStored) : reason(code));
  const readError = follow.readError ?? original.readError;
  return (
    <div className="flex flex-col gap-4">
      {progress.step === 'waiting' && (
        <p aria-live="polite" data-testid={`${id}.waiting`}>
          {t('credentials.waiting')}
        </p>
      )}
      {progress.step === 'queued' && (
        <p aria-live="polite" data-testid={`${id}.queued`} data-place={progress.place}>
          <TimeSentence
            text={(time) => t('credentials.claude.queued', { place: String(progress.place), time })}
            at={progress.since}
            testId={`${id}.queued.since`}
          />
        </p>
      )}
      {progress.step === 'progress' && (
        <p aria-live="polite" data-testid={`${id}.progress`} data-stage={progress.stage}>
          {t(`credentials.claude.stage.${progress.stage}`)}
        </p>
      )}
      {progress.step === 'authorize' && (
        <>
          <GaveUp id={id} failed={progress.automationFailed} reason={progress.reason} />
          {prepared.kind === 'program.login' ? (
            <Confirm url={progress.url} userCode={progress.userCode} />
          ) : (
            <Authorize url={progress.url} sent={followUp !== null} onCode={(code) => void send(code)} />
          )}
        </>
      )}
      {progress.step === 'verify' && (
        <HumanCheck
          frame={progress.frame}
          image={progress.image}
          clicked={clickedFrame === progress.frame}
          onClick={(x, y) => void click(progress.frame, x, y)}
          onRelay={() => void relay()}
        />
      )}
      <LoginTakeOver login={prepared} open={original.view !== null && screenOffered(original.view)} />
      {progress.step === 'done' && (
        <p role="status" data-testid={`${id}.done`}>
          {t('credentials.login.done')}
        </p>
      )}
      {progress.step === 'failed' && (
        <>
          <p role="alert" data-testid={`${id}.failed`} data-code={progress.code}>
            {t('credentials.claude.failed', { reason: words(progress.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={onRetry} data-testid={`${id}.retry`}>
            {t('credentials.retry')}
          </button>
        </>
      )}
      {sendError !== null && (
        <p role="alert" data-testid="claude.code.failed" data-code={sendError}>
          {t('credentials.claude.code.failed', { reason: reason(sendError) })}
        </p>
      )}
      {readError !== null && (
        <p className="text-sm text-red-800" data-testid={`${id}.read-failed`} data-code={readError}>
          {t('credentials.read-failed', { reason: reason(readError) })}
        </p>
      )}
    </div>
  );
}

export function LoginFlow({
  program,
  automatic,
  stored = false,
  onDone,
  onClose,
}: {
  readonly program: Program;
  /** A mailbox is stored: the automatic mode may be chosen. */
  readonly automatic: boolean;
  /** The login replaces a stored one: its automatic mode is compared with the account of that one (`LoginRequest`). */
  readonly stored?: boolean;
  readonly onDone: (email: string | null) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const id = testIdOf(program);
  const flow = FLOWS[program];
  // the picker reads the devices again when this changes
  const load = useCallback((context: TasksContext) => primaryLoginDevices(context, program), [program]);
  const [phase, setPhase] = useState<Phase>({ kind: 'pick' });
  const [mode, setMode] = useState<LoginMode>(automatic ? 'automatic' : 'manual');
  const [email, setEmail] = useState('');
  const asked = flow.asksEmail && mode === 'manual';
  const ready = !asked || isEmail(email.trim());
  const start = async (device: string) => {
    setPhase({ kind: 'starting' });
    try {
      setPhase({ kind: 'request', prepared: await flow.send(app.tasks, device, mode, email.trim()) });
    } catch (error) {
      setPhase({ kind: 'error', code: failureCode(error) });
    }
  };
  const retry = () => setPhase({ kind: 'pick' });
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid={`${id}${flow.section}`}>
      <h4 className="font-semibold">{t('credentials.login.title', { provider: providerName(program) })}</h4>
      {phase.kind === 'pick' && (
        <DevicePicker
          testId={id}
          startLabel={t('credentials.login.start')}
          onPick={(device) => void start(device)}
          load={load}
          ready={ready}
        >
          <fieldset className="flex flex-col gap-1" data-testid={`${id}.mode`}>
            <legend>{t('credentials.claude.mode.label')}</legend>
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="radio"
                name={`${id}-mode`}
                checked={mode === 'manual'}
                onChange={() => setMode('manual')}
                data-testid={`${id}.mode.manual`}
              />
              {t(flow.manual)}
            </label>
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="radio"
                name={`${id}-mode`}
                checked={mode === 'automatic'}
                disabled={!automatic}
                onChange={() => setMode('automatic')}
                data-testid={`${id}.mode.automatic`}
              />
              {automatic ? t('credentials.claude.mode.automatic') : t('credentials.claude.mode.needs-mailbox')}
            </label>
          </fieldset>
          {asked && (
            <>
              <label htmlFor="claude-email">{t('credentials.claude.email')}</label>
              <input
                id="claude-email"
                type="email"
                className="min-h-11 rounded border border-gray-400 px-4"
                autoComplete="off"
                maxLength={254}
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                data-testid="claude.email"
              />
            </>
          )}
        </DevicePicker>
      )}
      {phase.kind === 'starting' && <p data-testid={`${id}.starting`}>{t('credentials.starting')}</p>}
      {phase.kind === 'error' && (
        <>
          <p role="alert" data-testid={`${id}.failed`} data-code={phase.code}>
            {t('credentials.claude.failed', { reason: reason(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={retry} data-testid={`${id}.retry`}>
            {t('credentials.retry')}
          </button>
        </>
      )}
      {phase.kind === 'request' && (
        <LoginRequest
          program={program}
          prepared={phase.prepared}
          stored={stored && mode === 'automatic'}
          onDone={onDone}
          onRetry={retry}
        />
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid={`${id}.close`}>
        {t('credentials.close')}
      </button>
    </section>
  );
}
