// The browser session of `browser.state` (06-web.md section 5.4b, ADR-085 section 7) in the tab "Claude Code", a lazy
// chunk like the chat's card (`StateCard.tsx`): in the form Claude Code gives a tool call – `● Title`, the bullet green
// while the browser is open, red when it failed and dim otherwise – with `⎿` lines in the secondary colour: opened by
// a browser tool, the countdown to the 10 s target while it starts, the page, the number of actions, when its VM was
// ready and when it opened, and "Watch live" (or the record of a closed one). A body that does not follow the contract
// is a dim line with the code.
import { logTime } from '../../core/calm/time';
import './texts';
import { Link, useParams } from 'react-router-dom';
import { parseBrowserState } from '../../core/browser/shape';
import { browserStart } from '../../core/browser/sessions';
import type { TimelineItem } from '../../core/chat/timeline';
import { localTimeZone } from '../../core/i18n';
import { parseTime } from '../../core/encoding/time';
import type { ChatItemProps } from '../registries/chat-items';
import { useSeconds } from '../countdown/parts';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { ClaudeInvalid } from '../claude-items/workvm.run';
import { Branch, Bullet, LINE_BUTTON, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { useTaskOrg } from '../task-org';
import { useBrowserStateTitle } from './StateCard';

const COLOR: Readonly<Record<string, string>> = { open: CLAUDE.success, failed: CLAUDE.error };

export default function ClaudeState({ item }: ChatItemProps) {
  const { at, body, sessionId } = item as TimelineItem;
  const { t, locale } = useI18n();
  const seconds = useSeconds();
  const title = useBrowserStateTitle();
  const now = useNow(true);
  // the org of the shown task (its page, also at `/orchestrator`), else the route's
  const org = useTaskOrg(useParams().org);
  const state = parseBrowserState(body);
  if (state === null) return <ClaudeInvalid />;
  const closed = state.state === 'closed';
  const start = state.state === 'starting' ? browserStart(state, at, now) : null;
  const lines = [
    ...(state.implicit ? [t('browser.card.implicit')] : []),
    ...(start === null
      ? []
      : [t(start.overdue ? 'browser.card.overdue' : 'browser.card.starting', { seconds: seconds(start.elapsedMs) })]),
    ...(state.url !== null && state.url !== '' ? [`${t('browser.card.page')}: ${state.url}`] : []),
    [
      t('browser.card.actions', { count: state.actions }),
      ...(state.ready_ms === null ? [] : [t('browser.card.ready', { seconds: seconds(state.ready_ms) })]),
      ...(state.opened_at === null
        ? []
        : [
            `${t('browser.card.opened')} ${logTime(parseTime(state.opened_at), { locale, timeZone: localTimeZone(), now })}`,
          ]),
    ].join(' · '),
  ];
  return (
    <div data-testid="chat.browser.state" data-state={state.state} data-browser={state.browser_id}>
      <Meta at={at} who={null} />
      <Bullet color={COLOR[state.state] ?? CLAUDE.inactive}>
        <b data-testid="chat.browser.state.title">{title(state)}</b>
      </Bullet>
      {lines.map((line, index) => (
        <Branch key={line} first={index === 0} color={CLAUDE.inactive}>
          {line}
        </Branch>
      ))}
      {sessionId !== null && org !== undefined && (
        <Branch first={false}>
          <Link
            className={LINE_BUTTON}
            style={{ color: CLAUDE.permission }}
            to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(sessionId)}?tab=browser`}
            data-testid={closed ? 'browser.record.open' : 'browser.watch'}
          >
            {t(closed ? 'browser.record.open' : 'browser.watch')}
          </Link>
        </Branch>
      )}
    </div>
  );
}
