// The card that starts the missing model access (rule E-05, ADR-079 section 4): when the task's main session failed
// because it had no access - `model_access_unavailable`, or `combination_unavailable` with the detail `credential` of a
// task pinned to a combination of either agent program - its owner sees in the chat a card that names the access to
// connect (`missingAccess`) and leads to it (the page "Model access" of the category "AI subscriptions", 06-web.md
// section 8.2, ADR-642). The hub continues the task by itself once that credential is stored; nobody repeats the
// instruction. Others see that the owner has been asked. What a pinned combination is missing is explained in the
// task's head (`TaskCombination`); this card is the way out of it.
//
// The tab "Claude Code" (`look="claude"`) draws it as Claude Code draws a notice that needs attention: `●` and the
// text in its warning colour, the link below `⎿`.
import { Link } from 'react-router-dom';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { missingAccess } from '../../../core/tasks/combination';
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
  if (main?.row.state !== 'failed') return null;
  const kind = missingAccess(task, main.row);
  if (kind === null) return null;
  const owner = userId === task.owner_id;
  const access = t(`credentials-shell.kind.${kind}`);
  const text = owner ? t('task.chat.model-access.owner', { access }) : t('task.chat.model-access.other');
  const connect = t('task.chat.model-access.connect', { access });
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
