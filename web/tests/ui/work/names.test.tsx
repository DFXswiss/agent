// U-WEB-work-names (ADR-906 section 2, "Keys everywhere", and section 12, invariants 11 and 16; WM-06): the one part
// that names a task - its key before its title, the handle where its topic has no keys or for a reader who cannot open
// the organization's names - and the key link in sealed text (prompts, an agent's output, a description), which
// resolves a key through the hub when it is followed. Off, every place renders exactly as before.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import Markdown from '../../../src/ui/task-tabs/chat/Markdown';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { keyPieces } from '../../../src/core/work/keys';
import { LinkedText } from '../../../src/ui/task-tabs/chat/LinkedText';
import { KEY_HREF, KeyedText, keyOfHref, remarkKeys, useKeyScope } from '../../../src/ui/work/KeyText';
import { keyedWords, TaskKey, useKeyedText, useLabeler, useStoredLabel } from '../../../src/ui/work/TaskName';
import { taskRow } from '../../core/tasks/world';
import { names, OTHER_TOPIC, putSealed, sealed, TOPIC } from '../../core/work/fixtures';
import { mountWork, pathname, workWorld, type WorkWorld } from './world';

function keyed(t: WorkWorld, overrides: Record<string, unknown> = {}): TaskRow {
  return taskRow(t, { task_id: 'k', number: 42, key: { topic_id: TOPIC, number: 12 }, ...overrides });
}

function Words({ task, title }: { readonly task: string; readonly title: string }) {
  const text = useKeyedText(task, title);
  const label = useStoredLabel(task);
  return (
    <>
      <span data-testid="words">{text}</span>
      <span data-testid="label">{label === null ? 'null' : label.kind}</span>
    </>
  );
}

/** `KeyedText` in the key scope of the page, as a description renders it. */
function KeyedTextOfPage({ text }: { readonly text: string }) {
  const scope = useKeyScope();
  return scope === null ? <>{text}</> : <KeyedText text={text} scope={scope} />;
}

function Labeler({ org, row }: { readonly org: string; readonly row: TaskRow }) {
  const labelOf = useLabeler(org);
  const label = labelOf(row);
  return (
    <>
      <span data-testid="labeler">{keyedWords(label, 'Title', '#42 Title')}</span>
      <span data-testid="labeler.kind">{label === null ? 'null' : label.kind}</span>
    </>
  );
}

describe('the part that names a task', () => {
  it('puts the key before the title for a reader of the names', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    const row = keyed(t);
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, k: row } }));
    mountWork(
      t,
      <>
        <span data-testid="title">
          <TaskKey row={row} />
          Fix the login
        </span>
        <Words task="k" title="Fix the login" />
        <Labeler org={t.org} row={row} />
      </>,
    );
    expect(screen.getByTestId('title')).toHaveTextContent('SEC-12 Fix the login');
    expect(screen.getByTestId('work.key')).toHaveAttribute('data-kind', 'key');
    expect(screen.getByTestId('words')).toHaveTextContent('SEC-12 Fix the login');
    expect(screen.getByTestId('label')).toHaveTextContent('key');
    expect(screen.getByTestId('labeler')).toHaveTextContent('SEC-12 Title');
  });

  it('names a task by its handle where its topic has no keys, and a reader without the names likewise', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    const plain = keyed(t, { task_id: 'p', key: null, number: 7 });
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, p: plain } }));
    const view = mountWork(
      t,
      <>
        <TaskKey row={plain} testId="plain" />
        <TaskKey row={keyed(t, { number: undefined, key: null })} testId="bare" />
        <Words task="p" title="T" />
        <Labeler org={t.org} row={plain} />
      </>,
    );
    expect(screen.getByTestId('plain')).toHaveTextContent('#7');
    expect(screen.getByTestId('plain')).toHaveAttribute('data-kind', 'handle');
    expect(screen.queryByTestId('bare')).toBeNull();
    expect(screen.getByTestId('words')).toHaveTextContent('#7 T');
    // the place's own words keep the handle where the task has no key
    expect(screen.getByTestId('labeler')).toHaveTextContent('#42 Title');
    view.unmount();
    // a support person - or anybody whose verified log gives no organization scope - sees the handle (invariant 16)
    t.store.update('me', (me) => ({ ...me, userId: null }));
    mountWork(t, <TaskKey row={keyed(t)} testId="support" />);
    expect(screen.getByTestId('support')).toHaveTextContent('#42');
  });

  it('names a task whose row the store does not hold by its title alone', async () => {
    const t = await workWorld();
    mountWork(t, <Words task="unknown" title="Fix" />);
    expect(screen.getByTestId('words')).toHaveTextContent(/^Fix$/);
    expect(screen.getByTestId('label')).toHaveTextContent('null');
  });

  it('renders nothing while the switch is off, for an older hub and outside the app', async () => {
    for (const on of [false, null]) {
      const t = await workWorld(on);
      putSealed(t.store, t.org, names(t.org));
      const row = keyed(t);
      t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, k: row } }));
      const view = mountWork(
        t,
        <>
          <TaskKey row={row} />
          <Words task="k" title="Fix" />
          <Labeler org={t.org} row={row} />
        </>,
      );
      expect(screen.queryByTestId('work.key')).toBeNull();
      expect(screen.getByTestId('words')).toHaveTextContent(/^Fix$/);
      expect(screen.getByTestId('label')).toHaveTextContent('null');
      expect(screen.getByTestId('labeler')).toHaveTextContent('#42 Title');
      // off, the labeler names no label at all - not even the handle - so every place keeps its own words
      expect(screen.getByTestId('labeler.kind')).toHaveTextContent('null');
      // nothing of the feature is read
      expect(t.client.calls).toHaveLength(0);
      view.unmount();
    }
    const t = await workWorld();
    render(<TaskKey row={keyed(t)} />);
    expect(screen.queryByTestId('work.key')).toBeNull();
  });
});

describe('the key link in sealed text', () => {
  function scoped(t: WorkWorld) {
    putSealed(t.store, t.org, [
      ...names(t.org),
      sealed(t.org, 9, 'topic.key', OTHER_TOPIC, { key: 'DEV', former_keys: [] }),
    ]);
  }

  it('links a key of a known prefix in a prompt and opens its task', async () => {
    const t = await workWorld();
    scoped(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/12`, () => ({ task_id: 'task-12', current: true }));
    mountWork(t, <LinkedText text="Fixed SEC-12 and OPS-3, see https://example.com/SEC-9 and XYZ-1." />);
    const links = screen.getAllByTestId('work.keyref');
    expect(links.map((link) => link.textContent)).toEqual(['SEC-12', 'OPS-3']);
    // a key inside a URL stays the URL's
    expect(screen.getByRole('link', { name: 'https://example.com/SEC-9' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Task SEC-12' })).toBe(links[0]);
    fireEvent.click(links[0]!);
    await waitFor(() => expect(pathname()).toBe(`/o/${t.org}/t/task-12`));
  });

  it('says why a key opens nothing, beside the key', async () => {
    const t = await workWorld();
    scoped(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${OTHER_TOPIC}/keys/5`, () => {
      throw new HubError('unavailable', 503);
    });
    let release: () => void = () => undefined;
    t.client.on(
      `GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/1`,
      () =>
        new Promise((_, reject) => {
          release = () => reject(new HubError('not_found', 404));
        }),
    );
    mountWork(
      t,
      <p data-testid="sentence">
        <LinkedText text="See SEC-1. Then DEV-5." />
      </p>,
    );
    const [sec, dev] = screen.getAllByTestId('work.keyref');
    sec!.focus();
    fireEvent.click(sec!);
    await waitFor(() => expect(screen.getByTestId('work.keyref.state')).toHaveAttribute('data-state', 'resolving'));
    // while it resolves the link keeps the focus: marked unavailable, not disabled, and a second press asks nothing
    expect(sec).not.toBeDisabled();
    expect(sec).toHaveAttribute('aria-disabled', 'true');
    expect(document.activeElement).toBe(sec);
    fireEvent.click(sec!);
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/1`)).toHaveLength(1);
    await act(async () => release());
    await waitFor(() => expect(screen.getByText('(SEC-1 names no task you can read)')).toBeInTheDocument());
    expect(sec).not.toHaveAttribute('aria-disabled');
    expect(document.activeElement).toBe(sec);
    // the message stands inside the reader's sentence: one period after it, not two
    expect(screen.getByTestId('sentence').textContent).toBe('See SEC-1(SEC-1 names no task you can read). Then DEV-5.');
    dev!.focus();
    fireEvent.click(dev!);
    await waitFor(() => expect(screen.getByText('(DEV-5 could not be opened. Try again)')).toBeInTheDocument());
    expect(document.activeElement).toBe(dev);
    // "Try again" works: the link takes the next press
    fireEvent.click(dev!);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${OTHER_TOPIC}/keys/5`)).toHaveLength(2));
    expect(pathname()).toBe(`/o/${t.org}/page`);
  });

  it('keeps a key link in Markdown, its message and the focus when the names are read again', async () => {
    const t = await workWorld();
    scoped(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/1`, () => {
      throw new HubError('not_found', 404);
    });
    mountWork(t, <Markdown text="See SEC-1." />);
    const link = screen.getByTestId('work.keyref');
    link.focus();
    fireEvent.click(link);
    await waitFor(() => expect(screen.getByText('(SEC-1 names no task you can read)')).toBeInTheDocument());
    // a later name of the organization: the names are a new object - the link stays the same element
    act(() =>
      putSealed(t.store, t.org, [sealed(t.org, 10, 'topic.key', OTHER_TOPIC, { key: 'OPS2', former_keys: [] })]),
    );
    expect(screen.getByTestId('work.keyref')).toBe(link);
    expect(document.activeElement).toBe(link);
    expect(screen.getByText('(SEC-1 names no task you can read)')).toBeInTheDocument();
  });

  it('keeps a key link of plain text, its message and the focus when an earlier key becomes a link', async () => {
    const t = await workWorld();
    scoped(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/1`, () => {
      throw new HubError('not_found', 404);
    });
    mountWork(t, <KeyedTextOfPage text="See NEW-4, then SEC-1." />);
    const link = screen.getByTestId('work.keyref');
    expect(link).toHaveTextContent('SEC-1');
    link.focus();
    fireEvent.click(link);
    await waitFor(() => expect(screen.getByText('(SEC-1 names no task you can read)')).toBeInTheDocument());
    // a later prefix: "NEW-4" before it becomes a link - the pieces after it keep their elements
    act(() =>
      putSealed(t.store, t.org, [sealed(t.org, 11, 'topic.key', OTHER_TOPIC, { key: 'NEW', former_keys: [] })]),
    );
    expect(screen.getAllByTestId('work.keyref').map((node) => node.textContent)).toEqual(['NEW-4', 'SEC-1']);
    expect(screen.getAllByTestId('work.keyref')[1]).toBe(link);
    expect(document.activeElement).toBe(link);
    expect(screen.getByText('(SEC-1 names no task you can read)')).toBeInTheDocument();
  });

  it('links no key in the text shown while the Markdown chunk loads, which the Markdown replaces', async () => {
    const t = await workWorld();
    scoped(t);
    mountWork(
      t,
      <>
        <p data-testid="loading">
          <LinkedText text="See SEC-1 and https://example.com/." keys={false} />
        </p>
        <p data-testid="final">
          <LinkedText text="See SEC-1." />
        </p>
      </>,
    );
    // while it loads: the text and its address link, but no key link that the Markdown would mount anew
    expect(screen.getByTestId('loading')).toHaveTextContent('See SEC-1 and https://example.com/.');
    expect(screen.getByTestId('loading').querySelector('[data-testid="work.keyref"]')).toBeNull();
    expect(screen.getByRole('link', { name: 'https://example.com/' })).toBeInTheDocument();
    expect(screen.getByTestId('final').querySelector('[data-testid="work.keyref"]')).not.toBeNull();
  });

  it('links no key inside an address: path, query or fragment', async () => {
    const t = await workWorld();
    scoped(t);
    const keysOf = (text: string) =>
      keyPieces(text, (prefix) => prefix === 'SEC').flatMap((piece) => (piece.kind === 'key' ? [piece.text] : []));
    expect(keysOf('see https://example.com/?id=SEC-2 and SEC-3')).toEqual(['SEC-3']);
    expect(keysOf('https://example.com/a#SEC-4, www.example.com/x?k=SEC-5&y=1 SEC-6')).toEqual(['SEC-6']);
    expect(keysOf('(https://example.com/p/SEC-7) SEC-8.')).toEqual(['SEC-8']);
    mountWork(t, <LinkedText text="Look at https://example.com/?id=SEC-2 and SEC-3." />);
    expect(screen.getAllByTestId('work.keyref').map((link) => link.textContent)).toEqual(['SEC-3']);
    mountWork(t, <Markdown text={'Look at https://example.com/?id=SEC-12#SEC-13 and SEC-14.'} />);
    expect(screen.getAllByTestId('work.keyref').map((link) => link.textContent)).toEqual(['SEC-3', 'SEC-14']);
  });

  it('links keys in Markdown but not in code or in a link, and leaves the text whole', async () => {
    const t = await workWorld();
    scoped(t);
    mountWork(
      t,
      <Markdown text={'# SEC-1\n\nSee SEC-2 and `SEC-3`.\n\n```\nSEC-4\n```\n\n[SEC-5](https://example.com) DEV-6'} />,
    );
    expect(screen.getAllByTestId('work.keyref').map((link) => link.textContent)).toEqual(['SEC-1', 'SEC-2', 'DEV-6']);
    expect(screen.getByTestId('markdown')).toHaveTextContent('SEC-3');
    expect(screen.getByRole('link', { name: 'SEC-5' })).toHaveAttribute('href', 'https://example.com');
  });

  it('links nothing while the switch is off, for a reader without the names and outside an organization', async () => {
    const text = 'Fixed SEC-12 at https://example.com';
    for (const on of [false, null]) {
      const t = await workWorld(on);
      scoped(t);
      const view = mountWork(
        t,
        <>
          <LinkedText text={text} />
          <Markdown text="SEC-1" />
        </>,
      );
      expect(screen.queryByTestId('work.keyref')).toBeNull();
      view.unmount();
    }
    const t = await workWorld();
    scoped(t);
    t.store.update('me', (me) => ({ ...me, userId: null }));
    const view = mountWork(t, <LinkedText text={text} />);
    expect(screen.queryByTestId('work.keyref')).toBeNull();
    view.unmount();
    // a page outside an organization
    mountWork(t, <LinkedText text={text} />, { at: '/settings' });
    expect(screen.queryByTestId('work.keyref')).toBeNull();
    // outside the app and outside a route: the renderers as before
    render(<LinkedText text={text} />);
    render(<Markdown text="SEC-1" />);
    expect(screen.queryByTestId('work.keyref')).toBeNull();
  });

  it('reads the key of its own address only', () => {
    expect(keyOfHref(`${KEY_HREF}SEC-12`)).toEqual({ text: 'SEC-12', prefix: 'SEC', number: 12 });
    expect(keyOfHref(`${KEY_HREF}sec-12`)).toBeNull();
    expect(keyOfHref('https://example.com')).toBeNull();
  });

  it('turns no text of a link or of code into a key (the plugin)', () => {
    const scope = {
      org: 'o',
      names: { keys: new Map([[TOPIC, { key: 'SEC', former: [] }]]), types: new Map(), statuses: new Map() },
    };
    interface Node {
      type: string;
      value?: string;
      url?: string;
      children?: Node[];
    }
    const tree: Node & { children: Node[] } = {
      type: 'root',
      children: [
        {
          type: 'paragraph',
          children: [
            { type: 'text', value: 'a SEC-1 b' },
            { type: 'inlineCode', value: 'SEC-2' },
          ],
        },
        { type: 'link', url: 'x', children: [{ type: 'text', value: 'SEC-3' }] },
        { type: 'code', value: 'SEC-4' },
        { type: 'paragraph', children: [{ type: 'text' }] },
      ],
    };
    remarkKeys(scope)()(tree);
    expect(tree.children[0]!.children).toEqual([
      { type: 'text', value: 'a ' },
      { type: 'link', url: `${KEY_HREF}SEC-1`, children: [{ type: 'text', value: 'SEC-1' }] },
      { type: 'text', value: ' b' },
      { type: 'inlineCode', value: 'SEC-2' },
    ]);
    expect(tree.children[1]!.children).toEqual([{ type: 'text', value: 'SEC-3' }]);
    expect(tree.children[3]!.children).toEqual([]);
  });

  it('links the keys of a description', async () => {
    const t = await workWorld();
    scoped(t);
    function Description() {
      const scope = useKeyScope();
      return scope === null ? null : <KeyedText text="Blocked by SEC-7." scope={scope} />;
    }
    mountWork(t, <Description />);
    expect(screen.getByTestId('work.keyref')).toHaveAttribute('data-key', 'SEC-7');
  });
});
