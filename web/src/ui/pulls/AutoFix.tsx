// Automatic resolution of merge conflicts of one linked pull request (ADR-1088 sections 7, 8 and 10; part of `PullRow`,
// beside auto-merge), in the two places of the calm row (ADR-796, C6):
//
// - `part="line"`, on the row's second line: one short state "Conflict auto-fix: <state>" exactly as the hub decided
//   it (`autoFix` of the link, from the link read and the `pr_watch` frame): off, on, an instruction ordered, handed to
//   the session or taken by it, or blocked; and when it last fired. The browser computes no state (KONZEPT E-58).
// - `part="details"`, inside the row's "Details": a blocked state's reason and the step that unblocks it, both from the
//   catalog of the reason the hub sent, with the hub's link of the step (for an unwritable fork the install link of the
//   platform's GitHub App on the fork's owner) shown as a link only when it is `https:`; and, for a person with write
//   access to the workgroup, the switch on/off (a session never sees one: the web is a person's). It sends
//   `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` (`core/pulls/autoFix.ts`) and shows the hub's answer; a link whose pull
//   request the hub has not named (`pullId`), an ended one and a link without its address offer no switch.
//
// Nothing of it is shown while the hub has the feature `auto_fix_conflicts` off or the link carries no `auto_fix`.
import { useState } from 'react';
import { type AutoFix, autoFixOn, autoFixShown, setAutoFix, stepUrl } from '../../core/pulls/autoFix';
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
const LINK = 'inline-flex min-h-11 items-center break-words text-blue-800 underline';

const TONE: Readonly<Record<AutoFix['state'], Tone>> = {
  idle: 'neutral',
  ordered: 'busy',
  handed: 'busy',
  taken: 'good',
  blocked: 'bad',
};

/** The words of the line: off, else the hub's state (an idle pull request that is not in effect says so). */
function stateKey(autoFix: AutoFix): string {
  if (autoFix.setting === 'off') return 'off';
  if (autoFix.state === 'idle' && !autoFix.effective) return 'not-effective';
  return autoFix.state;
}

/** The one-line state of the row's second line (module comment). */
export function AutoFixLine({ autoFix }: { readonly autoFix: AutoFix }) {
  const { t } = useI18n();
  const key = stateKey(autoFix);
  // `parseAutoFix` took only a time that parses
  const last = autoFix.lastOrderedAt === null ? null : parseTime(autoFix.lastOrderedAt);
  return (
    <span
      className="inline-flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid="pulls.auto-fix"
      data-setting={autoFix.setting}
      data-effective={String(autoFix.effective)}
      data-reason={autoFix.reason ?? ''}
    >
      <StateLabel
        label={t('pulls.auto-fix.line', { state: t(`pulls.auto-fix.state.${key}`) })}
        tone={autoFix.setting === 'off' ? 'neutral' : TONE[autoFix.state]}
        code={key}
        testId="pulls.auto-fix.state"
      />
      {last !== null && (
        <span className="inline-flex flex-wrap items-center gap-x-1" data-testid="pulls.auto-fix.last">
          {t('pulls.auto-fix.last')} <TimeLabel at={last} testId="pulls.auto-fix.last.time" />
        </span>
      )}
    </span>
  );
}

/** A blocked state's reason and the step that unblocks it, with the hub's link of the step (module comment). */
function Blocked({ autoFix, reason }: { readonly autoFix: AutoFix; readonly reason: NonNullable<AutoFix['reason']> }) {
  const { t } = useI18n();
  const url = stepUrl(autoFix);
  return (
    <div className="flex flex-col gap-1" data-testid="pulls.auto-fix.blocked" data-reason={reason}>
      <p className="text-red-800" data-testid="pulls.auto-fix.reason">
        {t(`pulls.auto-fix.reason.${reason}`)}
      </p>
      <p className="text-gray-700" data-testid="pulls.auto-fix.step">
        {t(`pulls.auto-fix.step.${reason}`)}
      </p>
      {url !== null && (
        <a className={LINK} href={url} target="_blank" rel="noopener noreferrer" data-testid="pulls.auto-fix.step.link">
          {t('pulls.auto-fix.step.link')}
        </a>
      )}
    </div>
  );
}

type Status =
  { readonly kind: 'idle' } | { readonly kind: 'saving' } | { readonly kind: 'failed'; readonly code: string };

function Switch({
  org,
  pullId,
  autoFix,
}: {
  readonly org: string;
  readonly pullId: string;
  readonly autoFix: AutoFix;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const on = autoFix.setting === 'on';
  const toggle = async () => {
    setStatus({ kind: 'saving' });
    try {
      await setAutoFix(app.tasks, org, pullId, on ? 'off' : 'on');
      setStatus({ kind: 'idle' });
    } catch (caught) {
      setStatus({ kind: 'failed', code: sendErrorCode(caught) });
    }
  };
  return (
    <div className="flex flex-col gap-1">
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

/** The line or the details of a link (module comment); `part` names the place in the calm row. */
export function AutoFixBlock({
  org,
  link,
  writer,
  part,
}: {
  readonly org: string;
  readonly link: PullLink;
  readonly writer: boolean;
  readonly part: 'line' | 'details';
}) {
  const { app } = useAppEnv();
  const autoFix = autoFixShown(useStore(autoFixOn, app.store), link);
  if (autoFix === null) return null;
  if (part === 'line') return <AutoFixLine autoFix={autoFix} />;
  const blocked = autoFix.state === 'blocked' && autoFix.reason !== null;
  const pullId = link.pullId;
  const switchable = writer && pullId !== undefined && link.pull !== null && link.outcome === null;
  if (!blocked && !switchable) return null;
  return (
    <div className="flex flex-col gap-1" data-testid="pulls.auto-fix.details">
      {blocked && <Blocked autoFix={autoFix} reason={autoFix.reason!} />}
      {switchable && <Switch org={org} pullId={pullId} autoFix={autoFix} />}
    </div>
  );
}
