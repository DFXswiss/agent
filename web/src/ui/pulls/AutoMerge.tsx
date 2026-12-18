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
// - for a person with write access to the workgroup, "Auto-merge settings" (closed until asked for, ADR-796 C6): on,
//   off or by default (the hub merges it once finished, if it is in a class of ADR-1276), the optional extra conditions (GitHub approvals, named
//   checks, a quiet time after the last push; decision D1) and the sentence that the platform never merges into staging or main nor a protected path.
//   Saving sends `PUT .../auto-merge` (`core/pulls/autoMerge.ts`) and shows the hub's answer.
import { useId, useState } from 'react';
import {
  AUTO_MERGE_SETTINGS,
  type AutoMerge,
  type AutoMergeDetail,
  type AutoMergeSetting,
  type ConditionsInput,
  conditionsOf,
  inputOf,
  READ_DETAIL_CODES,
  setAutoMerge,
} from '../../core/pulls/autoMerge';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import { useAppEnv } from '../shell/context';

const BUTTON = 'min-h-11 self-start rounded bg-blue-700 px-4 text-white disabled:opacity-50';
const FIELD = 'min-h-11 rounded border border-gray-400 px-4';

const TONE: Readonly<Record<NonNullable<AutoMerge['state']>, Tone>> = {
  waiting: 'warn',
  merging: 'busy',
  merged: 'good',
  stopped: 'bad',
};

/** Whether the row shows the line (module comment). */
export const shownLine = (autoMerge: AutoMerge): boolean =>
  autoMerge.setting !== 'inherit' || autoMerge.effective || autoMerge.state !== null;

/** The words of the line: the state alone ("Auto-merge: waiting") and the whole line with its reason, when the hub
 *  names one (null: none). */
function useLineWords(autoMerge: AutoMerge): { readonly short: string; readonly full: string | null } {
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
  return {
    short: t('pulls.auto-merge.line', { state }),
    full: autoMerge.reason === null ? null : t('pulls.auto-merge.line.reason', { state, reason }),
  };
}

export function AutoMergeLine({ autoMerge }: { readonly autoMerge: AutoMerge }) {
  const { t } = useI18n();
  const { short, full } = useLineWords(autoMerge);
  const tone = autoMerge.state === null ? 'neutral' : TONE[autoMerge.state];
  const code = autoMerge.state ?? autoMerge.setting;
  return (
    <div
      className="flex flex-wrap items-center gap-x-4 text-sm"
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
          <span className="max-sm:hidden">
            <StateLabel label={full} tone={tone} code={code} testId="pulls.auto-merge.state" wrap />
          </span>
          <span className="sm:hidden">
            <StateLabel label={short} tone={tone} code={code} testId="pulls.auto-merge.state.short" wrap />
          </span>
        </>
      )}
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
function AutoMergeReason({ autoMerge }: { readonly autoMerge: AutoMerge }) {
  const { full } = useLineWords(autoMerge);
  if (full === null) return null;
  return (
    <p className="[overflow-wrap:anywhere] sm:hidden" data-testid="pulls.auto-merge.reason">
      {full}
    </p>
  );
}

const isReadCode = (code: string): code is (typeof READ_DETAIL_CODES)[number] =>
  (READ_DETAIL_CODES as readonly string[]).includes(code);

/**
 * What the hub knows about a reason without facts of the head (ADR-1316 P5), exactly as it answered: the time its
 * reader reads again (in the user's zone, `useClock` of the release times), the period of its reconciliation, whose
 * read failed and what GitHub said - its code in words of the catalog (`READ_DETAIL_CODES`; the code itself only on
 * demand, as the title and `data-code` of the text, calm pages C8), the HTTP status, GitHub's own message and the
 * points left; the device's read without any cause says so. Nothing is computed; a detail without any of them shows
 * nothing.
 */
function AutoMergeDetailText({ detail }: { readonly detail: AutoMergeDetail }) {
  const { t } = useI18n();
  const clock = useClock();
  const parts: string[] = [];
  if (detail.resetAt !== undefined) {
    parts.push(t('pulls.auto-merge.detail.until', { time: clock(Date.parse(detail.resetAt)) }));
  }
  if (detail.reconcileSeconds !== undefined) {
    parts.push(t('pulls.auto-merge.detail.within', { seconds: detail.reconcileSeconds }));
  }
  if (detail.source !== undefined) parts.push(t(`pulls.auto-merge.detail.source.${detail.source}`));
  const code = detail.code;
  const said = [
    code === undefined ? undefined : t(`pulls.auto-merge.detail.code.${isReadCode(code) ? code : 'other'}`),
    detail.status === undefined ? undefined : `HTTP ${detail.status}`,
    detail.message === undefined ? undefined : `"${detail.message}"`,
    detail.remaining === undefined ? undefined : t('pulls.auto-merge.detail.remaining', { count: detail.remaining }),
  ].filter((part): part is string => part !== undefined);
  if (said.length > 0) parts.push(t('pulls.auto-merge.detail.github', { said: said.join(', ') }));
  // a runner before ADR-1316 P5 reports no cause of its failed read
  else if (detail.source === 'device') parts.push(t('pulls.auto-merge.detail.no-cause'));
  if (parts.length === 0) return null;
  return (
    <span
      className="text-gray-700"
      data-testid="pulls.auto-merge.detail"
      {...(code !== undefined && { title: code, 'data-code': code })}
    >
      {parts.join(' · ')}
    </span>
  );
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
      <p className="text-gray-700">{t('pulls.auto-merge.intro')}</p>
      <label htmlFor={ids.setting} className="font-medium">
        {t('pulls.auto-merge.setting.label')}
      </label>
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
 *  of them (the calm row shows the line on its second line and the settings in its details, ADR-796). */
export function AutoMergeBlock({
  link,
  writer,
  part,
}: {
  readonly link: PullLink;
  readonly writer: boolean;
  readonly part?: 'line' | 'settings';
}) {
  const { t } = useI18n();
  const autoMerge = link.autoMerge;
  return (
    <>
      {part !== 'settings' && autoMerge !== undefined && shownLine(autoMerge) && (
        <AutoMergeLine autoMerge={autoMerge} />
      )}
      {part === 'settings' && autoMerge !== undefined && shownLine(autoMerge) && (
        <AutoMergeReason autoMerge={autoMerge} />
      )}
      {part !== 'line' && writer && link.pull !== null && link.outcome === null && (
        <Disclosure summary={t('pulls.auto-merge.open')} testId="pulls.auto-merge.settings">
          <Settings link={link} />
        </Disclosure>
      )}
    </>
  );
}
