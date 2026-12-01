// Keys typed into a local session (KONZEPT E-47, ADR-308 sections 6 and 8): the terminal of a local session takes the
// keyboard of its starter. What xterm.js reports as typed (`onData`: text, control characters, escape sequences of
// special keys, pasted text) is collected for at most `INPUT_DELAY_MS` and sent as one `session.input` event – a
// `wg` event of the user naming the task and the session, sealed like a prompt (`sealWg`) – with
// `POST /v1/sessions/{session}/input {event}`. The runner of the starter's Mac types it into the tmux session.
//
// Order is kept: one request at a time, the keys typed meanwhile wait for the next one. A text longer than
// `INPUT_MAX` characters (a paste) becomes several events, never cut inside a character. A failed request drops its
// keys (they are typed again by the person, like on a broken terminal line) and reports the error code once.
import { HubError } from '../net/signedFetch';
import type { SessionEntry, TaskRow } from '../store/slices/tasks';
import type { TasksContext } from '../tasks/pull';
import { sealWg } from '../tasks/send';

/** At most this many characters of typed text per event (`contracts/events/session.input.json`). */
export const INPUT_MAX = 4096;
/** Typed keys are collected this long (ms) before they are sent. */
export const INPUT_DELAY_MS = 40;

const ENDED: ReadonlySet<string> = new Set(['stopped', 'failed']);

/**
 * Whether `main` is a local session, whether it still lives (the hub refuses prompts to it then, `session_local`) and
 * whether `userId` may type into it now: its starter, while it lives.
 */
export function localSession(
  main: SessionEntry | null,
  userId: string | null,
): { readonly local: boolean; readonly live: boolean; readonly typing: boolean } {
  const local = main !== null && main.row.local_session === true;
  const live = local && !ENDED.has(main.row.state);
  const typing = live && userId !== null && main.row.triggered_by === userId;
  return { local, live, typing };
}

/** `data` in pieces of at most `max` UTF-16 code units, never between the two halves of a surrogate pair. */
export function inputPieces(data: string, max: number = INPUT_MAX): string[] {
  const pieces: string[] = [];
  let rest = data;
  while (rest.length > max) {
    const last = rest.charCodeAt(max - 1);
    const end = last >= 0xd800 && last <= 0xdbff ? max - 1 : max;
    pieces.push(rest.slice(0, end));
    rest = rest.slice(end);
  }
  if (rest !== '') pieces.push(rest);
  return pieces;
}

/** Seals `data` as a `session.input` event of `session` of `task` and sends it. */
export async function sendInput(
  context: TasksContext,
  task: Pick<TaskRow, 'org_id' | 'wg_id' | 'task_id'>,
  session: string,
  data: string,
): Promise<void> {
  const event = await sealWg(context, task.org_id, task.wg_id, task.task_id, 'session.input', { data }, session);
  await context.client.request('POST', `/v1/sessions/${encodeURIComponent(session)}/input`, { body: { event } });
}

export interface InputQueueOptions {
  /** Sends one piece of typed text (`sendInput` bound to a session). */
  readonly send: (data: string) => Promise<void>;
  /** Called with the error code of a failed send. */
  readonly onError: (code: string) => void;
  readonly delay?: number;
  readonly setTimer?: (run: () => void, ms: number) => unknown;
}

/** Collects typed keys and sends them in order, one request at a time. */
export class InputQueue {
  private buffer = '';
  private timer = false;
  private sending = false;
  private readonly options: Required<InputQueueOptions>;

  constructor(options: InputQueueOptions) {
    this.options = {
      delay: INPUT_DELAY_MS,
      setTimer: (run, ms) => globalThis.setTimeout(run, ms),
      ...options,
    };
  }

  /** Typed keys: sent within `delay` ms, after the request before them. */
  push(data: string): void {
    if (data === '') return;
    this.buffer += data;
    if (this.timer || this.sending) return;
    this.timer = true;
    this.options.setTimer(() => {
      this.timer = false;
      void this.drain();
    }, this.options.delay);
  }

  private async drain(): Promise<void> {
    this.sending = true;
    while (this.buffer !== '') {
      const data = this.buffer;
      this.buffer = '';
      for (const piece of inputPieces(data)) {
        try {
          await this.options.send(piece);
        } catch (error) {
          this.options.onError(error instanceof HubError ? error.code : 'unavailable');
          break;
        }
      }
    }
    this.sending = false;
  }
}
