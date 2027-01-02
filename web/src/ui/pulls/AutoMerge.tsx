// Auto-merge of one linked pull request (ADR-695 sections 1 and 10; part of `PullRow`, the one row of a linked pull
// request in the workgroup's "Pull requests" view and the task's tab):
//
// - the line "Auto-merge: <state> – <reason>" exactly as the hub decided it (`autoMerge` of the link: the state, or
//   the setting while there is none, and the reason of the closed list in the user's language; the refused attempts
//   of the head; for a reason without facts of the head what the hub knows about it, ADR-1316 P5; for `not_eligible`
//   why the head is in no class, ADR-1276: auto-merge is only for tests, a feature behind a switch that is off in
//   production, or a bug fix). It is shown once the link is set (`on`/`off`), in effect or has a state; a link with
//   the default setting (`inherit`) that the hub has not in effect and gives no state shows nothing. The browser
//   computes no state (KONZEPT E-58).
// - what holds auto-merge where that line cannot say it (`autoMergeHeld`, contracts/changes/PR-LINK-HELD.md): the line of
//   a link whose pull request is set `off` names who set it, through a session or not, and when, and that of a closed
//   task says so, also with the default setting. "Details" adds whose link it is, the last reason the hub stored before,
//   and for rules documents the one command that releases exactly this commit (`HeldDetails`).
// - for a person with write access to the workgroup, and for an admin of the organization while the workgroup is not
//   archived (`PullRow`), "Auto-merge settings" (closed until asked for, ADR-796 C6): on,
//   off or by default, and the optional extra conditions (GitHub approvals, named checks, a quiet time after the last
//   push; decision D1). When the platform merges and what a person merges stands behind the i symbol beside the label.
//   Saving sends `PUT .../auto-merge` (`core/pulls/autoMerge.ts`) and shows the hub's answer.
import { useId, useState } from 'react';
import {
  AUTO_MERGE_SETTINGS,
  type AutoMerge,
  type AutoMergeDetail,
  type AutoMergeHeld,
  type AutoMergeSetting,
  type ConditionsInput,
  conditionsOf,
  hasNextStep,
  inputOf,
  releaseCommand,
  setAutoMerge,
} from '../../core/pulls/autoMerge';
import { formatClock, localTimeZone } from '../../core/i18n';
import type { PullLink } from '../../core/pulls/state';
import { endedOf } from '../../core/pulls/view';
import { sendErrorCode } from '../../core/tasks/send';
import { CopyButton } from '../calm/CopyButton';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { COPIED_MS } from '../calm/NameWithId';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { personName } from '../names/names';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { ReadDetailText } from './ReadDetail';

const BUTTON = 'min-h-11 self-start rounded bg-blue-700 px-4 text-white disabled:opacity-50';
const FIELD = 'min-h-11 rounded border border-gray-400 px-4';

const TONE: Readonly<Record<NonNullable<AutoMerge['state']>, Tone>> = {
  waiting: 'warn',
  merging: 'busy',
  merged: 'good',
  stopped: 'bad',
};

/** Whether the row shows the line (module comment). */
export const shownLine = (autoMerge: AutoMerge, held?: AutoMergeHeld): boolean =>
  autoMerge.setting !== 'inherit' || autoMerge.effective || autoMerge.state !== null || held !== undefined;

type Stopped = Exclude<AutoMergeHeld, { readonly kind: 'rules_release' }>;

/** Who set the pull request `off`, by name, and when; a support person reads only that it was set in another workgroup.
 *  Or since when its task is closed (module comment). */
function HeldBy({ org, held }: { readonly org: string; readonly held: Stopped }) {
  const { t, locale } = useI18n();
  // read once: it only decides whether the time needs its date
  const now = useNow(false);
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const time = formatClock(Date.parse(held.at), { locale, timeZone: localTimeZone(), now });
  const words =
    held.kind === 'task_closed'
      ? t('pulls.auto-merge.held.task_closed', { time })
      : held.by === null
        ? t('pulls.auto-merge.held.off.elsewhere', { time })
        : t(held.via === 'session' ? 'pulls.auto-merge.held.off.session' : 'pulls.auto-merge.held.off', {
            name: personName(t, directory, held.by),
            time,
          });
  return (
    <span
      className="min-w-0 text-gray-700 [overflow-wrap:anywhere]"
      data-testid="pulls.auto-merge.held"
      data-held={held.kind}
      data-by={held.kind === 'off' ? (held.by ?? '') : undefined}
      data-via={held.kind === 'off' ? (held.via ?? '') : undefined}
    >
      {words}
    </span>
  );
}

/** In the row's "Details": whose link is set `off`, the last reason the hub stored before, or the command that releases
 *  the rules documents of exactly this commit (module comment). Nothing where the line says all of it. */
function HeldDetails({ link, held }: { readonly link: PullLink; readonly held: AutoMergeHeld }) {
  const { t } = useI18n();
  if (held.kind === 'rules_release') {
    // a row without its address names no repository, so no command
    if (link.pull === null || link.autoMerge?.reason !== 'rules_release') return null;
    const command = releaseCommand(link.pull, held.headSha);
    return (
      <div className="flex min-w-0 flex-col gap-1" data-testid="pulls.auto-merge.release">
        <p>{t('pulls.auto-merge.release')}</p>
        <div className="flex min-w-0 items-center gap-2">
          <code className="min-w-0 rounded bg-gray-100 px-2 py-1 text-xs [overflow-wrap:anywhere]">{command}</code>
          <CopyButton
            icon
            text={command}
            label={t('pulls.auto-merge.release.copy')}
            title={t('pulls.auto-merge.release.copy')}
            status={{ copied: t('pulls.auto-merge.release.copied'), failed: t('pulls.auto-merge.release.failed') }}
            resetMs={COPIED_MS}
            testId="pulls.auto-merge.release.copy"
          />
        </div>
      </div>
    );
  }
  return (
    <>
      {held.kind === 'off' && held.link !== 'own' && (
        <p data-testid="pulls.auto-merge.held.link" data-link={held.link}>
          {t(`pulls.auto-merge.held.link.${held.link}`)}
        </p>
      )}
      {held.reason !== null && (
        <p data-testid="pulls.auto-merge.held.last" data-reason={held.reason}>
          {t('pulls.auto-merge.held.last', { reason: t(`pulls.auto-merge.reason.${held.reason}`) })}
        </p>
      )}
    </>
  );
}

/** The words of the line: the state alone ("Auto-merge: waiting") and the whole line with its reason, when the hub
 *  names one the row does not say already (`said`; null: none), and what comes next where the reason has a next step
 *  (`hasNextStep`). */
function useLineWords(
  autoMerge: AutoMerge,
  said: string | null,
): { readonly short: string; readonly full: string | null } {
  const { t } = useI18n();
  const state =
    autoMerge.state === null
      ? t(`pulls.auto-merge.setting.${autoMerge.setting}`)
      : t(`pulls.auto-merge.state.${autoMerge.state}`);
  const reason =
    autoMerge.classReason === null
      ? t(`pulls.auto-merge.reason.${autoMerge.reason}`)
      : t('pulls.auto-merge.reason.not_eligible.why', {
          why: t(`pulls.auto-merge.class-reason.${autoMerge.classReason}`),
        });
  const short = t('pulls.auto-merge.line', { state });
  if (autoMerge.reason === null || autoMerge.reason === said) return { short, full: null };
  const line = t('pulls.auto-merge.line.reason', { state, reason });
  if (!hasNextStep(autoMerge)) return { short, full: line };
  const next = t(`pulls.auto-merge.next.${autoMerge.reason}`);
  return { short, full: t('pulls.auto-merge.line.next', { line, next }) };
}

function AutoMergeLine({
  org,
  autoMerge,
  held,
  said,
}: {
  readonly org: string;
  readonly autoMerge: AutoMerge;
  readonly held: AutoMergeHeld | undefined;
  readonly said: string | null;
}) {
  const { t } = useI18n();
  const { short, full } = useLineWords(autoMerge, said);
  const tone = autoMerge.state === null ? 'neutral' : TONE[autoMerge.state];
  const code = autoMerge.state ?? autoMerge.setting;
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm"
      data-testid="pulls.auto-merge"
      data-setting={autoMerge.setting}
      data-effective={String(autoMerge.effective)}
      data-reason={autoMerge.reason ?? ''}
      data-class-reason={autoMerge.classReason ?? ''}
    >
      {full === null ? (
        <StateLabel label={short} tone={tone} code={code} testId="pulls.auto-merge.state" wrap />
      ) : (
        <>
          {/* the state with its reason is a sentence: from `sm` on the row says it whole (wrapping, never sideways);
              a phone's row says the state alone and its "Details" the whole sentence (`AutoMergeReason`, calm pages
              C2 and C6: ten rows of the landing page within three screens) */}
          <span className="min-w-0 max-w-full max-sm:hidden">
            <StateLabel label={full} tone={tone} code={code} testId="pulls.auto-merge.state" wrap />
          </span>
          <span className="min-w-0 max-w-full sm:hidden">
            <StateLabel label={short} tone={tone} code={code} testId="pulls.auto-merge.state.short" wrap />
          </span>
        </>
      )}
      {held !== undefined && held.kind !== 'rules_release' && <HeldBy org={org} held={held} />}
      {autoMerge.detail !== null && <AutoMergeDetailText detail={autoMerge.detail} />}
      {autoMerge.refusals > 0 && (
        <span className="text-gray-700" data-testid="pulls.auto-merge.refusals">
          {t('pulls.auto-merge.refusals', { count: autoMerge.refusals })}
        </span>
      )}
    </div>
  );
}

/** In the row's "Details" of a phone: the whole line with its reason, which the phone's row says by its state alone
 *  (`AutoMergeLine`); nothing where the hub names no reason or from `sm` on, where the row says it whole. */
function AutoMergeReason({ autoMerge, said }: { readonly autoMerge: AutoMerge; readonly said: string | null }) {
  const { full } = useLineWords(autoMerge, said);
  if (full === null) return null;
  return (
    <p className="[overflow-wrap:anywhere] sm:hidden" data-testid="pulls.auto-merge.reason">
      {full}
    </p>
  );
}

/** What the hub knows about a reason without facts of the head (ADR-1316 P5), exactly as it answered (`ReadDetail`). */
function AutoMergeDetailText({ detail }: { readonly detail: AutoMergeDetail }) {
  return <ReadDetailText detail={detail} testId="pulls.auto-merge.detail" />;
}

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'saving' }
  | { readonly kind: 'saved' }
  | { readonly kind: 'invalid'; readonly field: keyof ConditionsInput }
  | { readonly kind: 'failed'; readonly code: string };

function Settings({ link }: { readonly link: PullLink }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const ids = { setting: useId(), approvals: useId(), checks: useId(), quiet: useId() };
  const current = link.autoMerge;
  const [setting, setSetting] = useState<AutoMergeSetting>(current?.setting ?? 'inherit');
  const [input, setInput] = useState<ConditionsInput>(inputOf(current?.conditions ?? null));
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const edit = (next: Partial<ConditionsInput>) => {
    setInput({ ...input, ...next });
    setStatus({ kind: 'idle' });
  };
  const save = async () => {
    const parsed = conditionsOf(input);
    if (!parsed.ok) {
      setStatus({ kind: 'invalid', field: parsed.field });
      return;
    }
    setStatus({ kind: 'saving' });
    try {
      await setAutoMerge(app.tasks, link, setting, parsed.conditions);
      setStatus({ kind: 'saved' });
    } catch (caught) {
      setStatus({ kind: 'failed', code: sendErrorCode(caught) });
    }
  };
  const invalid = (field: keyof ConditionsInput) =>
    status.kind === 'invalid' && status.field === field ? (
      <p role="alert" className="text-sm text-red-800" data-testid={`pulls.auto-merge.invalid.${field}`}>
        {t(`pulls.auto-merge.invalid.${field}`)}
      </p>
    ) : null;
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="pulls.auto-merge.form">
      <InfoRow
        info={
          <Info topic={t('pulls.auto-merge.setting.label')} testId="pulls.auto-merge.info">
            {t('pulls.auto-merge.intro')}
          </Info>
        }
      >
        <label htmlFor={ids.setting} className="font-medium">
          {t('pulls.auto-merge.setting.label')}
        </label>
      </InfoRow>
      <select
        id={ids.setting}
        className={FIELD}
        value={setting}
        onChange={(event) => {
          setSetting(event.target.value as AutoMergeSetting);
          setStatus({ kind: 'idle' });
        }}
        data-testid="pulls.auto-merge.setting"
      >
        {AUTO_MERGE_SETTINGS.map((value) => (
          <option key={value} value={value}>
            {t(`pulls.auto-merge.choice.${value}`)}
          </option>
        ))}
      </select>
      <p className="font-medium">{t('pulls.auto-merge.conditions')}</p>
      <label htmlFor={ids.approvals}>{t('pulls.auto-merge.approvals')}</label>
      <input
        id={ids.approvals}
        className={FIELD}
        inputMode="numeric"
        value={input.approvals}
        onChange={(event) => edit({ approvals: event.target.value })}
        data-testid="pulls.auto-merge.approvals"
      />
      {invalid('approvals')}
      <label htmlFor={ids.checks}>{t('pulls.auto-merge.checks')}</label>
      <textarea
        id={ids.checks}
        className={`${FIELD} min-h-20 py-2 font-mono`}
        value={input.checks}
        spellCheck={false}
        onChange={(event) => edit({ checks: event.target.value })}
        data-testid="pulls.auto-merge.checks"
      />
      {invalid('checks')}
      <label htmlFor={ids.quiet}>{t('pulls.auto-merge.quiet')}</label>
      <input
        id={ids.quiet}
        className={FIELD}
        inputMode="numeric"
        value={input.quietMinutes}
        onChange={(event) => edit({ quietMinutes: event.target.value })}
        data-testid="pulls.auto-merge.quiet"
      />
      {invalid('quietMinutes')}
      <button
        type="button"
        className={BUTTON}
        disabled={status.kind === 'saving'}
        onClick={() => void save()}
        data-testid="pulls.auto-merge.save"
      >
        {t('pulls.auto-merge.save')}
      </button>
      {status.kind === 'saved' && (
        <p role="status" className="text-green-800" data-testid="pulls.auto-merge.saved">
          {t('pulls.auto-merge.saved')}
        </p>
      )}
      {status.kind === 'failed' && (
        <p role="alert" className="text-red-800" data-testid="pulls.auto-merge.failed" data-code={status.code}>
          {error(status.code).title}
        </p>
      )}
    </div>
  );
}

/** The line and, for writers, the settings of a link whose pull request is known (module comment); `part` names one
 *  of them (the calm row shows the line on its second line and the settings in its details, ADR-796). `said`: the
 *  reason the row says already of the pull request itself (its unknown state); the line does not repeat it. */
export function AutoMergeBlock({
  org,
  link,
  writer,
  part,
  said,
}: {
  readonly org: string;
  readonly link: PullLink;
  readonly writer: boolean;
  readonly part: 'line' | 'settings';
  readonly said: string | null;
}) {
  const { t } = useI18n();
  const { autoMerge, autoMergeHeld: held } = link;
  const line = autoMerge !== undefined && shownLine(autoMerge, held);
  return (
    <>
      {part === 'line' && line && <AutoMergeLine org={org} autoMerge={autoMerge} held={held} said={said} />}
      {part === 'settings' && line && <AutoMergeReason autoMerge={autoMerge} said={said} />}
      {part === 'settings' && line && held !== undefined && <HeldDetails link={link} held={held} />}
      {part === 'settings' && writer && link.pull !== null && endedOf(link) === null && (
        <Disclosure summary={t('pulls.auto-merge.open')} testId="pulls.auto-merge.settings">
          <Settings link={link} />
        </Disclosure>
      )}
    </>
  );
}
