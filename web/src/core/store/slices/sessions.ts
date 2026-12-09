// Slice `sessions` (06-web.md sections 5.3 and 5.5): the load state of the session detail (`GET /v1/sessions/{id}`).
// The session rows and transitions themselves live in the `tasks` slice (one source of session state, decision
// WEB-04 19); this slice adds what only the detail answers: the IDs of the children (the hub lists at most ten) and the
// Claude subscriptions that served the session (`subscriptions`, ADR-103 section 5; null from an older hub, and from an
// answer whose block is malformed - the rest of the answer stays usable).
// `loadSession` stores the row, then loads the session's task (title, sibling and child rows). The reader of the
// subscriptions lives in the consumption module, which only the screens need: it is imported on demand, so the slice of
// the first load does not pull it into the initial JavaScript (budget of build/budget.ts).
import type { AccessDecision, SessionSubscriptions } from '../../consumption/consumption';
import { HubError } from '../../net/signedFetch';
import { isRecord } from '../../registry';
import type { TasksContext } from '../../tasks/pull';
import { loadTask, sendErrorCode } from '../../tasks/send';
import type { Slice, Store } from '../store';
import { isSessionRow, isTransition, putSession, type SessionRow } from './tasks';

export interface SessionDetail {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
  readonly children: readonly string[];
  /** The subscriptions that served the session (module comment). */
  readonly subscriptions: SessionSubscriptions | null;
  /** Why the session runs on its model access: the hub's newest decision (`subscriptions.decision`, ADR-818 section
   *  8); null from an older hub, for a session the hub never decided for and from a malformed one. */
  readonly decision: AccessDecision | null;
}

export interface SessionsState {
  readonly details: Readonly<Record<string, SessionDetail>>;
}

declare module '../store' {
  interface StoreState {
    sessions: SessionsState;
  }
}

export const slice: Slice<'sessions'> = { name: 'sessions', initial: () => ({ details: {} }) };

function setDetail(store: Store, session: string, detail: SessionDetail): void {
  store.update('sessions', (state) => ({ details: { ...state.details, [session]: detail } }));
}

/** Loads a session and its task; returns the row, or null with the code in the slice. */
export async function loadSession(context: TasksContext, session: string): Promise<SessionRow | null> {
  const { store } = context;
  const known = store.getState().sessions.details[session];
  const children = known?.children ?? [];
  const subscriptions = known?.subscriptions ?? null;
  const decision = known?.decision ?? null;
  setDetail(store, session, { status: 'loading', code: null, children, subscriptions, decision });
  try {
    const generation = store.generation;
    const body = await context.client.request('GET', `/v1/sessions/${encodeURIComponent(session)}`);
    if (!isRecord(body) || !isSessionRow(body.session)) throw new HubError('unavailable', 200);
    // an answer after a sign-out writes nothing into the next user's store (KOR-11)
    if (store.generation !== generation) return body.session;
    const transitions = Array.isArray(body.transitions) ? body.transitions.filter(isTransition) : [];
    putSession(store, body.session, transitions, context.now());
    await loadTask(context, body.session.task_id);
    const ids = Array.isArray(body.children) ? body.children.filter((id) => typeof id === 'string') : [];
    const block = isRecord(body.subscriptions) ? body.subscriptions.decision : undefined;
    const read = await import('../../consumption/consumption').then((consumption) => ({
      subscriptions: consumption.sessionSubscriptions(body.subscriptions) ?? null,
      decision: consumption.accessDecision(block) ?? null,
    }));
    setDetail(store, session, { status: 'ready', code: null, children: ids, ...read });
    return body.session;
  } catch (error) {
    setDetail(store, session, { status: 'error', code: sendErrorCode(error), children, subscriptions, decision });
    return null;
  }
}
