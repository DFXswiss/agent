// The next step of an entry of the situation view, without opening the task (06-web.md section 4.0, ADR-076 section 8;
// E-05: the next step, never only an explanation). Only for users who may write in the task's workgroup:
//
// - `question`: the agent's question (opened and verified in the browser; plain text, its URLs as links) and an
//   answer field (a follow-up prompt);
// - `approval`: the question, an optional comment and "Approve" / "Decline" (a prompt starting with `Approved.` /
//   `Declined.`);
// - `connection_missing`: "Connect GitHub" (the settings); `model_access_missing`: the model settings,
//   named by the access that continues the task;
// - `device_missing`: "Assign a computer" for those who may (an admin, any writer of a private org), else who can;
// - `credit_empty`: the operator sets the balance, "Continue" once it is set;
// - `quota_choice` (ADR-081 section 5): "Continue with DFX access" (the task's consent, `POST
//   /v1/tasks/{task}/model-consent`) and, for the task's owner only, "Always" (the setting `fallback.own_to_dfx`);
//   without an answer the task continues by itself on the own subscription at its release;
// - `device_failed` offers nothing: the task continues on another computer by itself (rule E-78 point 6);
// - `session_failed`, `guest_error`, `device_unreachable`, `no_capacity`: "Try again" (the newest prompt again);
// - `urgency_hold` (ADR-1148, next step `urgency`): that it continues by itself and that a higher urgency on the task
//   lifts the pause at once when the quota reaches its threshold, and `urgent` always does.
//
// Prompts go through the chat's send code (the sealed prompt is kept for a retry after a lost answer). The entry
// leaves its group when the hub's live frame says so.
import { useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { loadQuestion } from '../../../core/attention/load';
import { type Action, approvalText, CONTINUE, questionReasonKey, selectQuestion } from '../../../core/attention/view';
import { sendPrompt } from '../../../core/chat/actions';
import { allowDfxAlways, allowDfxForTask } from '../../../core/credentials/model';
import type { AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { accessPage, askedAccess, CONNECT_KEY } from '../../../core/tasks/combination';
import { isReviewRunning, retryPrompt, sendable, sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { LinkedText } from '../../task-tabs/chat/LinkedText';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/model';

const BUTTON = 'min-h-11 rounded px-4 disabled:opacity-50';
const PRIMARY = `${BUTTON} bg-blue-700 text-white`;
const SECONDARY = `${BUTTON} border border-gray-300`;
const LINK = 'flex min-h-11 items-center rounded border border-gray-300 px-4';

/** `review`: the task is a running review of a release, which takes no message. */
type Status =
  { kind: 'idle' } | { kind: 'sending' } | { kind: 'sent' } | { kind: 'error'; code: string; review: boolean };

/** The agent's question of a `question` / `approval` record, opened in the browser (also for readers of the task
 *  page, who get no answer field below its head: `ui/screens/task/glance/TaskGlance.tsx`). */
export function Question({ task, row }: { readonly task: TaskRow; readonly row: AttentionRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [select] = useState(() => selectQuestion(task.wg_id, row));
  const question = useStore(select, app.store);
  useEffect(() => {
    if (row.ref_id !== null) loadQuestion(app.tasks, task, row.ref_id).catch(() => undefined);
  }, [app, task, row.ref_id]);
  return (
    <blockquote
      className="whitespace-pre-wrap rounded border-l-4 border-blue-300 bg-blue-50 px-4 py-2 text-sm"
      data-testid="attention.question"
      data-status={question.status}
    >
      {question.status === 'verified' && <LinkedText text={question.text} />}
      {question.status === 'verified' && question.reason !== null && (
        <p className="mt-1 text-xs text-gray-700" data-testid="attention.question.reason">
          {t(questionReasonKey(question.reason))}
        </p>
      )}
      {question.status === 'verified' && question.reason === 'sign_in' && task.main_session_id !== null && (
        // a sign-in mostly waits in the session's platform browser: its page has the button that takes the screen over
        <Link
          className="inline-flex min-h-11 items-center text-blue-800 underline"
          to={`/o/${encodeURIComponent(task.org_id)}/s/${encodeURIComponent(task.main_session_id)}?tab=browser`}
          data-testid="attention.question.browser"
        >
          {t('attention.question.browser')}
        </Link>
      )}
      {question.status === 'missing' && <span className="text-gray-600">{t('attention.question.loading')}</span>}
      {question.status === 'unverifiable' && (
        <span className="text-gray-600">{t('attention.question.unverifiable', { code: question.code })}</span>
      )}
    </blockquote>
  );
}

export function Actions({
  org,
  task,
  row,
  action,
  assign,
  owner,
}: {
  readonly org: string;
  readonly task: TaskRow;
  readonly row: AttentionRow;
  readonly action: Action;
  /** The user may assign a computer to the task's workgroup. */
  readonly assign: boolean;
  /** The user owns the task (only the owner's own setting can say "always"). */
  readonly owner: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const fieldId = useId();
  const [text, setText] = useState('');
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const [always, setAlways] = useState(false);
  const sending = status.kind === 'sending';
  const run = async (send: () => Promise<unknown>) => {
    setStatus({ kind: 'sending' });
    try {
      await send();
      setText('');
      setStatus({ kind: 'sent' });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure), review: isReviewRunning(failure) });
    }
  };
  const prompt = (value: string) => run(() => sendPrompt(app.tasks, task, value));
  const settings = useStore((state) => state.me.profile?.settings, app.store);
  // the access the task's card in the chat asks for (`ModelAccessCard`)
  const asked = askedAccess(task, owner ? settings : null);
  const devices = `/o/${encodeURIComponent(org)}/devices`;
  return (
    <div className="flex flex-col gap-2 px-2 pb-2" data-testid="attention.actions">
      {(action === 'answer' || action === 'approve') && <Question task={task} row={row} />}
      {action === 'answer' && (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!sending && sendable(text)) void prompt(text);
          }}
        >
          <label htmlFor={fieldId} className="text-sm">
            {t('attention.answer.label')}
          </label>
          <textarea
            id={fieldId}
            className="min-h-20 w-full rounded border border-gray-300 p-2"
            value={text}
            onChange={(event) => setText(event.target.value)}
            disabled={sending}
            data-testid="attention.answer"
          />
          <button
            type="submit"
            className={`${PRIMARY} self-start`}
            disabled={sending || !sendable(text)}
            data-testid="attention.answer.send"
          >
            {t('attention.answer.send')}
          </button>
        </form>
      )}
      {action === 'approve' && (
        <div className="flex flex-col gap-2">
          <label htmlFor={fieldId} className="text-sm">
            {t('attention.comment.label')}
          </label>
          <textarea
            id={fieldId}
            className="min-h-16 w-full rounded border border-gray-300 p-2"
            value={text}
            onChange={(event) => setText(event.target.value)}
            disabled={sending}
            data-testid="attention.comment"
          />
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={PRIMARY}
              disabled={sending}
              onClick={() => void prompt(approvalText(true, text))}
              data-testid="attention.approve"
            >
              {t('attention.approve')}
            </button>
            <button
              type="button"
              className={SECONDARY}
              disabled={sending}
              onClick={() => void prompt(approvalText(false, text))}
              data-testid="attention.decline"
            >
              {t('attention.decline')}
            </button>
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {action === 'connect' && (
          <Link className={LINK} to="/settings/connections" data-testid="attention.connect">
            {t('attention.connect')}
          </Link>
        )}
        {action === 'model' && (
          <Link className={LINK} to={accessPage(asked)} data-testid="attention.model">
            {t(asked === 'subscription' ? 'attention.model' : CONNECT_KEY[asked])}
          </Link>
        )}
        {action === 'assign' &&
          (assign ? (
            <Link className={LINK} to={devices} data-testid="attention.assign">
              {t('attention.assign')}
            </Link>
          ) : (
            <p className="text-sm text-gray-700" data-testid="attention.assign.hint">
              {t('attention.assign.hint')}
            </p>
          ))}
        {action === 'continue' && (
          <>
            <p className="text-sm text-gray-700" data-testid="attention.credit">
              {t('attention.credit.hint')}
            </p>
            <button
              type="button"
              className={SECONDARY}
              disabled={sending}
              onClick={() => void prompt(CONTINUE)}
              data-testid="attention.continue"
            >
              {t('attention.continue')}
            </button>
          </>
        )}
        {action === 'consent' && (
          <>
            <p className="w-full text-sm text-gray-700" data-testid="attention.consent.hint">
              {t('model.consent.hint')}
            </p>
            <button
              type="button"
              className={PRIMARY}
              disabled={sending}
              onClick={() => void run(() => allowDfxForTask(app.tasks, task.task_id))}
              data-testid="attention.consent"
            >
              {t('model.consent')}
            </button>
            {owner && (
              <button
                type="button"
                className={SECONDARY}
                disabled={sending || always}
                onClick={() =>
                  void run(async () => {
                    await allowDfxAlways(app.tasks, locale);
                    setAlways(true);
                  })
                }
                data-testid="attention.consent.always"
              >
                {t('model.consent.always')}
              </button>
            )}
            {owner && (
              <p className="w-full text-xs text-gray-600" data-testid="attention.consent.always.hint">
                {t(always ? 'model.consent.always.saved' : 'model.consent.always.hint')}
              </p>
            )}
          </>
        )}
        {action === 'urgency' && (
          // held by its urgency (ADR-1148): nothing to press here – it continues by itself, and its urgency is raised
          // on the task, which the entry's title links to
          <p className="text-sm text-gray-700" data-testid="attention.urgency">
            {t('attention.urgency.hint')}
          </p>
        )}
        {action === 'retry' && (
          <button
            type="button"
            className={SECONDARY}
            disabled={sending}
            onClick={() => void run(() => retryPrompt(app.tasks, task))}
            data-testid="attention.retry"
          >
            {t('attention.retry')}
          </button>
        )}
      </div>
      {status.kind === 'sent' && (
        <p role="status" className="text-sm text-green-800" data-testid="attention.sent">
          {t('attention.sent')}
        </p>
      )}
      {status.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="attention.error" data-code={status.code}>
          {status.review ? t('task.review_running') : error(status.code).title}
        </p>
      )}
    </div>
  );
}
