// U-WEB-work-dnd (ADR-906 section 10, "Drag and drop shows nothing the hub has not answered", "Accessibility"; WM-06):
// the one drag-and-drop behaviour - by pointer and touch, by keyboard and by the menu "Move to …" - with its pending
// mark until the hub answers, the hub's state afterwards (the new place, or the old place with the refusal in words),
// and every step announced.
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { keepMove } from '../../../src/core/store/slices/work';
import { isPending, placeOf } from '../../../src/core/work/dnd';
import {
  Announcer,
  DragHandle,
  type DragDrop,
  DropTarget,
  MoveMenu,
  PendingMark,
  Refusal,
  refusalText,
  useDragDrop,
} from '../../../src/ui/work/DragDrop';
import { mountWork, workWorld, wrapperOf } from './world';

const TARGETS = ['todo', 'inProgress', 'completed'];
const NAMES: Record<string, string> = { todo: 'To do', inProgress: 'Begun', completed: 'Completed' };

/** A place with two items in three targets; `home` is where the hub has each item; `hidden`: targets that show none. */
function Board({
  home,
  onMove,
  hidden = [],
  place,
}: {
  readonly home: Record<string, string>;
  readonly onMove: (item: string, to: string) => Promise<void>;
  readonly hidden?: readonly string[];
  readonly place?: string;
}) {
  const drag: DragDrop = useDragDrop({
    targets: TARGETS,
    targetName: (target) => NAMES[target]!,
    itemName: (item) => `Task ${item}`,
    onMove,
    ...(place === undefined ? {} : { place }),
  });
  return (
    <div>
      <Announcer drag={drag} />
      {TARGETS.map((target) => (
        <DropTarget key={target} drag={drag} target={target}>
          <section data-testid={`zone.${target}`}>
            {Object.keys(home)
              .filter((item) => !hidden.includes(target) && placeOf(drag.state, item, home[item]!) === target)
              .map((item) => (
                <div key={item} data-testid={`item.${item}`}>
                  <DragHandle drag={drag} item={item} from={home[item]!} testId={`handle.${item}`} />
                  <MoveMenu drag={drag} item={item} from={home[item]!} testId={`menu.${item}`} />
                  {isPending(drag.state, item) && <PendingMark testId={`pending.${item}`} />}
                </div>
              ))}
          </section>
        </DropTarget>
      ))}
      <Refusal drag={drag} />
    </div>
  );
}

const live = () => screen.getByTestId('work.dnd.live').textContent;

afterEach(() => {
  vi.restoreAllMocks();
});

describe('the focus rule (the keyboard stays with the moved item)', () => {
  /** A move the test answers: `accept` or `refuse` it. */
  function held() {
    const answer: { accept: () => void; refuse: (error: unknown) => void } = {
      accept: () => undefined,
      refuse: () => undefined,
    };
    const onMove = vi.fn(
      () =>
        new Promise<void>((resolve, reject) => {
          answer.accept = resolve;
          answer.refuse = reject;
        }),
    );
    return { answer, onMove };
  }
  const focused = () => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName;
  const inZone = (zone: string, id: string) => within(screen.getByTestId(`zone.${zone}`)).getByTestId(id);

  it('keeps the handle focused at the drop place, after the hub accepts and when the store moves the item', async () => {
    const t = await workWorld();
    const { answer, onMove } = held();
    const view = mountWork(t, <Board home={{ a: 'todo', b: 'inProgress' }} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // the item is mounted anew at its drop place: its new handle has the focus, not the page's body
    expect(document.activeElement).toBe(inZone('inProgress', 'handle.a'));
    expect(document.activeElement).not.toBe(handle);
    // the write resolves once the store holds the hub's answer (`onMove`'s contract): the page has the item there first
    view.update(<Board home={{ a: 'inProgress', b: 'inProgress' }} onMove={onMove} />);
    await act(async () => answer.accept());
    expect(document.activeElement).toBe(inZone('inProgress', 'handle.a'));
  });

  it('gives the focus back to the handle at the old place on a refusal and on a failed write, and after "Dismiss"', async () => {
    for (const error of [new HubError('conflict', 409, { reason: 'transition' }), new Error('network')]) {
      const t = await workWorld();
      const { answer, onMove } = held();
      const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
      const handle = screen.getByTestId('handle.a');
      handle.focus();
      fireEvent.keyDown(handle, { key: 'Enter' });
      fireEvent.keyDown(handle, { key: 'ArrowDown' });
      fireEvent.keyDown(handle, { key: ' ' });
      await act(async () => answer.refuse(error));
      expect(screen.getByTestId('work.dnd.refused')).toBeInTheDocument();
      expect(document.activeElement).toBe(inZone('todo', 'handle.a'));
      // "Dismiss" goes away with the refusal: the focus returns to the handle
      screen.getByTestId('work.dnd.refused.dismiss').focus();
      fireEvent.click(screen.getByTestId('work.dnd.refused.dismiss'));
      expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
      expect(document.activeElement).toBe(inZone('todo', 'handle.a'));
      view.unmount();
    }
  });

  it('gives the focus to "Move to …" at the new place after a move from the menu, also on a refusal', async () => {
    const t = await workWorld();
    const { answer, onMove } = held();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    fireEvent.click(screen.getByTestId('menu.a'));
    fireEvent.click(within(screen.getByTestId('menu.a.list')).getByText('Completed'));
    expect(document.activeElement).toBe(inZone('completed', 'menu.a'));
    await act(async () => answer.refuse(new HubError('forbidden', 403)));
    expect(document.activeElement).toBe(inZone('todo', 'menu.a'));
  });

  it('gives the focus to the handle after a drop by pointer and keeps it after a cancel', async () => {
    const t = await workWorld();
    const { onMove } = held();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    handle.setPointerCapture = vi.fn();
    // Escape puts it back: the handle keeps the focus
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'Escape' });
    expect(document.activeElement).toBe(handle);
    // a pointer drop elsewhere: the handle at the drop place takes the focus
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 5, clientY: 5 });
    Object.defineProperty(document, 'elementFromPoint', {
      value: () => screen.getByTestId('zone.completed'),
      configurable: true,
    });
    fireEvent.pointerUp(handle, { clientX: 9, clientY: 9 });
    expect(document.activeElement).toBe(inZone('completed', 'handle.a'));
  });

  it('gives the focus to a handle that is mounted only a render after the drop (an item the place shows later)', async () => {
    const t = await workWorld();
    const { onMove } = held();
    const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} hidden={['completed']} />);
    const handle = screen.getByTestId('handle.a');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // the drop place shows the item not yet: no control of it is mounted, the focus is on the page's body
    expect(focused()).toBe('BODY');
    // the place shows it a render later, with no step of the move in between: its handle takes the focus as it mounts
    view.update(<Board home={{ a: 'todo' }} onMove={onMove} />);
    expect(document.activeElement).toBe(inZone('completed', 'handle.a'));
  });

  it('takes no focus a person moved on purpose, and none after the move is over', async () => {
    const t = await workWorld();
    const { answer, onMove } = held();
    const view = mountWork(
      t,
      <>
        <button type="button" data-testid="elsewhere" />
        <Board home={{ a: 'todo' }} onMove={onMove} />
      </>,
    );
    const handle = screen.getByTestId('handle.a');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: ' ' });
    screen.getByTestId('elsewhere').focus();
    await act(async () => answer.refuse(new HubError('conflict', 409, { reason: 'hierarchy' })));
    expect(focused()).toBe('elsewhere');
    fireEvent.click(screen.getByTestId('work.dnd.refused.dismiss'));
    // the move is over: a later new mount of the item takes no focus from the body
    (document.activeElement as HTMLElement).blur();
    view.update(
      <>
        <button type="button" data-testid="elsewhere" />
        <Board home={{ a: 'completed' }} onMove={onMove} />
      </>,
    );
    expect(focused()).toBe('BODY');
  });
});

describe('the keyboard', () => {
  it('lifts, chooses a target, drops and waits for the hub, then shows the hub state', async () => {
    const t = await workWorld();
    let accept: () => void = () => undefined;
    const home = { a: 'todo', b: 'inProgress' };
    const onMove = vi.fn(() => new Promise<void>((resolve) => (accept = resolve)));
    const view = mountWork(t, <Board home={home} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    expect(handle).toHaveAccessibleName('Move Task a');
    expect(handle).toHaveAccessibleDescription(/press Space or Enter to pick up/);
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    expect(handle).toHaveAttribute('aria-pressed', 'true');
    expect(live()).toBe('Task a picked up, over To do.');
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    expect(live()).toBe('Over Begun.');
    expect(screen.getByTestId('zone.inProgress').parentElement).toHaveAttribute('data-drop-over', 'true');
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'ArrowUp' });
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    expect(live()).toBe('Over Completed.');
    // a key that moves nothing
    fireEvent.keyDown(handle, { key: 'x' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // pending: at the drop place with its mark, every handle and menu waits
    expect(onMove).toHaveBeenCalledWith('a', 'completed');
    expect(within(screen.getByTestId('zone.completed')).getByTestId('pending.a')).toHaveTextContent(
      'Waiting for confirmation',
    );
    expect(live()).toBe('Task a moved to Completed, waiting for confirmation.');
    // while a move waits the controls stay focusable and ignore activation (aria-disabled, not disabled)
    expect(screen.getByTestId('handle.b')).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('handle.b')).toBeEnabled();
    expect(screen.getByTestId('menu.b')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.keyDown(screen.getByTestId('handle.b'), { key: ' ' });
    expect(screen.getByTestId('handle.b')).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByTestId('menu.b'));
    expect(screen.queryByTestId('menu.b.list')).toBeNull();
    // the hub accepts: the store holds its answer, so the page has the item there
    await act(async () => accept());
    view.update(<Board home={{ ...home, a: 'completed' }} onMove={onMove} />);
    expect(screen.queryByTestId('pending.a')).toBeNull();
    expect(within(screen.getByTestId('zone.completed')).getByTestId('item.a')).toBeInTheDocument();
    expect(live()).toBe('Task a is now in Completed.');
  });

  it('puts the item back with Escape, on its own place and when the handle loses the focus', async () => {
    const t = await workWorld();
    const onMove = vi.fn(async () => undefined);
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    fireEvent.keyDown(handle, { key: 'Enter' });
    fireEvent.keyDown(handle, { key: 'Escape' });
    expect(live()).toBe('Task a put back.');
    expect(handle).toHaveAttribute('aria-pressed', 'false');
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: ' ' });
    expect(live()).toBe('Task a put back.');
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.blur(handle);
    expect(handle).toHaveAttribute('aria-pressed', 'false');
    // Escape and the arrows mean nothing to a handle that is not lifted
    fireEvent.keyDown(handle, { key: 'Escape' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.blur(handle);
    expect(onMove).not.toHaveBeenCalled();
  });
});

describe('the hub refuses a move', () => {
  it.each([
    [
      new HubError('conflict', 409, { reason: 'condition', conditions: ['assignee_required', 'children_done', 'x'] }),
      'condition',
      'Task a was not moved to Completed: it first needs a person, all children completed, a condition of the workflow.',
    ],
    [
      new HubError('conflict', 409, { reason: 'transition' }),
      'transition',
      'Task a was not moved: the workflow has no move to Completed.',
    ],
    [
      new HubError('conflict', 409, { reason: 'hierarchy' }),
      'hierarchy',
      'Task a was not moved: the move would break the hierarchy of its parent and children.',
    ],
    [new HubError('forbidden', 403), 'forbidden', 'Task a was not moved: you may not change it.'],
    [new Error('network'), 'failed', 'Task a was not moved: the change could not be saved. Try again.'],
  ])('shows the item at its old place with the reason in words (%#)', async (error, reason, words) => {
    const t = await workWorld();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={() => Promise.reject(error)} />);
    fireEvent.click(screen.getByTestId('menu.a'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Completed' }));
    await waitFor(() => expect(screen.getByTestId('work.dnd.refused')).toHaveAttribute('data-reason', reason));
    expect(screen.getByTestId('work.dnd.refused')).toHaveTextContent(words);
    // said once: by the live region, not a second time by an alert
    expect(live()).toBe(words);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(within(screen.getByTestId('zone.todo')).getByTestId('item.a')).toBeInTheDocument();
    expect(screen.queryByTestId('pending.a')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
  });

  it('says a refusal in German', async () => {
    const t = await workWorld();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={() => Promise.reject(new HubError('not_found', 404))} />, {
      locale: 'de',
    });
    fireEvent.click(screen.getByTestId('menu.a'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Completed' }));
    await waitFor(() =>
      expect(screen.getByTestId('work.dnd.refused')).toHaveTextContent('Task a wurde nicht verschoben'),
    );
    const t2 = (key: string, values?: Record<string, string | number>) => `${key}${JSON.stringify(values ?? {})}`;
    expect(refusalText(t2, 'condition', [], 'A', 'B')).toContain('work.condition.other');
  });
});

describe('the menu "Move to …"', () => {
  it('offers the other targets, is used with the keyboard and closes with Escape and on leaving it', async () => {
    const t = await workWorld();
    const onMove = vi.fn(async () => undefined);
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    const button = screen.getByTestId('menu.a');
    // the visible words stand first in the name (WCAG 2.5.3)
    expect(button).toHaveAccessibleName('Move to … – Task a');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(button);
    const menu = screen.getByRole('menu', { name: 'Move Task a to' });
    const items = within(menu).getAllByRole('menuitem');
    expect(items.map((item) => item.textContent)).toEqual(['Begun', 'Completed']);
    await waitFor(() => expect(items[0]).toHaveFocus());
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(items[0]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'Tab' });
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(button).toHaveFocus();
    // leaving the menu closes it; a focus inside it keeps it
    fireEvent.click(button);
    const again = screen.getByRole('menu');
    fireEvent.blur(again, { relatedTarget: within(again).getAllByRole('menuitem')[1] });
    expect(screen.getByRole('menu')).toBeInTheDocument();
    fireEvent.blur(again, { relatedTarget: document.body });
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.click(button);
    fireEvent.click(button);
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.click(button);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await waitFor(() => expect(onMove).toHaveBeenCalledWith('a', 'inProgress'));
  });
});

describe('a menu with more than ten targets', () => {
  /** One item that can go to twelve targets. */
  function Many({ onMove }: { readonly onMove: (item: string, to: string) => Promise<void> }) {
    const drag = useDragDrop({
      targets: Array.from({ length: 12 }, (_, n) => `t${n + 1}`),
      targetName: (target) => `Status ${target.slice(1)}`,
      itemName: () => 'Task a',
      onMove,
    });
    return <MoveMenu drag={drag} item="a" from="here" testId="menu.a" />;
  }

  it('shows ten and a search with the focus, which finds the others, by keyboard alone', async () => {
    const t = await workWorld();
    const onMove = vi.fn(async () => undefined);
    mountWork(t, <Many onMove={onMove} />);
    const button = screen.getByTestId('menu.a');
    fireEvent.click(button);
    const search = screen.getByRole('searchbox', { name: 'Move Task a to: Search' });
    expect(search).toHaveFocus();
    expect(screen.getAllByRole('menuitem')).toHaveLength(10);
    expect(screen.getByTestId('menu.a.list.found')).toHaveTextContent('Showing 10 of 12');
    // a key that is typed is the field's own: the menu stays as it is
    expect(fireEvent.keyDown(search, { key: 's' })).toBe(true);
    expect(search).toHaveFocus();
    expect(screen.getAllByRole('menuitem')).toHaveLength(10);
    // the arrow down leads into the menu, the arrow up from its first item back
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    expect(screen.getAllByRole('menuitem')[0]).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowUp' });
    expect(search).toHaveFocus();
    fireEvent.change(search, { target: { value: 'nothing' } });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(screen.getByTestId('menu.a.list.found')).toHaveTextContent('Nothing matches the search');
    fireEvent.change(search, { target: { value: 'STATUS 12' } });
    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual(['Status 12']);
    expect(screen.getByTestId('menu.a.list.found')).toBeEmptyDOMElement();
    fireEvent.keyDown(search, { key: 'Escape' });
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(button).toHaveFocus();
    // it opens again without the search of before
    fireEvent.click(button);
    expect(screen.getByRole('searchbox')).toHaveValue('');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('menuitem'));
    await waitFor(() => expect(onMove).toHaveBeenCalledWith('a', 't12'));
  });
});

describe('a move the place keeps while it is not shown (option `place`)', () => {
  function answered() {
    const answer: { accept: () => void; refuse: (error: unknown) => void } = {
      accept: () => undefined,
      refuse: () => undefined,
    };
    const onMove = vi.fn(
      () =>
        new Promise<void>((resolve, reject) => {
          answer.accept = resolve;
          answer.refuse = reject;
        }),
    );
    return { answer, onMove };
  }
  const CONDITION = new HubError('conflict', 409, { reason: 'condition', conditions: ['assignee_required'] });

  /** Drops item `a` on "Begun" by keyboard. */
  function dropOnBegun() {
    const handle = screen.getByTestId('handle.a');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
  }

  it('shows a refusal that arrived after the person left, back at the old place, until it is dismissed', async () => {
    const t = await workWorld();
    const { answer, onMove } = answered();
    const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    dropOnBegun();
    expect(t.store.getState().work.moves.list).toMatchObject({ phase: 'pending', item: 'a', to: 'inProgress' });
    view.unmount();
    await act(async () => answer.refuse(CONDITION));
    expect(t.store.getState().work.moves.list).toMatchObject({ phase: 'refused', reason: 'condition' });
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    expect(screen.getByTestId('work.dnd.refused')).toHaveTextContent('Task a was not moved to Begun');
    expect(within(screen.getByTestId('zone.todo')).getByTestId('item.a')).toBeInTheDocument();
    expect(live()).toBe('Task a was not moved to Begun: it first needs a person.');
    fireEvent.click(screen.getByTestId('work.dnd.refused.dismiss'));
    expect(t.store.getState().work.moves).toEqual({});
  });

  it('says a kept refusal only after the place mounted (a live region that holds its text at mount says nothing)', async () => {
    const t = await workWorld();
    keepMove(t.store, 'list', {
      phase: 'refused',
      item: 'a',
      from: 'todo',
      to: 'inProgress',
      reason: 'condition',
      conditions: ['assignee_required'],
    });
    // the region's text at each commit: empty when it mounts, the refusal right after
    const texts: string[] = [];
    function Watch() {
      const drag = useDragDrop({
        targets: TARGETS,
        targetName: (target) => NAMES[target]!,
        itemName: (item) => `Task ${item}`,
        onMove: () => Promise.resolve(),
        place: 'list',
      });
      texts.push(drag.message);
      return <Announcer drag={drag} />;
    }
    mountWork(t, <Watch />);
    expect(texts[0]).toBe('');
    expect(live()).toBe('Task a was not moved to Begun: it first needs a person.');
  });

  it('drops a kept refusal that another part of the same place dismissed', async () => {
    const t = await workWorld();
    const { answer, onMove } = answered();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    dropOnBegun();
    await act(async () => answer.refuse(CONDITION));
    expect(screen.getByTestId('work.dnd.refused')).toBeInTheDocument();
    // dismissed elsewhere (the list above another grouping): gone here too
    act(() => keepMove(t.store, 'list', { phase: 'idle' }));
    expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
  });

  it('keeps nothing once the hub accepted while the person was away', async () => {
    const t = await workWorld();
    const { answer, onMove } = answered();
    const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    dropOnBegun();
    view.unmount();
    await act(async () => answer.accept());
    expect(t.store.getState().work.moves).toEqual({});
    mountWork(t, <Board home={{ a: 'inProgress' }} onMove={onMove} place="list" />);
    expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
    expect(screen.queryByTestId('pending.a')).toBeNull();
  });

  it("shows a move that still waits when the place is shown again, and follows the hub's answer then", async () => {
    for (const [settle, refused] of [
      [(answer: { refuse: (error: unknown) => void }) => answer.refuse(CONDITION), true],
      [(answer: { accept: () => void }) => answer.accept(), false],
    ] as const) {
      const t = await workWorld();
      const { answer, onMove } = answered();
      const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
      dropOnBegun();
      view.unmount();
      const again = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
      // at its drop place with the mark, and nothing else can be lifted meanwhile
      expect(within(screen.getByTestId('zone.inProgress')).getByTestId('pending.a')).toBeInTheDocument();
      await act(async () => settle(answer as never));
      if (refused) {
        expect(screen.getByTestId('work.dnd.refused')).toHaveAttribute('data-reason', 'condition');
        expect(live()).toBe('Task a was not moved to Begun: it first needs a person.');
      } else {
        expect(screen.queryByTestId('pending.a')).toBeNull();
        expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
      }
      again.unmount();
    }
  });

  it('leaves its waiting move as it is when the store holds another waiting move of the place', async () => {
    const t = await workWorld();
    const { onMove } = answered();
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    dropOnBegun();
    const waiting = t.store.getState().work.moves.list!;
    act(() => keepMove(t.store, 'list', { ...waiting }));
    expect(within(screen.getByTestId('zone.inProgress')).getByTestId('pending.a')).toBeInTheDocument();
    expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
  });

  it('writes no answer into the store of a later sign-in', async () => {
    const t = await workWorld();
    const { answer, onMove } = answered();
    const view = mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} place="list" />);
    dropOnBegun();
    view.unmount();
    act(() => t.store.reset());
    // the later sign-in made the same move again and waits for its own answer
    const again = { phase: 'pending', item: 'a', from: 'todo', to: 'inProgress' } as const;
    act(() => keepMove(t.store, 'list', again));
    await act(async () => answer.refuse(CONDITION));
    expect(t.store.getState().work.moves).toEqual({ list: again });
  });
});

describe('the state of a place', () => {
  it('ignores a step that does not fit: no lift or menu move while one waits, no drop or cancel of nothing', async () => {
    const t = await workWorld();
    let accept: () => void = () => undefined;
    const onMove = vi.fn(() => new Promise<void>((resolve) => (accept = resolve)));
    const { result } = renderHook(
      () => useDragDrop({ targets: TARGETS, targetName: (x) => x, itemName: (x) => x, onMove }),
      { wrapper: wrapperOf(t) },
    );
    const current = () => result.current;
    act(() => current().over('todo'));
    act(() => current().drop());
    act(() => current().cancel());
    act(() => current().move('a', 'todo', 'todo'));
    expect(current().state.phase).toBe('idle');
    expect(current().message).toBe('');
    act(() => current().move('a', 'todo', 'completed'));
    expect(current().state).toMatchObject({ phase: 'pending', item: 'a', to: 'completed' });
    const waiting = current().message;
    act(() => current().lift('b', 'todo'));
    act(() => current().move('b', 'todo', 'completed'));
    expect(current().state).toMatchObject({ phase: 'pending', item: 'a' });
    // nothing is said either: the live region still says that the first move waits
    expect(current().message).toBe(waiting);
    expect(onMove).toHaveBeenCalledTimes(1);
    await act(async () => accept());
    expect(current().state.phase).toBe('idle');
  });

  it('asks the step of a place before a move: its answer moves with its detail, nothing while a move waits', async () => {
    const t = await workWorld();
    let accept: () => void = () => undefined;
    const onMove = vi.fn(
      (_item: string, _to: string, _detail?: string) => new Promise<void>((resolve) => (accept = resolve)),
    );
    const { result } = renderHook(
      () => useDragDrop({ targets: TARGETS, targetName: (x) => x, itemName: (x) => x, onMove }),
      { wrapper: wrapperOf(t) },
    );
    const current = () => result.current;
    // no step is open: an answer and a withdrawal do nothing
    act(() => current().answer('r1'));
    act(() => current().withdraw());
    expect(current().asking).toBeNull();
    expect(onMove).not.toHaveBeenCalled();
    act(() => current().ask('a', 'todo', 'completed'));
    expect(current().asking).toEqual({ item: 'a', from: 'todo', to: 'completed' });
    // withdrawn without a menu mounted: no move, and the focus stays where it is
    act(() => current().withdraw());
    expect(current().asking).toBeNull();
    expect(current().state.phase).toBe('idle');
    act(() => current().ask('a', 'todo', 'completed'));
    act(() => current().answer('r1'));
    expect(onMove).toHaveBeenCalledWith('a', 'completed', 'r1');
    expect(current().asking).toBeNull();
    expect(current().state).toMatchObject({ phase: 'pending', item: 'a', to: 'completed' });
    // while a move waits no step opens
    act(() => current().ask('b', 'todo', 'completed'));
    expect(current().asking).toBeNull();
    await act(async () => accept());
    expect(current().state.phase).toBe('idle');
  });

  it('gives each control one ref function across renders, so React calls it only as the control mounts or goes', async () => {
    const t = await workWorld();
    const { result, rerender } = renderHook(
      () => useDragDrop({ targets: TARGETS, targetName: (x) => x, itemName: (x) => x, onMove: async () => undefined }),
      { wrapper: wrapperOf(t) },
    );
    const handle = result.current.control('handle', 'a');
    const menu = result.current.control('menu', 'a');
    rerender();
    act(() => result.current.lift('a', 'todo'));
    expect(result.current.control('handle', 'a')).toBe(handle);
    expect(result.current.control('menu', 'a')).toBe(menu);
    expect(menu).not.toBe(handle);
    expect(result.current.control('handle', 'b')).not.toBe(handle);
  });
});

describe('the pointer and touch', () => {
  function zoneAt(target: string | null) {
    const element = target === null ? document.body : screen.getByTestId(`zone.${target}`);
    // jsdom lays nothing out: the element under the pointer is the one the test names
    Object.defineProperty(document, 'elementFromPoint', { value: () => element, configurable: true });
  }

  it('lifts on press, follows the pointer over the targets and drops where it is let go', async () => {
    const t = await workWorld();
    const onMove = vi.fn(async () => undefined);
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    handle.setPointerCapture = vi.fn();
    // only the main button lifts
    fireEvent.pointerDown(handle, { button: 2, pointerId: 1, clientX: 5, clientY: 5 });
    expect(handle).toHaveAttribute('data-lifted', 'false');
    fireEvent.pointerMove(handle, { clientX: 6, clientY: 6 });
    fireEvent.pointerUp(handle, { clientX: 6, clientY: 6 });
    fireEvent.pointerCancel(handle);
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 5, clientY: 5 });
    expect(handle).toHaveAttribute('data-lifted', 'true');
    expect(screen.getByTestId('work.dnd.ghost')).toHaveTextContent('Task a');
    zoneAt('inProgress');
    fireEvent.pointerMove(handle, { clientX: 40, clientY: 80 });
    expect(screen.getByTestId('work.dnd.ghost')).toHaveStyle({ left: '40px', top: '80px' });
    expect(live()).toBe('Over Begun.');
    zoneAt(null);
    fireEvent.pointerMove(handle, { clientX: 41, clientY: 81 });
    expect(live()).toBe('Over Begun.');
    // the focus leaves while the pointer drags: the drag goes on
    fireEvent.blur(handle);
    expect(handle).toHaveAttribute('data-lifted', 'true');
    zoneAt('completed');
    fireEvent.pointerUp(handle, { clientX: 50, clientY: 90 });
    expect(onMove).toHaveBeenCalledWith('a', 'completed');
    expect(screen.queryByTestId('work.dnd.ghost')).toBeNull();
  });

  it('puts the item back when it is let go outside every target or the system cancels', async () => {
    const t = await workWorld();
    const onMove = vi.fn(async () => undefined);
    mountWork(t, <Board home={{ a: 'todo' }} onMove={onMove} />);
    const handle = screen.getByTestId('handle.a');
    handle.setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1 });
    zoneAt(null);
    fireEvent.pointerUp(handle, { clientX: 1, clientY: 1 });
    expect(live()).toBe('Task a put back.');
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1 });
    fireEvent.pointerCancel(handle);
    expect(handle).toHaveAttribute('data-lifted', 'false');
    expect(onMove).not.toHaveBeenCalled();
  });
});
