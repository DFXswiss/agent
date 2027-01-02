// A platform operation in the tab "Claude Code" (06-web.md sections 5.2 and 5.4): the operation is the platform's own,
// so it takes the form Claude Code gives a tool call – `● Type(subject)`, the bullet green once it succeeded, red when
// it failed, was rejected or denied, dim while it runs; the head links the operation's details – and below it `⎿` lines
// in Claude Code's secondary colour: the state and who triggered it, the result facts with their links, the first ten
// listed issues or pull requests, a read issue with its first ten comments ("Show all" leads to the rest), the original of a duplicate, the error in red. A test run's summary with its log is
// the run's own item `test.run` (rule E-61, ADR-642 section 3). The data is the operation card's
// (`chat-items/operation/Card.tsx`, `useOperationView`).
import { Link } from 'react-router-dom';
import { goneParts } from '../../../core/operations/parts';
import type { IssueContent, Listing, ListEntry } from '../../../core/operations/view';
import { LINK_REL } from '../../../core/chat/links';
import { useI18n } from '../../i18n';
import { TriggeredBy } from '../../task-tabs/people';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { HTTPS_ONLY, LinkedText } from '../../task-tabs/chat/LinkedText';
import {
  AllLabels,
  FactItem,
  operationLink,
  ResultAddress,
  resultLink,
  useOperationView,
  useTypeLabel,
} from '../../chat-items/operation/Card';
import { useTaskPages } from '../../task-pages';
import { Branch, Bullet, LINE_BUTTON } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';
import { FoldedLines } from './common';
import '../../../core/i18n/lazy/calm';

const STATE_COLOR: Readonly<Record<string, string>> = {
  succeeded: CLAUDE.success,
  failed: CLAUDE.error,
  rejected: CLAUDE.error,
  denied: CLAUDE.error,
};

/** The bullet colour of an operation in `state`. */
export const operationColor = (state: string): string => STATE_COLOR[state] ?? CLAUDE.inactive;

/** "#12 Title (closed) (draft) label …" of a listed or read issue or pull request. */
function Entry({ entry }: { readonly entry: ListEntry }) {
  const { t } = useI18n();
  return (
    <>
      {entry.href === undefined ? (
        `#${entry.number}`
      ) : (
        <a
          className="hover:underline"
          style={{ color: CLAUDE.permission }}
          href={entry.href}
          target="_blank"
          rel={LINK_REL}
        >
          {`#${entry.number}`}
        </a>
      )}{' '}
      <span data-testid="operation.entry.title">{entry.title}</span>
      {entry.state === 'closed' && (
        <span
          style={{ color: CLAUDE.inactive }}
          data-testid="operation.entry.state"
        >{` (${t('operations.value.closed')})`}</span>
      )}
      {entry.draft && (
        <span
          style={{ color: CLAUDE.inactive }}
          data-testid="operation.entry.draft"
        >{` (${t('operations.draft')})`}</span>
      )}
      {entry.labels.slice(0, OVERVIEW_LIMIT).map((label) => (
        <span key={label} style={{ color: CLAUDE.inactive }} data-testid="operation.entry.label">{` ${label}`}</span>
      ))}
      <AllLabels entry={entry} className="ml-[1ch] underline" />
    </>
  );
}

/** "Show all" below the first ten entries of what an operation answered with. */
function ShowAll({ to, testId }: { readonly to: string; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <Branch first={false}>
      <Link className={`${LINE_BUTTON} inline-block`} to={to} data-testid={`${testId}.show-all`}>
        {t('calm.overview.show-all.more')}
      </Link>
    </Branch>
  );
}

function ListingLines({ listing, all }: { readonly listing: Listing; readonly all: string }) {
  const { t } = useI18n();
  return (
    <div data-testid="operation.listing" data-kind={listing.kind}>
      {listing.entries.length === 0 && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.listing.empty">
          {t(`operations.listing.empty.${listing.kind}`)}
        </Branch>
      )}
      {listing.entries.slice(0, OVERVIEW_LIMIT).map((entry) => (
        <Branch key={entry.number} first={false} testId="operation.entry">
          <Entry entry={entry} />
          {entry.author !== null && <span style={{ color: CLAUDE.inactive }}>{` ${entry.author}`}</span>}
        </Branch>
      ))}
      {listing.entries.length > OVERVIEW_LIMIT && <ShowAll to={all} testId="operation.listing" />}
      {listing.nextPage !== null && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.listing.next">
          {t('operations.listing.next', { page: listing.nextPage })}
        </Branch>
      )}
      {listing.truncated && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.truncated">
          {t('operations.truncated')}
        </Branch>
      )}
    </div>
  );
}

function IssueLines({ issue, all }: { readonly issue: IssueContent; readonly all: string }) {
  const { t } = useI18n();
  const about = [
    issue.author,
    issue.stateReason === null ? null : t(`operations.value.${issue.stateReason}`),
    issue.pullRequest ? t('operations.issue.pull-request') : null,
  ].filter((part): part is string => part !== null);
  const comments = issue.comments
    .slice(0, OVERVIEW_LIMIT)
    .flatMap((comment) => [
      `${comment.author ?? '?'}${comment.createdAt === null ? '' : ` ${comment.createdAt.slice(0, 10)}`}`,
      ...comment.body.split('\n'),
    ]);
  return (
    <div data-testid="operation.issue" data-number={issue.number}>
      <Branch first={false}>
        <Entry entry={issue} />
      </Branch>
      {about.length > 0 && (
        <Branch first={false} color={CLAUDE.inactive}>
          {about.join(' · ')}
        </Branch>
      )}
      {issue.body !== null && issue.body !== '' && (
        <Branch first={false} testId="operation.issue.body">
          <LinkedText text={issue.body} schemes={HTTPS_ONLY} />
        </Branch>
      )}
      <Branch first={false} color={CLAUDE.inactive} testId="operation.issue.comments-count">
        {t('operations.issue.comments', { shown: issue.comments.length, total: issue.commentsTotal ?? '?' })}
      </Branch>
      {comments.length > 0 && <FoldedLines lines={comments} testId="operation.issue.comments" first={false} />}
      {issue.comments.length > OVERVIEW_LIMIT && <ShowAll to={all} testId="operation.issue" />}
      {issue.commentsNextPage !== null && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.issue.next">
          {t('operations.issue.next', { page: issue.commentsNextPage })}
        </Branch>
      )}
      {issue.truncated && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.truncated">
          {t('operations.truncated')}
        </Branch>
      )}
    </div>
  );
}

export function ClaudeOperation({
  org,
  wg,
  task,
  operation,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly operation: string;
}) {
  const { t, error } = useI18n();
  const typeLabel = useTypeLabel();
  const view = useOperationView(wg, task, operation);
  const all = resultLink(useTaskPages(org, task), view.id);
  const gone = goneParts(view);
  return (
    <div data-testid="operation.card" data-operation={view.id} data-type={view.type} data-state={view.state}>
      <Bullet color={operationColor(view.state)}>
        <Link className="hover:underline" to={operationLink(org, task, operation)} data-testid="operation.open">
          <b data-testid="operation.type">{typeLabel(view.type)}</b>
          {view.subject !== null && <span data-testid="operation.subject">{`(${view.subject})`}</span>}
        </Link>
      </Bullet>
      <Branch color={CLAUDE.inactive}>
        <span data-testid="operation.state" data-state={view.state}>
          {t(`operations.state.${view.state}`)}
        </span>
        {view.type === 'task.set_title' && (
          <span data-testid="operation.renamed">{` · ${t('operations.renamed')}`}</span>
        )}
        {typeof view.row?.triggered_by === 'string' && ' · '}
        <TriggeredBy org={org} user={view.row?.triggered_by} testId="operation.triggered-by" />
      </Branch>
      {view.facts.length > 0 && (
        <ul className="pl-[5ch]" data-testid="operation.facts">
          {view.facts.map((fact) => (
            <FactItem key={`${fact.label} ${fact.text}`} fact={fact} org={org} />
          ))}
        </ul>
      )}
      <ResultAddress.Provider value={all}>
        {view.listing !== null && <ListingLines listing={view.listing} all={all} />}
        {view.issue !== null && <IssueLines issue={view.issue} all={all} />}
      </ResultAddress.Provider>
      {view.duplicateOf !== null && (
        <Branch first={false}>
          <Link
            className="hover:underline"
            to={operationLink(org, task, view.duplicateOf)}
            data-testid="operation.duplicate-of"
          >
            {t('operations.duplicate-of', { id: view.duplicateOf.slice(0, 8) })}
          </Link>
        </Branch>
      )}
      {view.errorCode !== null && (
        <Branch first={false} color={CLAUDE.error} testId="operation.error">
          <span data-code={view.errorCode}>{t('operations.error', { reason: error(view.errorCode).title })}</span>
        </Branch>
      )}
      {view.errorCode !== null && view.errorMessage !== null && (
        <Branch first={false} color={CLAUDE.error} testId="operation.error.message">
          {view.errorMessage}
        </Branch>
      )}
      {view.params.status === 'unverifiable' && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.params.unverifiable">
          {t('operations.params.unverifiable', { code: view.params.code })}
        </Branch>
      )}
      {view.result.status === 'unverifiable' && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.result.unverifiable">
          {t('operations.result.unverifiable', { code: view.result.code })}
        </Branch>
      )}
      {gone !== null && (
        <Branch first={false} color={CLAUDE.inactive} testId="operation.expired">
          {t(`operations.expired.${gone.which}`, { days: gone.days })}
        </Branch>
      )}
    </div>
  );
}
