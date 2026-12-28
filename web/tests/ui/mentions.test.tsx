// U-WEB-mentions (ADR-906 section 9; WM-17): the mention picker of the chat's prompt - the people who read the
// workgroup without the writer (invariant 2), the keyboard, the caret and the focus -; the people named to the hub
// after it stored the prompt, its answer said truthfully ("Mentioned", "Not mentioned"), a failure with "Try again"
// that keeps its place and the focus, and an answer for an earlier prompt never over a later notice; a mention in a
// prompt and in Markdown read as `@<name>`, and with the switch off everything as before.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { mentionText } from '../../src/core/work/watchers';
import { ChatComposer } from '../../src/ui/task-tabs/chat/ChatComposer';
import Markdown from '../../src/ui/task-tabs/chat/Markdown';
import {
  EARLIER,
  type MentionNotices,
  type FailedMention,
  heldNotices,
  type MentionOutcome,
  NO_NOTICES,
  noticesAfter,
  noticesBefore,
} from '../../src/ui/task-tabs/chat/Mentions';
import { MentionText } from '../../src/ui/task-tabs/chat/MentionText';
import { TerminalTab } from '../../src/ui/task-tabs/terminal/TerminalTab';
import { names, putSealed, sealed, setSwitch } from '../core/work/fixtures';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { held, named, stored, TASK } from './task-page/kit';
import { mountWork, type WorkWorld } from './work/world';

/** People a test adds to those who read the workgroup (a large organization). */
const more = vi.hoisted(() => ({ people: [] as string[] }));

vi.mock('../../src/core/work/watchers', async (original) => {
  const real = await original<typeof import('../../src/core/work/watchers')>();
  return {
    ...real,
    nameable: (...args: Parameters<typeof real.nameable>) => [...real.nameable(...args), ...more.people],
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  more.people = [];
});

async function world(on = true) {
  const base = await taskWorld({ member: true });
  setSwitch(base.store, on);
  const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
  named(t);
  const row = stored(t);
  const admin = [...t.store.getState().orgs.byId[t.org]!.log!.state.principals.keys()].find((key) => key !== t.me.id)!;
  let seq = 10;
  t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: (seq += 1), session_id: 's1' }));
  return { t, row, admin };
}

const prompt = () => screen.getByTestId('chat.composer.prompt') as HTMLTextAreaElement;

describe('the mention picker', () => {
  it('offers the people who read the workgroup without the writer, by keyboard, and inserts at the caret', async () => {
    const { t, row, admin } = await world();
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), { target: { value: 'Please look' } });
    prompt().setSelectionRange(6, 6);
    fireEvent.click(screen.getByTestId('chat.mention.open'));
    const search = await screen.findByTestId('chat.mention.search');
    await waitFor(() => expect(search).toHaveFocus());
    const people = screen.getAllByTestId('chat.mention.person');
    expect(people.map((person) => person.dataset.user)).toEqual([admin]);
    expect(people[0]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    fireEvent.keyDown(search, { key: 'ArrowUp' });
    fireEvent.keyDown(search, { key: 'Enter' });
    await waitFor(() => expect(prompt()).toHaveFocus());
    const mention = mentionText(people[0]!.textContent!, admin);
    expect(prompt().value).toBe(`Please ${mention} look`);
    expect(prompt().selectionStart).toBe(`Please ${mention} `.length);
    expect(screen.getByTestId('chat.mention.live')).toHaveTextContent(/is mentioned in your prompt\./);
  });

  it('closes by its own button: the blur onto the button and the click leave the picker closed', async () => {
    const { t, row } = await world();
    mountWork(t, <ChatComposer task={row} main={null} />);
    const opener = screen.getByTestId('chat.mention.open');
    fireEvent.click(opener);
    const search = await screen.findByTestId('chat.mention.search');
    // a pointer press on the button: the search loses the focus to it, the picker stays for the click, which closes it
    fireEvent.mouseDown(opener);
    fireEvent.blur(search, { relatedTarget: opener });
    expect(screen.getByTestId('chat.mention.panel')).toBeInTheDocument();
    fireEvent.click(opener);
    expect(screen.queryByTestId('chat.mention.panel')).toBeNull();
    expect(opener).toHaveAttribute('aria-expanded', 'false');
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it('closes when the focus leaves the picker by Shift+Tab onto its own button', async () => {
    const { t, row } = await world();
    mountWork(t, <ChatComposer task={row} main={null} />);
    const opener = screen.getByTestId('chat.mention.open');
    fireEvent.click(opener);
    const search = await screen.findByTestId('chat.mention.search');
    await waitFor(() => expect(search).toHaveFocus());
    // Shift+Tab: the focus moves from the search to the button without a press of the pointer
    act(() => opener.focus());
    expect(screen.queryByTestId('chat.mention.panel')).toBeNull();
    expect(opener).toHaveAttribute('aria-expanded', 'false');
    expect(opener).toHaveFocus();
    // the next press of the button opens it again
    fireEvent.click(opener);
    expect(await screen.findByTestId('chat.mention.panel')).toBeInTheDocument();
  });

  it('shows at most eight people with the shared note of how many match, and a search narrows them', async () => {
    const { t, row } = await world();
    // eleven more people who read the workgroup (`nameable` gives them beside the verified log's)
    more.people = Array.from({ length: 11 }, (_, n) => `0190f000-0000-7000-8000-${String(700 + n).padStart(12, '0')}`);
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.click(screen.getByTestId('chat.mention.open'));
    const search = await screen.findByTestId('chat.mention.search');
    expect(screen.getAllByTestId('chat.mention.person')).toHaveLength(8);
    expect(screen.getByTestId('chat.mention.more')).toHaveTextContent('Showing 8 of 12');
    fireEvent.change(search, { target: { value: 'Ada' } });
    expect(screen.queryByTestId('chat.mention.more')).toBeNull();
  });

  it('puts the person named exactly so first and numbers people of one name', async () => {
    const { t, row } = await world();
    const id = (n: number) => `0190f000-0000-7000-8000-${String(700 + n).padStart(12, '0')}`;
    more.people = Array.from({ length: 11 }, (_, n) => id(n));
    // nine longer names that sort before the exact one, which two people have
    const longer = Array.from({ length: 9 }, (_, n) => [id(n), `A. Kim ${n}`] as const);
    const people = [...longer, [id(9), 'Kim'] as const, [id(10), 'Kim'] as const];
    putSealed(
      t.store,
      t.org,
      people.map(([user, name], n) => {
        const event = sealed(t.org, 200 + n, 'member.profile', user, { display_name: name });
        return { ...event, header: { ...event.header!, author: user } };
      }),
    );
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.click(screen.getByTestId('chat.mention.open'));
    const search = await screen.findByTestId('chat.mention.search');
    fireEvent.change(search, { target: { value: 'kim' } });
    const found = () => screen.getAllByTestId('chat.mention.person');
    expect(found()).toHaveLength(8);
    expect(
      found()
        .slice(0, 2)
        .map((person) => person.textContent),
    ).toEqual(['Kim – no. 1', 'Kim – no. 2']);
    fireEvent.change(search, { target: { value: 'kim – no. 2' } });
    expect(found().map((person) => person.dataset.user)).toEqual([id(10)]);
    // the number tells the choices apart and is no part of the mention
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(prompt().value).toContain(mentionText('Kim', id(10)));
  });

  it('closes by Escape with the focus on its button, says when nobody matches, and chooses by pointer', async () => {
    const { t, row, admin } = await world();
    mountWork(t, <ChatComposer task={row} main={null} />);
    const opener = screen.getByTestId('chat.mention.open');
    fireEvent.click(opener);
    const search = await screen.findByTestId('chat.mention.search');
    fireEvent.change(search, { target: { value: 'nobody of that name' } });
    expect(screen.getByTestId('chat.mention.none')).toHaveTextContent('No person matches.');
    // Enter with nobody to choose inserts nothing
    fireEvent.keyDown(search, { key: 'Enter' });
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    fireEvent.keyDown(search, { key: 'Escape' });
    await waitFor(() => expect(opener).toHaveFocus());
    expect(screen.queryByTestId('chat.mention.panel')).toBeNull();
    expect(prompt().value).toBe('');
    fireEvent.click(opener);
    const person = await screen.findByTestId('chat.mention.person');
    fireEvent.mouseDown(person);
    fireEvent.click(person);
    expect(prompt().value).toContain(`(user:${admin})`);
    // leaving the panel closes it
    fireEvent.click(opener);
    const again = await screen.findByTestId('chat.mention.search');
    fireEvent.blur(again, { relatedTarget: prompt() });
    expect(screen.queryByTestId('chat.mention.panel')).toBeNull();
    fireEvent.click(opener);
    const inside = await screen.findByTestId('chat.mention.search');
    fireEvent.blur(inside, { relatedTarget: screen.getByTestId('chat.mention.person') });
    expect(screen.getByTestId('chat.mention.panel')).toBeInTheDocument();
  });
});

describe('the mentions of a sent prompt', () => {
  it('names the people to the hub by the stored prompt, and says whom the hub mentioned and skipped', async () => {
    const { t, row, admin } = await world();
    const stranger = '0190f000-0000-7000-8000-0000000000ff';
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => ({ mentioned: [admin], skipped: [stranger] }));
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), {
      target: { value: `Ask ${mentionText('Ada', admin)} and ${mentionText('X', stranger)}` },
    });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    const answered = await screen.findByTestId('chat.mention.answered');
    const sent = t.client.of(`POST /v1/tasks/${TASK}/prompts`)[0]!.body as { event: { header: { id: string } } };
    expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)[0]!.body).toEqual({
      event_id: sent.event.header.id,
      user_ids: [admin, stranger],
    });
    expect(within(answered).getByTestId('chat.mention.mentioned')).toHaveTextContent(/^Mentioned: .+\.$/);
    expect(within(answered).getByTestId('chat.mention.skipped')).toHaveTextContent(
      /^Not mentioned, they do not read this task: .+\.$/,
    );
  });

  it('says a failure with Try again, keeps its place and the focus while it waits, then gives the focus to the prompt', async () => {
    const { t, row, admin } = await world();
    let fail = true;
    const answer = held<unknown>();
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, async () => {
      if (fail) throw new HubError('unavailable', 503);
      await answer.promise;
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    const failed = await screen.findByTestId('chat.mention.failed');
    expect(failed).toHaveTextContent('The prompt was sent, but the mentions could not be named to the hub');
    const retry = within(failed).getByTestId('chat.mention.retry');
    retry.focus();
    fail = false;
    fireEvent.click(retry);
    // waiting: the same button, disabled, with the focus; a second click sends nothing more
    expect(screen.getByTestId('chat.mention.retry')).toBe(retry);
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    expect(retry).toHaveFocus();
    fireEvent.click(retry);
    expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(2);
    await act(async () => answer.resolve(null));
    await screen.findByTestId('chat.mention.answered');
    await waitFor(() => expect(prompt()).toHaveFocus());
  });

  it('keeps the mention answer and its Try again when a later prompt names nobody', async () => {
    const { t, row, admin } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await screen.findByTestId('chat.mention.failed');
    fireEvent.change(prompt(), { target: { value: 'and another thought' } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(2));
    await waitFor(() => expect(prompt().value).toBe(''));
    // the failure of the first prompt's mentions stays, with its Try again
    expect(screen.getByTestId('chat.mention.failed')).toBeInTheDocument();
    expect(screen.getByTestId('chat.mention.retry')).not.toHaveAttribute('aria-disabled');
    expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(1);
  });

  it('keeps the focus on Try again after another failure', async () => {
    const { t, row, admin } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    const retry = await screen.findByTestId('chat.mention.retry');
    retry.focus();
    fireEvent.click(retry);
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(2));
    await waitFor(() => expect(screen.getByTestId('chat.mention.retry')).not.toHaveAttribute('aria-disabled'));
    expect(screen.getByTestId('chat.mention.retry')).toHaveFocus();
  });

  it('keeps every failure with its Try again beside the notice of a later prompt that names people', async () => {
    const { t, row, admin } = await world();
    // prompt 1 and prompt 2 fail, prompt 3 is answered; then every "Try again" is answered
    const failing = new Set([1, 2]);
    let calls = 0;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      calls += 1;
      if (failing.has(calls)) throw new HubError('unavailable', 503);
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    const send = async (text: string) => {
      fireEvent.change(prompt(), { target: { value: `${text} ${mentionText('Ada', admin)}` } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await waitFor(() => expect(prompt().value).toBe(''));
    };
    const events = () =>
      t.client
        .of(`POST /v1/tasks/${TASK}/prompts`)
        .map((call) => (call.body as { event: { header: { id: string } } }).event.header.id);
    await send('first');
    await screen.findByTestId('chat.mention.failed');
    // prompt 2 names people: prompt 1's failure stays above it, with its own Try again
    await send('second');
    const earlier = await screen.findByTestId('chat.mention.notice.earlier');
    expect(earlier).toHaveAttribute('data-event', events()[0]);
    expect(within(earlier).getByTestId('chat.mention.retry')).toBeInTheDocument();
    await waitFor(() =>
      expect(within(screen.getByTestId('chat.mention.notice')).getByTestId('chat.mention.failed')).toBeInTheDocument(),
    );
    // prompt 3 names people: both failures stand above its notice, in the order of their prompts
    await send('third');
    await waitFor(() =>
      expect(
        within(screen.getByTestId('chat.mention.notice')).getByTestId('chat.mention.answered'),
      ).toBeInTheDocument(),
    );
    const kept = () => screen.getAllByTestId('chat.mention.notice.earlier');
    expect(kept().map((notice) => notice.dataset.event)).toEqual([events()[0], events()[1]]);
    expect(screen.getAllByTestId('chat.mention.retry')).toHaveLength(2);
    // prompt 2's Try again names its people again, and its notice says the answer in its place
    const retry = within(kept()[1]!).getByTestId('chat.mention.retry');
    act(() => retry.focus());
    fireEvent.click(retry);
    await waitFor(() => expect(within(kept()[1]!).getByTestId('chat.mention.answered')).toBeInTheDocument());
    expect(within(kept()[0]!).getByTestId('chat.mention.retry')).toBeInTheDocument();
    const bodies = t.client
      .of(`POST /v1/tasks/${TASK}/mentions`)
      .map((call) => (call.body as { event_id: string }).event_id);
    expect(bodies).toEqual([events()[0], events()[1], events()[2], events()[1]]);
    // the button went: the prompt takes the focus, never the body
    await waitFor(() => expect(prompt()).toHaveFocus());
    // a prompt that names nobody keeps both notices
    fireEvent.change(prompt(), { target: { value: 'no one' } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(prompt().value).toBe(''));
    expect(screen.getAllByTestId('chat.mention.notice.earlier')).toHaveLength(2);
    expect(screen.getByTestId('chat.mention.notice')).toBeInTheDocument();
  });

  it('keeps an earlier failure while later prompts that name people are answered', async () => {
    const { t, row, admin } = await world();
    // prompt 1 fails, prompts 2 and 3 are answered
    let calls = 0;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      calls += 1;
      if (calls === 1) throw new HubError('unavailable', 503);
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    const first = async (text: string) => {
      fireEvent.change(prompt(), { target: { value: `${text} ${mentionText('Ada', admin)}` } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await waitFor(() => expect(prompt().value).toBe(''));
    };
    await first('first');
    await screen.findByTestId('chat.mention.failed');
    await first('second');
    await waitFor(() =>
      expect(
        within(screen.getByTestId('chat.mention.notice')).getByTestId('chat.mention.answered'),
      ).toBeInTheDocument(),
    );
    const earlier = screen.getByTestId('chat.mention.notice.earlier').dataset.event;
    // prompt 3 names people while the last notice is an answer: prompt 1's failure stays with its Try again
    await first('third');
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(3));
    expect(screen.getByTestId('chat.mention.notice.earlier')).toHaveAttribute('data-event', earlier!);
    expect(
      within(screen.getByTestId('chat.mention.notice.earlier')).getByTestId('chat.mention.retry'),
    ).toBeInTheDocument();
  });

  it('never shows the answer for an earlier prompt over the notice of a later one', async () => {
    const { t, row, admin } = await world();
    const first = held<unknown>();
    let calls = 0;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, async () => {
      calls += 1;
      if (calls === 1) {
        await first.promise;
        return { mentioned: [], skipped: [admin] };
      }
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    for (const text of ['first', 'second']) {
      fireEvent.change(prompt(), { target: { value: `${text} ${mentionText('Ada', admin)}` } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`).length).toBeGreaterThan(0));
      await waitFor(() => expect(prompt().value).toBe(''));
    }
    await screen.findByTestId('chat.mention.mentioned');
    await act(async () => first.resolve(null));
    expect(screen.queryByTestId('chat.mention.skipped')).toBeNull();
    expect(screen.getByTestId('chat.mention.mentioned')).toBeInTheDocument();
  });

  it('says the outcome of a mention sent from the terminal tab as the chat does, and a failure with Try again', async () => {
    const { t, admin } = await world();
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <TerminalTab orgId={t.org} taskId={TASK} />);
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.keyDown(prompt(), { key: 'Enter' });
    const failed = await screen.findByTestId('chat.mention.failed');
    expect(failed).toHaveTextContent('The prompt was sent, but the mentions could not be named to the hub');
    expect(within(screen.getByTestId('task.terminal')).getByTestId('chat.mention.notice')).toContainElement(failed);
    fail = false;
    const retry = within(failed).getByTestId('chat.mention.retry');
    retry.focus();
    fireEvent.click(retry);
    const answered = await screen.findByTestId('chat.mention.answered');
    expect(within(answered).getByTestId('chat.mention.mentioned')).toHaveTextContent(/^Mentioned: .+\.$/);
    // the button went with the answer: the terminal's prompt takes the focus, never the body
    await waitFor(() => expect(prompt()).toHaveFocus());
  });

  it('sends no mention and offers no picker while the switch is off, and reads the prompt as plain text', async () => {
    const { t, row, admin } = await world(false);
    mountWork(t, <ChatComposer task={row} main={null} />);
    expect(screen.queryByTestId('chat.mention.open')).toBeNull();
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(1));
    expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(0);
    // nothing of the mentions shows: no notice, no notice of an earlier prompt, no folded line
    expect(screen.queryByTestId('chat.mention.notice')).toBeNull();
    expect(screen.queryByTestId('chat.mention.notice.earlier')).toBeNull();
    expect(screen.queryByTestId('chat.mention.folded')).toBeNull();
    cleanup();
    mountWork(t, <MentionText text={`Ask ${mentionText('Ada', admin)}`} />);
    expect(screen.queryByTestId('chat.mention.inline')).toBeNull();
    expect(document.body).toHaveTextContent(`Ask @[Ada](user:${admin})`);
  });
});

/** How the hub answers the mention call of a prompt: at once, with a failure, or held until the test lets it go. */
type Call = 'ok' | 'fail' | 'held';

/**
 * The orders of a failure and a later prompt that names people (ADR-906 section 10): `calls` answers each prompt's
 * mention call in turn, `late` is how the held call ends after every prompt was sent; `earlier` names the prompts whose
 * failures stand above the last notice (0 the first), `last` what the last notice says.
 */
const ORDERS: readonly {
  readonly name: string;
  readonly calls: readonly Call[];
  readonly late: 'ok' | 'fail' | null;
  readonly earlier: readonly number[];
  readonly last: 'answered' | 'failed';
}[] = [
  { name: 'fail, then send', calls: ['fail', 'ok'], late: null, earlier: [0], last: 'answered' },
  { name: 'send, then fail', calls: ['held', 'ok'], late: 'fail', earlier: [0], last: 'answered' },
  { name: 'two failures', calls: ['held', 'fail'], late: 'fail', earlier: [0], last: 'failed' },
  {
    name: 'two failures, a third prompt',
    calls: ['held', 'fail', 'ok'],
    late: 'fail',
    earlier: [0, 1],
    last: 'answered',
  },
  { name: 'a late success after a later failure', calls: ['held', 'fail'], late: 'ok', earlier: [], last: 'failed' },
];

describe.each([
  {
    input: 'the chat',
    mount: (_t: WorkWorld, row: ReturnType<typeof stored>) => <ChatComposer task={row} main={null} />,
  },
  {
    input: 'the terminal tab',
    mount: (t: WorkWorld, _row: ReturnType<typeof stored>) => <TerminalTab orgId={t.org} taskId={TASK} />,
  },
])('a failure of an earlier prompt in $input', ({ input, mount }) => {
  it.each(ORDERS)('stands with its Try again: $name', async ({ calls, late, earlier, last }) => {
    const { t, row, admin } = await world();
    const hold = held<'ok' | 'fail'>();
    let call = 0;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, async () => {
      const how = calls[call] ?? 'ok';
      call += 1;
      if ((how === 'held' ? await hold.promise : how) === 'fail') throw new HubError('unavailable', 503);
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, mount(t, row));
    const events = () =>
      t.client
        .of(`POST /v1/tasks/${TASK}/prompts`)
        .map((sent) => (sent.body as { event: { header: { id: string } } }).event.header.id);
    for (const [index] of calls.entries()) {
      fireEvent.change(prompt(), { target: { value: `prompt ${index} ${mentionText('Ada', admin)}` } });
      if (input === 'the chat') fireEvent.click(screen.getByTestId('chat.composer.send'));
      else fireEvent.keyDown(prompt(), { key: 'Enter' });
      await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(index + 1));
      await waitFor(() => expect(prompt().value).toBe(''));
      // a failure answered at once is shown before the next prompt goes
      if (calls[index] === 'fail') await screen.findByTestId('chat.mention.failed');
    }
    if (late !== null) await act(async () => hold.resolve(late));
    const notice = await screen.findByTestId('chat.mention.notice');
    await waitFor(() => expect(within(notice).getByTestId(`chat.mention.${last}`)).toBeInTheDocument());
    const kept = screen.queryAllByTestId('chat.mention.notice.earlier');
    expect(kept.map((one) => one.dataset.event)).toEqual(earlier.map((index) => events()[index]));
    for (const one of kept) expect(within(one).getByTestId('chat.mention.retry')).not.toHaveAttribute('aria-disabled');
    expect(screen.getAllByTestId('chat.mention.failed')).toHaveLength(earlier.length + (last === 'failed' ? 1 : 0));
    if (kept.length === 0) return;
    // the first one's Try again names that prompt's people again, and its notice says the answer in its place
    fireEvent.click(within(kept[0]!).getByTestId('chat.mention.retry'));
    await waitFor(() => expect(within(kept[0]!).getByTestId('chat.mention.answered')).toBeInTheDocument());
    const named = t.client.of(`POST /v1/tasks/${TASK}/mentions`).at(-1)!.body as { event_id: string };
    expect(named.event_id).toBe(events()[earlier[0]!]);
    expect(screen.getAllByTestId('chat.mention.notice.earlier')[0]).toBe(kept[0]);
  });
});

/**
 * More failures than `EARLIER` (ADR-906 section 10 item 10): `calls` answers each prompt's mention call in turn, `late`
 * how the held call ends after every prompt was sent; `folded` names the prompts in the folded line, `earlier` those
 * shown one by one (0 the first); the last prompt's own notice is a failure in each case.
 */
const FOLDS: readonly {
  readonly name: string;
  readonly calls: readonly Call[];
  readonly late: 'fail' | null;
  readonly folded: readonly number[];
  readonly earlier: readonly number[];
}[] = [
  { name: 'five failures in a row', calls: Array(5).fill('fail'), late: null, folded: [0], earlier: [1, 2, 3] },
  {
    name: 'seven failures in a row',
    calls: Array(7).fill('fail'),
    late: null,
    folded: [0, 1, 2],
    earlier: [3, 4, 5],
  },
  {
    name: 'a late failure while three stand',
    calls: ['held', 'fail', 'fail', 'fail', 'fail'],
    late: 'fail',
    folded: [0],
    earlier: [1, 2, 3],
  },
];

describe.each([
  {
    input: 'the chat',
    mount: (_t: WorkWorld, row: ReturnType<typeof stored>) => <ChatComposer task={row} main={null} />,
  },
  {
    input: 'the terminal tab',
    mount: (t: WorkWorld, _row: ReturnType<typeof stored>) => <TerminalTab orgId={t.org} taskId={TASK} />,
  },
])('more failures than the notices shown one by one in $input', ({ input, mount }) => {
  /** The composer of `input` with the hub's answers by `decide` (the event and the number of the call). */
  async function failing(decide: { how: (event: string, nth: number) => Call }) {
    const { t, row, admin } = await world();
    const hold = held<'ok' | 'fail'>();
    let call = 0;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, async (body) => {
      const how = decide.how((body as { event_id: string }).event_id, call);
      call += 1;
      if ((how === 'held' ? await hold.promise : how) === 'fail') throw new HubError('unavailable', 503);
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, mount(t, row));
    const events = () =>
      t.client
        .of(`POST /v1/tasks/${TASK}/prompts`)
        .map((sent) => (sent.body as { event: { header: { id: string } } }).event.header.id);
    const send = async (count: number) => {
      for (let index = 0; index < count; index += 1) {
        fireEvent.change(prompt(), { target: { value: `prompt ${index} ${mentionText('Ada', admin)}` } });
        if (input === 'the chat') fireEvent.click(screen.getByTestId('chat.composer.send'));
        else fireEvent.keyDown(prompt(), { key: 'Enter' });
        await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(index + 1));
        await waitFor(() => expect(prompt().value).toBe(''));
      }
    };
    const named = () =>
      t.client.of(`POST /v1/tasks/${TASK}/mentions`).map((one) => (one.body as { event_id: string }).event_id);
    return { t, hold, events, send, named };
  }

  it.each(FOLDS)('never drops a failure, it folds it: $name', async ({ calls, late, folded, earlier }) => {
    const { hold, events, send } = await failing({ how: (_event, nth) => calls[nth] ?? 'fail' });
    await send(calls.length);
    if (late !== null) await act(async () => hold.resolve(late));
    const fold = await screen.findByTestId('chat.mention.folded');
    await waitFor(() => expect(fold.dataset.events).toBe(folded.map((index) => events()[index]).join(' ')));
    expect(within(fold).getByTestId('chat.mention.folded.text')).toHaveTextContent(
      folded.length === 1
        ? '1 earlier mention could not be named to the hub; the prompt was sent.'
        : `${folded.length} earlier mentions could not be named to the hub; the prompts were sent.`,
    );
    const kept = screen.getAllByTestId('chat.mention.notice.earlier');
    expect(kept.map((one) => one.dataset.event)).toEqual(earlier.map((index) => events()[index]));
    expect(within(screen.getByTestId('chat.mention.notice')).getByTestId('chat.mention.failed')).toBeInTheDocument();
    // every failed call is somewhere to be tried again: the fold, a notice one by one, or the last notice
    expect(folded.length + screen.getAllByTestId('chat.mention.failed').length).toBe(calls.length);
  });

  it('tries the folded prompts again, each its own request: the answered leave the fold, the failed stay', async () => {
    const decide = { how: (_event: string, _nth: number): Call => 'fail' };
    const { hold, events, send, named } = await failing(decide);
    await send(7);
    const fold = await screen.findByTestId('chat.mention.folded');
    await waitFor(() => expect(fold.dataset.events).toBe(events().slice(0, 3).join(' ')));
    // the second folded prompt fails again at once; the first and the third are held, then answered
    decide.how = (event) => (event === events()[1] ? 'fail' : 'held');
    const retry = within(fold).getByTestId('chat.mention.folded.retry');
    act(() => retry.focus());
    fireEvent.click(retry);
    expect(named().slice(7)).toEqual(events().slice(0, 3));
    // waiting: the same button, disabled, with the focus; a second click sends nothing more
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    expect(retry).toHaveFocus();
    fireEvent.click(retry);
    await waitFor(() => expect(named()).toHaveLength(10));
    expect(screen.getByTestId('chat.mention.folded').dataset.events).toBe(events().slice(0, 3).join(' '));
    await act(async () => hold.resolve('ok'));
    await waitFor(() => expect(screen.getByTestId('chat.mention.folded').dataset.events).toBe(events()[1]));
    expect(screen.getByTestId('chat.mention.folded.text')).toHaveTextContent('1 earlier mention could not be named');
    expect(retry).not.toHaveAttribute('aria-disabled');
    expect(retry).toHaveFocus();
    // the last folded prompt is answered: the line goes, the prompt takes the focus, never the body
    decide.how = () => 'ok';
    fireEvent.click(retry);
    await waitFor(() => expect(screen.queryByTestId('chat.mention.folded')).toBeNull());
    await waitFor(() => expect(prompt()).toHaveFocus());
    expect(named().slice(10)).toEqual([events()[1]]);
  });
});

describe('the bound of the hub and a composer that went', () => {
  it('does not send a prompt that names more people than the hub takes, and says so with the count', async () => {
    const { t, row, admin } = await world();
    mountWork(t, <ChatComposer task={row} main={null} />);
    const people = Array.from({ length: 21 }, (_, n) =>
      mentionText(`P${n}`, `0190f000-0000-7000-8000-${String(800 + n).padStart(12, '0')}`),
    );
    fireEvent.change(prompt(), { target: { value: `Ask ${people.join(' ')}` } });
    expect(screen.getByTestId('chat.mention.too-many')).toHaveTextContent(
      'A prompt can mention at most 20 people; this one mentions 21. Remove some mentions to send it.',
    );
    expect(screen.getByTestId('chat.composer.send')).toBeDisabled();
    fireEvent.keyDown(prompt(), { key: 'Enter', ctrlKey: true });
    expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(0);
    // twenty: the line goes, the prompt can be sent with all of them named
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => ({ mentioned: [admin], skipped: [] }));
    fireEvent.change(prompt(), { target: { value: `Ask ${people.slice(0, 20).join(' ')}` } });
    expect(screen.queryByTestId('chat.mention.too-many')).toBeNull();
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(1));
    expect((t.client.of(`POST /v1/tasks/${TASK}/mentions`)[0]!.body as { user_ids: string[] }).user_ids).toHaveLength(
      20,
    );
  });

  it('keeps a failure that arrives after the composer went, for the next composer of the task', async () => {
    const { t, row, admin } = await world();
    const answer = held<void>();
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, async () => {
      if (fail) {
        await answer.promise;
        throw new HubError('unavailable', 503);
      }
      return { mentioned: [admin], skipped: [] };
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    fireEvent.change(prompt(), { target: { value: `Ask ${mentionText('Ada', admin)}` } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(1));
    // the person leaves the chat; the hub's failure arrives afterwards
    cleanup();
    await act(async () => answer.resolve());
    // the task's next composer - here the terminal tab's - says it with its Try again
    mountWork(t, <TerminalTab orgId={t.org} taskId={TASK} />);
    const failed = await screen.findByTestId('chat.mention.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('chat.mention.retry'));
    await screen.findByTestId('chat.mention.answered');
  });

  it('hides the kept notices while the switch is off and sends nothing, and shows them again once it is on', async () => {
    const { t, row, admin } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <ChatComposer task={row} main={null} />);
    for (let n = 0; n < 5; n += 1) {
      fireEvent.change(prompt(), { target: { value: `prompt ${n} ${mentionText('Ada', admin)}` } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(n + 1));
      await waitFor(() => expect(prompt().value).toBe(''));
    }
    await screen.findByTestId('chat.mention.folded');
    const none = () => {
      expect(screen.queryByTestId('chat.mention.failed')).toBeNull();
      expect(screen.queryByTestId('chat.mention.folded')).toBeNull();
      expect(screen.queryByTestId('chat.mention.retry')).toBeNull();
    };
    // off: the mounted composer shows nothing of them
    act(() => setSwitch(t.store, false));
    none();
    // a new composer of the task - the chat's or the terminal tab's - shows nothing either, so nothing can be sent
    cleanup();
    mountWork(t, <ChatComposer task={row} main={null} />);
    none();
    cleanup();
    mountWork(t, <TerminalTab orgId={t.org} taskId={TASK} />);
    none();
    expect(t.client.of(`POST /v1/tasks/${TASK}/mentions`)).toHaveLength(5);
    // on again: they stand as they were, no failure lost
    act(() => setSwitch(t.store, true));
    expect(await screen.findByTestId('chat.mention.folded')).toBeInTheDocument();
    expect(screen.getAllByTestId('chat.mention.notice.earlier')).toHaveLength(3);
    expect(screen.getAllByTestId('chat.mention.failed')).toHaveLength(4);
  });

  it('starts the kept notices afresh after a sign-out', () => {
    const store = { generation: 0 };
    const first = heldNotices(store, TASK);
    first.latest = 'e1';
    expect(heldNotices(store, TASK)).toBe(first);
    store.generation = 1;
    const next = heldNotices(store, TASK);
    expect(next).not.toBe(first);
    expect(next.notices).toEqual(NO_NOTICES);
    expect(next.latest).toBeNull();
  });
});

describe('the bound of the earlier failures', () => {
  const failed = (eventId: string): FailedMention => ({
    status: 'failed',
    eventId,
    users: ['u'],
    code: 'x',
    again: false,
  });
  const answered = (eventId: string): MentionOutcome => ({
    status: 'answered',
    eventId,
    users: ['u'],
    mentioned: ['u'],
    skipped: [],
  });
  const order = new Map(['a', 'b', 'c', 'd', 'e'].map((id, index) => [id, index]));
  const ids = (notices: MentionNotices) => notices.earlier.map((one) => `${one.eventId}:${one.status}`);
  const folds = (notices: MentionNotices) => notices.folded.map((one) => `${one.eventId}:${one.again}`);

  it(`shows at most ${EARLIER} one by one: an answered one goes, else the oldest failure is folded, never dropped`, () => {
    const full: MentionNotices = { mentions: null, earlier: [failed('a'), answered('b'), failed('d')], folded: [] };
    const after = noticesAfter(full, failed('c'), false, order);
    expect(ids(after)).toEqual(['a:failed', 'c:failed', 'd:failed']);
    expect(folds(after)).toEqual([]);
    const failures: MentionNotices = { mentions: null, earlier: [failed('b'), failed('c'), failed('d')], folded: [] };
    const late = noticesAfter(failures, failed('a'), false, order);
    expect(ids(late)).toEqual(['b:failed', 'c:failed', 'd:failed']);
    expect(folds(late)).toEqual(['a:false']);
    const next = noticesBefore({ ...failures, mentions: failed('e') }, order);
    expect(ids(next)).toEqual(['c:failed', 'd:failed', 'e:failed']);
    expect(folds(next)).toEqual(['b:false']);
    // a late failure older than the fold's own joins the fold in the order of the prompts
    expect(folds(noticesAfter(next, failed('a'), false, order))).toEqual(['a:false', 'b:false']);
  });

  it('takes a folded prompt out of the fold by its answer only, and keeps it after another failure', () => {
    const was: MentionNotices = {
      mentions: null,
      earlier: [failed('c'), failed('d'), failed('e')],
      folded: [failed('a'), failed('b')],
    };
    const trying = noticesAfter(was, { ...failed('a'), again: true }, false, order);
    expect(folds(trying)).toEqual(['a:true', 'b:false']);
    expect(folds(noticesAfter(trying, answered('a'), false, order))).toEqual(['b:false']);
    expect(folds(noticesAfter(trying, failed('a'), false, order))).toEqual(['a:false', 'b:false']);
    // a prompt that names people keeps the fold
    expect(folds(noticesBefore(trying, order))).toEqual(['a:true', 'b:false']);
  });

  it('clears the answered ones when a prompt names people, and the last notice is not kept unless it failed', () => {
    expect(
      noticesBefore({ mentions: answered('c'), earlier: [failed('a'), answered('b')], folded: [] }, order),
    ).toEqual({ mentions: null, earlier: [failed('a')], folded: [] });
    expect(noticesBefore(NO_NOTICES, order)).toEqual(NO_NOTICES);
  });
});

describe('a mention in a text', () => {
  it('reads as @<name> in a prompt and in Markdown while the switch is on, the rest as before', async () => {
    const { t, admin } = await world();
    putSealed(t.store, t.org, names(t.org));
    mountWork(t, <MentionText text={`Ask ${mentionText('Ada', admin)} at https://example.com now`} />);
    const inline = screen.getByTestId('chat.mention.inline');
    expect(inline).toHaveTextContent('@Ada');
    expect(inline).toHaveAttribute('data-user', admin);
    expect(screen.getByRole('link')).toHaveAttribute('href', 'https://example.com');
    cleanup();
    mountWork(t, <Markdown text={`Ask ${mentionText('Ada', admin)} and see SEC-1.`} />);
    expect(screen.getByTestId('markdown.mention')).toHaveTextContent('Ada');
    expect(screen.getByTestId('markdown.mention')).toHaveAttribute('data-user', admin);
    expect(screen.queryByTestId('markdown.link-removed')).toBeNull();
    render(<p />);
  });
});
