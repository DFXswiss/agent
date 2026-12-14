// Automatic resolution of merge conflicts of one linked pull request (ADR-1088 sections 7, 8 and 10; part of `PullRow`,
// beside auto-merge):
//
// - the line "Conflict auto-fix: <state>" exactly as the hub decided it (`autoFix` of the link, from the link read and
//   the `pr_watch` frame): off, on, an instruction ordered, handed to the session or taken by it, or blocked; when it
//   last fired; the browser computes no state (KONZEPT E-58);
// - a blocked state names its reason and the step that unblocks it, both from the catalog of the reason the hub sent;
// - for a person with write access to the workgroup, the switch on/off (a session never sees one: the web is a
//   person's), which sends `PUT .../auto-fix` (`core/pulls/autoFix.ts`) and shows the hub's answer.
//
// Nothing of it is shown while the hub has the feature `auto_fix_conflicts` off or the link carries no `auto_fix`.
import { useState } from 'react';
import { type AutoFix, autoFixOn, autoFixShown, setAutoFix } from '../../core/pulls/autoFix';
import { parseTime } from '../../core/encoding/time';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import type { Tone } from '../calm/tone';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';

const BUTTON = 'min-h-11 self-start rounded border border-gray-300 px-4 disabled:opacity-50';

const TONE: Readonly<Record<AutoFix['state'], Tone>> = {
  idle: 'neutral',
  ordered: 'busy',
  handed: 'busy',
  taken: 'good',
  blocked: 'bad',
};

/** The words of the line: off, else the hub's state (an idle link that is not in effect says so). */
function stateKey(autoFix: AutoFix): string {
  if (autoFix.setting === 'off') return 'off';
  if (autoFix.state === 'idle' && !autoFix.effective) return 'not-effective';
  return autoFix.state;
}

export function AutoFixLine({ autoFix }: { readonly autoFix: AutoFix }) {
  const { t } = useI18n();
  const key = stateKey(autoFix);
  // `parseAutoFix` took only a time that parses
  const last = autoFix.lastOrderedAt === null ? null : parseTime(autoFix.lastOrderedAt);
  return (
    <div
      className="flex flex-col gap-1 text-sm"
      data-testid="pulls.auto-fix"
      data-setting={autoFix.setting}
      data-effective={String(autoFix.effective)}
      data-reason={autoFix.reason ?? ''}
    >
      <div className="flex flex-wrap items-center gap-x-3">
        <StateLabel
          label={t('pulls.auto-fix.line', { state: t(`pulls.auto-fix.state.${key}`) })}
          tone={autoFix.setting === 'off' ? 'neutral' : TONE[autoFix.state]}
          code={key}
          testId="pulls.auto-fix.state"
        />
        {last !== null && (
          <span className="inline-flex flex-wrap items-center gap-x-1 text-gray-700" data-testid="pulls.auto-fix.last">
            {t('pulls.auto-fix.last')} <TimeLabel at={last} testId="pulls.auto-fix.last.time" />
          </span>
        )}
      </div>
      {autoFix.state === 'blocked' && autoFix.reason !== null && (
        <div className="flex flex-col gap-1" data-testid="pulls.auto-fix.blocked" data-reason={autoFix.reason}>
          <p className="text-red-800" data-testid="pulls.auto-fix.reason">
            {t(`pulls.auto-fix.reason.${autoFix.reason}`)}
          </p>
          <p className="text-gray-700" data-testid="pulls.auto-fix.step">
            {t(`pulls.auto-fix.step.${autoFix.reason}`)}
          </p>
        </div>
      )}
    </div>
  );
}

type Status =
  { readonly kind: 'idle' } | { readonly kind: 'saving' } | { readonly kind: 'failed'; readonly code: string };

function Switch({ link, autoFix }: { readonly link: PullLink; readonly autoFix: AutoFix }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const on = autoFix.setting === 'on';
  const toggle = async () => {
    setStatus({ kind: 'saving' });
    try {
      await setAutoFix(app.tasks, link, on ? 'off' : 'on');
      setStatus({ kind: 'idle' });
    } catch (caught) {
      setStatus({ kind: 'failed', code: sendErrorCode(caught) });
    }
  };
  return (
    <div className="flex flex-col gap-1 text-sm">
      <button
        type="button"
        role="switch"
        aria-checked={on}
        className={BUTTON}
        disabled={status.kind === 'saving'}
        onClick={() => void toggle()}
        data-testid="pulls.auto-fix.switch"
      >
        {t(on ? 'pulls.auto-fix.switch.off' : 'pulls.auto-fix.switch.on')}
      </button>
      {status.kind === 'failed' && (
        <p role="alert" className="text-red-800" data-testid="pulls.auto-fix.failed" data-code={status.code}>
          {error(status.code).title}
        </p>
      )}
    </div>
  );
}

/** The line and, for writers, the switch of a link (module comment). */
export function AutoFixBlock({ link, writer }: { readonly link: PullLink; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const autoFix = autoFixShown(useStore(autoFixOn, app.store), link);
  if (autoFix === null) return null;
  return (
    <>
      <AutoFixLine autoFix={autoFix} />
      {writer && link.pull !== null && link.outcome === null && <Switch link={link} autoFix={autoFix} />}
    </>
  );
}
