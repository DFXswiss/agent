// Claude Code item `operation.result` (06-web.md section 5.2): the end of an operation, drawn as Claude Code draws the
// end of a background task ("● Agent "…" finished · 0s"): `●` green, red or dim by the outcome and "Create pull request
// finished: Done", which links the operation's details. A body without its operation or status is a dim line with the
// code. The detailed transcript (Ctrl+O) puts the time above it.
import { Link } from 'react-router-dom';
import type { TimelineItem } from '../../core/chat/timeline';
import { isRecord } from '../../core/registry';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { operationLink, useTypeLabel } from '../chat-items/operation/Card';
import { hasOperation, useOperationItem } from '../chat-items/operation.params';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { Bullet, Meta } from '../task-tabs/terminal/look';
import { ClaudeMalformed } from './operation.params';
import { operationColor } from './parts/Operation';
import '../../core/i18n/lazy/operations';

function Result({ item }: ChatItemProps) {
  const timeline = item as TimelineItem;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const typeLabel = useTypeLabel();
  const found = useOperationItem(timeline);
  const type = useStore(
    (state) => (found === null ? null : (state.operations.rows[found.operation]?.type ?? null)),
    app.store,
  );
  const status = isRecord(timeline.body) && typeof timeline.body.status === 'string' ? timeline.body.status : null;
  if (!hasOperation(timeline) || status === null) return <ClaudeMalformed />;
  if (found === null) return null;
  return (
    <div data-testid="chat.operation-result" data-status={status}>
      <Meta at={timeline.at} who={null} />
      <Bullet color={operationColor(status)}>
        <Link className="hover:underline" to={operationLink(found.org, found.task, found.operation)}>
          {t('operations.result.row', {
            type: type === null ? t('operations.type.unknown') : typeLabel(type),
            state: t(`operations.state.${status}`),
          })}
        </Link>
      </Bullet>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'operation.result', Component: Result };
