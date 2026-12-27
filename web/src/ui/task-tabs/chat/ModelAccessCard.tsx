// The card that starts the missing model access (rule E-05, ADR-079 section 4): when the task's main session failed
// with `model_access_unavailable`, its owner sees in the chat a card that leads to the connection of a
// subscription of either provider, or of an API key when the task is pinned to one (the page "Model access" of the
// category "AI subscriptions", 06-web.md section 8.2, ADR-642). The hub continues the task by itself once a model
// credential that serves it is stored; nobody repeats the instruction. Others see that the owner has been asked.
//
// The tab "Claude Code" (`look="claude"`) draws it as Claude Code draws a notice that needs attention: `●` and the
// text in its warning colour, the link below `⎿`.
import { Link } from 'react-router-dom';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { missesAccess, taskCombination } from '../../../core/tasks/combination';
import { useI18n } from '../../i18n';
import { Branch, Bullet, LINE_BUTTON } from '../terminal/look';
import { CLAUDE } from '../terminal/theme';
import type { Look } from './Timeline';

export function ModelAccessCard({
  task,
  main,
  userId,
  look = 'chat',
}: {
  readonly task: TaskRow;
  readonly main: SessionEntry | null;
  readonly userId: string | null;
  readonly look?: Look;
}) {
  const { t } = useI18n();
  // a task pinned to a combination says so with `combination_unavailable` (`missesAccess`), for either agent program;
  // what its combination is missing is explained in the task's head (`TaskCombination`), this card is the way out of it
  if (main?.row.state !== 'failed' || !missesAccess(task, main.row)) return null;
  const owner = userId === task.owner_id;
  // only the pinned kind continues the task, so one pinned to an API key asks for a key, not for a subscription
  const key = taskCombination(task)?.access_kind === 'api_key';
  const ask = key ? 'task.chat.model-access.owner.key' : 'task.chat.model-access.owner';
  const text = t(owner ? ask : 'task.chat.model-access.other');
  const connect = t(key ? 'task.chat.model-access.connect.key' : 'task.chat.model-access.connect');
  if (look === 'claude')
    return (
      <div role="status" data-testid="chat.model-access">
        <Bullet color={CLAUDE.warning}>
          <span style={{ color: CLAUDE.warning }}>{text}</span>
        </Bullet>
        {owner && (
          <Branch>
            <Link
              className={LINE_BUTTON}
              style={{ color: CLAUDE.permission }}
              to="/subscriptions/access"
              data-testid="chat.model-access.connect"
            >
              {connect}
            </Link>
          </Branch>
        )}
      </div>
    );
  return (
    <div
      className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm"
      role="status"
      data-testid="chat.model-access"
    >
      <p>{text}</p>
      {owner && (
        <Link
          className="mt-2 inline-flex min-h-11 items-center underline"
          to="/subscriptions/access"
          data-testid="chat.model-access.connect"
        >
          {connect}
        </Link>
      )}
    </div>
  );
}
