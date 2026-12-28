// U-WEB-ui-chat-volume (HOT-05): a long chat stays small in the DOM – runs of file changes are one group whose list
// is rendered only when opened (the newest ten and the link to their list page; a patch only of an event stored before 2026-12-12, bounded), the timeline
// renders a window at the end that moves as the reader scrolls, "Jump to the latest item", and unknown kinds are skipped without breaking a run.
// The browser proof with 5 000 file events is `e2e/devices/chat-volume.spec.ts`.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, onTestFinished, vi } from 'vitest';
import { PAGE, WINDOW } from '../../src/ui/task-tabs/chat/Timeline';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { OVERVIEW_LIMIT } from '../../src/ui/calm/Overview';
import { CLIP_CHARS as PATCH_CHARS } from '../../src/ui/lists/Clipped';
import { LINE_CHARS } from '../../src/ui/chat-items/session.tool';
import { ChatTab } from '../../src/ui/task-tabs/chat/ChatTab';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { readOn } from './reach';

async function chat() {
  const t = await taskWorld();
  act(() => putTasks(t.store, [taskRow(t, {}) as TaskRow]));
  mount(t, [{ path: '/o/:org/t', element: <ChatTab taskId={TASK} orgId={t.org} /> }], `/o/${t.org}/t`);
  return t;
}

const put = (t: TaskWorld, entries: EventEntry[]) => act(() => putEvents(t.store, t.wg, entries));

// a file change as the guest reports it since the owner's decision of 2026-12-12: no patch, its size; `patch` makes one
// of an event stored before that decision, which the viewer still draws (without the patch)
const fileEvent = (t: TaskWorld, index: number, patch: string | null = null) =>
  verified(
    t,
    'session.file',
    { path: `src/f${index}.txt`, op: 'write', sha256: 'a'.repeat(64), size: index, ...(patch !== null && { patch }) },
    {
      session: MAIN,
      ts: `2026-11-21T12:00:${String(index % 60).padStart(2, '0')}.000Z`,
    },
  );

describe('file groups', () => {
  it('shows a run of file changes as one row and renders the files only when opened, a stored patch on request', async () => {
    const t = await chat();
    const long = 'x'.repeat(PATCH_CHARS + 5);
    put(t, [
      ...Array.from({ length: 52 }, (_, index) => fileEvent(t, index, index === 45 ? long : null)),
      // a kind this client does not know (a newer guest) neither shows nor splits the run
      verified(t, 'session.files', { count: 9 }, { session: MAIN, ts: '2026-11-21T12:00:59.000Z' }),
    ]);
    put(t, [fileEvent(t, 59)]);
    const rows = screen.getAllByTestId('chat.item');
    expect(rows.map((row) => row.getAttribute('data-kind'))).toEqual(['file-group']);
    const group = screen.getByTestId('chat.files');
    expect(group).toHaveAttribute('data-count', '53');
    expect(screen.getByTestId('chat.files.summary')).toHaveTextContent('53 files changed');
    expect(within(group).getAllByTestId('chat.item.time')).toHaveLength(2);
    expect(screen.queryByTestId('chat.files.list')).toBeNull();
    // the store does not know the session of the files (the hub names the first 100 of a task): the files name it
    expect(t.store.getState().tasks.sessions[MAIN]).toBeUndefined();
    const toggle = screen.getByTestId('chat.files.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).not.toHaveAttribute('aria-controls');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Hide files');
    expect(document.getElementById(toggle.getAttribute('aria-controls')!)).not.toBeNull();
    // the newest ten, the newest first; the rest stands on the list page, whose address names the run
    expect(screen.getAllByTestId('chat.file')).toHaveLength(OVERVIEW_LIMIT);
    expect(screen.getAllByTestId('chat.file.path')[0]).toHaveTextContent('src/f59.txt');
    expect(screen.getAllByTestId('chat.file.path')[1]).toHaveTextContent('src/f51.txt');
    const all = screen.getByTestId('chat.files.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveTextContent('Show all');
    expect(all.getAttribute('href')).toMatch(
      new RegExp(
        `^/o/${t.org}/t/${TASK}/sessions/${MAIN}/files\\?from=\\d+&to=\\d+&first=\\d+\\.\\d+&last=\\d+\\.\\d+$`,
      ),
    );
    // every file shows its path and size; only the stored older event has a patch, behind its button, rendered only
    // while open and at most CLIP_CHARS characters at a time (the frontend shows what the database holds)
    const sizes = screen.getAllByTestId('chat.file.size').map((size) => size.textContent);
    expect(sizes).toHaveLength(OVERVIEW_LIMIT);
    expect(sizes).toContain('59 B');
    expect(screen.queryByTestId('chat.file.patch')).toBeNull();
    expect(document.body.textContent).not.toContain(long);
    const [stored] = screen.getAllByTestId('chat.file.toggle');
    expect(screen.getAllByTestId('chat.file.toggle')).toHaveLength(1);
    fireEvent.click(stored!);
    expect(stored).toHaveTextContent('Hide changes');
    expect(screen.getByTestId('chat.file.patch').textContent).toHaveLength(PATCH_CHARS);
    fireEvent.click(screen.getByTestId('chat.more'));
    expect(screen.getByTestId('chat.file.patch').textContent).toHaveLength(PATCH_CHARS + 5);
    fireEvent.click(stored!);
    expect(screen.queryByTestId('chat.file.patch')).toBeNull();
    fireEvent.click(toggle);
    expect(screen.queryByTestId('chat.files.list')).toBeNull();
  });

  it('names the lowest and the highest event of the run and its ends where the order of time is another one', async () => {
    const t = await chat();
    const base = 5_000_000;
    // twelve files whose times go up while their events are 2, 1, 3, …, 12
    put(
      t,
      [2, 1, 3, 4, 5, 6, 7, 8, 9, 10, 12, 11].map((seq, at) => {
        const ts = `2026-11-21T12:00:${String(at).padStart(2, '0')}.000Z`;
        const body = { path: `src/f${seq}.txt`, op: 'write', sha256: 'a'.repeat(64), size: seq };
        return verified(t, 'session.file', body, { session: MAIN, ts, seq: base + seq });
      }),
    );
    fireEvent.click(screen.getByTestId('chat.files.toggle'));
    expect(screen.getAllByTestId('chat.file.path')[0]).toHaveTextContent('src/f11.txt');
    const start = Date.parse('2026-11-21T12:00:00.000Z');
    expect(screen.getByTestId('chat.files.show-all')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}/sessions/${MAIN}/files?from=${base + 1}&to=${base + 12}` +
        `&first=${start}.${base + 2}&last=${start + 11_000}.${base + 11}`,
    );
  });

  it('shows ten files without a link', async () => {
    const t = await chat();
    put(
      t,
      Array.from({ length: OVERVIEW_LIMIT }, (_, index) => fileEvent(t, index)),
    );
    fireEvent.click(screen.getByTestId('chat.files.toggle'));
    expect(screen.getAllByTestId('chat.file')).toHaveLength(OVERVIEW_LIMIT);
    expect(screen.queryByTestId('chat.files.show-all')).toBeNull();
  });

  it('shows the German texts', async () => {
    const t = await taskWorld();
    act(() => putTasks(t.store, [taskRow(t, {}) as TaskRow]));
    mount(t, [{ path: '/t', element: <ChatTab taskId={TASK} orgId={t.org} /> }], '/t', 'de');
    put(
      t,
      Array.from({ length: 1200 }, (_, index) => fileEvent(t, index)),
    );
    expect(screen.getByTestId('chat.files.summary')).toHaveTextContent('1.200 Dateien geändert');
  });
});

describe('large items', () => {
  it('clips long messages and renders tool details only while open, clipped as well', async () => {
    const t = await chat();
    const big = 'y'.repeat(PATCH_CHARS + 7);
    put(t, [
      verified(t, 'session.output', { text: big }, { session: MAIN }),
      verified(
        t,
        'session.tool',
        { name: 'Bash', input_summary: big, input: big, result_summary: big },
        { session: MAIN },
      ),
      verified(t, 'prompt', { text: big }),
    ]);
    const output = screen.getByTestId('chat.output');
    expect(output.textContent).toContain('y'.repeat(PATCH_CHARS));
    expect(output.textContent).not.toContain('y'.repeat(PATCH_CHARS + 1));
    fireEvent.click(within(output).getByTestId('chat.more'));
    expect(within(output).queryByTestId('chat.more')).toBeNull();
    expect(output.textContent).toContain(big);
    const prompt = screen.getByTestId('chat.prompt');
    expect(within(prompt).getByTestId('chat.prompt.text').textContent).toHaveLength(PATCH_CHARS);
    fireEvent.click(within(prompt).getByTestId('chat.more'));
    expect(within(prompt).getByTestId('chat.prompt.text').textContent).toBe(big);
    const tool = screen.getByTestId('chat.tool') as HTMLDetailsElement;
    // the summary line is bounded too
    expect(within(tool).getByTestId('chat.tool.summary').textContent).toBe(`Bash ${'y'.repeat(LINE_CHARS)}…`);
    expect(within(tool).queryByTestId('chat.tool.input')).toBeNull();
    act(() => {
      tool.open = true;
      tool.dispatchEvent(new Event('toggle'));
    });
    expect(within(tool).getByTestId('chat.tool.input').textContent).toHaveLength(PATCH_CHARS);
    expect(within(tool).getByTestId('chat.tool.result').textContent).toHaveLength(PATCH_CHARS);
    expect(within(tool).getAllByTestId('chat.more')).toHaveLength(2);
    act(() => {
      tool.open = false;
      tool.dispatchEvent(new Event('toggle'));
    });
    expect(within(tool).queryByTestId('chat.tool.input')).toBeNull();
  });
});

describe('long chats', () => {
  it('renders a window at the newest end, keeps it while items arrive and loads earlier items on demand', async () => {
    // the tab "Chat" of the DFX Work design reads newest first, below its composer: the newest end is the list's start
    const t = await chat();
    const prompts = (from: number, count: number) =>
      Array.from({ length: count }, (_, index) =>
        verified(t, 'prompt', { text: `p${from + index}` }, { seq: 10_000 + from + index }),
      );
    put(t, prompts(0, WINDOW + 30));
    const texts = () => screen.getAllByTestId('chat.prompt.text').map((node) => node.textContent);
    expect(screen.getAllByTestId('chat.item')).toHaveLength(WINDOW);
    expect(texts()[0]).toBe(`p${WINDOW + 29}`);
    expect(texts().at(-1)).toBe('p30');
    expect(screen.getByTestId('chat.timeline')).toHaveAttribute('data-total', String(WINDOW + 30));
    expect(screen.getByTestId('chat.timeline.older')).toBeEmptyDOMElement();
    // new items: the oldest rendered row stays
    put(t, prompts(WINDOW + 30, 10));
    expect(texts().at(-1)).toBe('p30');
    expect(texts()[0]).toBe(`p${WINDOW + 39}`);
    expect(screen.getAllByTestId('chat.item')).toHaveLength(WINDOW + 10);
    // earlier items
    readOn('chat.timeline');
    expect(texts().at(-1)).toBe('p0');
    expect(screen.queryByTestId('chat.timeline.older')).toBeNull();
    // the focus did not move; with it on the oldest row, more new items than the budget allows would drop it in follow mode, so the
    // window is anchored instead and keeps the focused row (ADR-086 section 1)
    expect(document.activeElement).toBe(document.body);
    act(() => screen.getAllByTestId('chat.item').at(-1)!.focus());
    put(t, prompts(WINDOW + 40, 2 * PAGE));
    expect(screen.getAllByTestId('chat.item')).toHaveLength(WINDOW + 40);
    expect(texts().at(-1)).toBe('p0');
    expect(screen.getByTestId('chat.timeline')).toHaveAttribute('data-mode', 'anchored');
    // jump to the latest item: the window shrinks, the newest row (the first) is scrolled to and focused
    const scroll = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scroll;
    onTestFinished(() => {
      Element.prototype.scrollIntoView = original;
    });
    fireEvent.click(screen.getByTestId('chat.latest'));
    expect(scroll).toHaveBeenCalledWith({ block: 'start' });
    const rows = screen.getAllByTestId('chat.item');
    expect(rows).toHaveLength(WINDOW);
    expect(document.activeElement).toBe(rows[0]);
    expect(texts()[0]).toBe(`p${WINDOW + 40 + 2 * PAGE - 1}`);
  });

  it('reads the newest page when it opens and older pages as the reader scrolls up', async () => {
    const t = await taskWorld();
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      targets.push(target);
      return { events: [], next_before: targets.length === 1 ? 500 : null, head: 900 };
    });
    act(() => putTasks(t.store, [taskRow(t, {}) as TaskRow]));
    mount(t, [{ path: '/t', element: <ChatTab taskId={TASK} orgId={t.org} /> }], '/t');
    put(t, [verified(t, 'prompt', { text: 'newest' })]);
    await screen.findByTestId('chat.timeline.older');
    expect(targets[0]).toContain(`task=${TASK}`);
    readOn('chat.timeline');
    await waitFor(() => expect(targets).toHaveLength(2));
    expect(targets[1]).toContain('before=500');
    await waitFor(() => expect(screen.queryByTestId('chat.timeline.older')).toBeNull());
  });

  it('shows the empty text when every item is of an unknown kind', async () => {
    const t = await chat();
    put(t, [verified(t, 'session.future', {}, { session: MAIN })]);
    expect(screen.getByTestId('chat.empty')).toBeInTheDocument();
  });
});
