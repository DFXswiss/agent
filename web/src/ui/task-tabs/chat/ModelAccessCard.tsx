// The card that starts the missing model access (rule E-05, ADR-079 section 4): when the task's main session failed
// with `model_access_unavailable`, its owner sees in the chat a card that leads to the connection of a
// subscription of either provider, or of an API key when only that continues the task: it is pinned to one, or it has
// no pin and its owner prefers the API key (the page "Model access" of the category "AI subscriptions", 06-web.md
// section 8.2, ADR-642). The hub continues the task by itself once a model credential that serves it is stored; nobody
// repeats the instruction. An owner whose settings allow DFX access alone is asked to choose another access instead: no
// login continues that task. For a hosted orchestrator that an organization serves (`serving_org_id`) the card leads to
// the subscriptions instead: only a login of that organization's continues it. Others see that the owner has been asked.
//
// The tab "Claude Code" (`look="claude"`) draws it as Claude Code draws a notice that needs attention: `●` and the
// text in its warning colour, the link below `⎿`.
import { Link } from 'react-router-dom';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { accessPage, askedAccess, type AskedAccess, CONNECT_KEY, missesAccess } from '../../../core/tasks/combination';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Branch, Bullet, LINE_BUTTON } from '../terminal/look';
import { CLAUDE } from '../terminal/theme';
import type { Look } from './Timeline';

const ASK_KEY: Readonly<Record<AskedAccess, string>> = {
  subscription: 'task.chat.model-access.owner',
  api_key: 'task.chat.model-access.owner.key',
  platform: 'task.chat.model-access.owner.platform',
  organization: 'task.chat.model-access.owner.organization',
};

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
  const { app } = useAppEnv();
  const settings = useStore((state) => state.me.profile?.settings, app.store);
  // a task pinned to a combination says so with `combination_unavailable` (`missesAccess`), for either agent program;
  // what its combination is missing is explained in the task's head (`TaskCombination`), this card is the way out of it
  if (main?.row.state !== 'failed' || !missesAccess(task, main.row)) return null;
  const owner = userId === task.owner_id;
  const asked = askedAccess(task, owner ? settings : null);
  const text = t(owner ? ASK_KEY[asked] : 'task.chat.model-access.other');
  const connect = t(CONNECT_KEY[asked]);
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
              to={accessPage(asked)}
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
          to={accessPage(asked)}
          data-testid="chat.model-access.connect"
        >
          {connect}
        </Link>
      )}
    </div>
  );
}
