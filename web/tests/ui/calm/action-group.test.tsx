// U-WEB-calm-actions (ADR-796): the action group – one primary action, the further harmless ones in a quiet menu, the
// destructive ones as the menu's last group below a divider and in red – with its keyboard menu.
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { type Action, ActionGroup, opensStart, opensUp } from '../../../src/ui/calm/ActionGroup';
import { RowMenu } from '../../../src/ui/calm/RowMenu';
import { mount } from './harness';

function actions() {
  const calls: string[] = [];
  const action = (id: string, label: string, disabled?: boolean): Action => ({
    id,
    label,
    onSelect: () => calls.push(id),
    ...(disabled !== undefined && { disabled }),
  });
  return { calls, action };
}

const items = () => screen.getAllByRole('menuitem').map((item) => item.getAttribute('data-action'));

describe('ActionGroup', () => {
  it('shows one primary action as a button and no menu without further actions', () => {
    const { calls, action } = actions();
    const view = mount(<ActionGroup primary={action('login', 'Log in')} />);
    const primary = screen.getByRole('button', { name: 'Log in' });
    expect(primary).toBe(screen.getByTestId('calm.actions.primary'));
    expect(primary).toHaveAttribute('data-action', 'login');
    expect(primary.className).toContain('bg-blue-700');
    expect(screen.queryByTestId('calm.actions.more')).toBeNull();
    fireEvent.click(primary);
    expect(calls).toEqual(['login']);
    view.update(<ActionGroup primary={action('login', 'Log in', true)} />);
    expect(screen.getByTestId('calm.actions.primary')).toBeDisabled();
  });

  it('gives an action the test id its page names, the default one otherwise', () => {
    const { calls, action } = actions();
    mount(
      <ActionGroup
        primary={{ ...action('login', 'Log in'), testId: 'card.login' }}
        more={[{ ...action('rename', 'Rename'), testId: 'card.rename' }, action('share', 'Share')]}
        destructive={[{ ...action('remove', 'Remove'), testId: 'card.remove' }]}
      />,
    );
    expect(screen.getByTestId('card.login')).toHaveAttribute('data-action', 'login');
    expect(screen.queryByTestId('calm.actions.primary')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.actions.more'));
    expect(screen.getByTestId('card.rename')).toHaveAttribute('data-destructive', 'false');
    expect(screen.getByTestId('card.remove')).toHaveAttribute('data-destructive', 'true');
    expect(screen.getAllByTestId('calm.actions.item').map((item) => item.getAttribute('data-action'))).toEqual([
      'share',
    ]);
    fireEvent.click(screen.getByTestId('card.remove'));
    expect(calls).toEqual(['remove']);
  });

  it('keeps destructive actions out of the row: in the menu, as its last group, in red', async () => {
    const user = userEvent.setup();
    const { calls, action } = actions();
    mount(
      <ActionGroup
        primary={action('login', 'Anmelden')}
        more={[action('rename', 'Umbenennen'), action('share', 'Teilen')]}
        destructive={[action('logout', 'Abmelden'), action('remove', 'Entfernen')]}
      />,
      'de',
    );
    // closed: the row shows the primary action and the quiet menu button, nothing destructive
    expect(screen.getAllByRole('button').map((button) => button.getAttribute('data-testid'))).toEqual([
      'calm.actions.primary',
      'calm.actions.more',
    ]);
    const more = screen.getByRole('button', { name: 'Weitere Aktionen' });
    expect(more).toHaveAttribute('aria-haspopup', 'menu');
    expect(more).toHaveAttribute('aria-expanded', 'false');
    expect(more.className).toContain('h-11 w-11');
    await user.click(more);
    expect(more).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu', { name: 'Weitere Aktionen' });
    expect(more).toHaveAttribute('aria-controls', menu.id);
    expect(items()).toEqual(['rename', 'share', 'logout', 'remove']);
    const group = screen.getByTestId('calm.actions.destructive');
    expect(menu.lastElementChild).toBe(group);
    expect(group.className).toContain('border-t');
    expect(
      within(group)
        .getAllByRole('menuitem')
        .map((item) => item.textContent),
    ).toEqual(['Abmelden', 'Entfernen']);
    for (const item of within(group).getAllByRole('menuitem')) {
      expect(item).toHaveAttribute('data-destructive', 'true');
      expect(item.className).toContain('text-red-800');
    }
    const rename = screen.getByRole('menuitem', { name: 'Umbenennen' });
    expect(rename).toHaveAttribute('data-destructive', 'false');
    expect(rename.className).not.toContain('text-red-800');
    // the opened menu holds the focus on its first action
    expect(rename).toHaveFocus();
    await user.click(screen.getByRole('menuitem', { name: 'Entfernen' }));
    expect(calls).toEqual(['remove']);
    expect(screen.queryByRole('menu')).toBeNull();
    expect(more).toHaveFocus();
  });

  it('is a keyboard menu: arrows, Home, End, Enter and Escape', async () => {
    const user = userEvent.setup();
    const { calls, action } = actions();
    mount(
      <ActionGroup
        more={[action('rename', 'Rename'), action('locked', 'Locked', true), action('share', 'Share')]}
        destructive={[action('remove', 'Remove')]}
        label="More actions for Office"
        testId="subs.actions"
      />,
    );
    const more = screen.getByRole('button', { name: 'More actions for Office' });
    expect(screen.queryByTestId('subs.actions.primary')).toBeNull();
    await user.tab();
    expect(more).toHaveFocus();
    // another key leaves the menu closed, the arrow opens it
    await user.keyboard('a');
    expect(screen.queryByRole('menu')).toBeNull();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menu', { name: 'More actions for Office' })).toBe(screen.getByTestId('subs.actions.menu'));
    const focused = () => (document.activeElement as HTMLElement).getAttribute('data-action');
    expect(focused()).toBe('rename');
    expect(screen.getByRole('menuitem', { name: 'Locked' })).toBeDisabled();
    // a disabled action is passed over
    await user.keyboard('{ArrowDown}');
    expect(focused()).toBe('share');
    await user.keyboard('{ArrowDown}');
    expect(focused()).toBe('remove');
    await user.keyboard('{ArrowDown}');
    expect(focused()).toBe('rename');
    await user.keyboard('{ArrowUp}');
    expect(focused()).toBe('remove');
    await user.keyboard('{Home}');
    expect(focused()).toBe('rename');
    await user.keyboard('{End}');
    expect(focused()).toBe('remove');
    await user.keyboard('x');
    expect(focused()).toBe('remove');
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(more).toHaveFocus();
    expect(calls).toEqual([]);
    // Enter on the button opens the menu, Enter on an action chooses it
    await user.keyboard('{Enter}');
    await user.keyboard('{ArrowDown}');
    await user.keyboard('{Enter}');
    expect(calls).toEqual(['share']);
  });

  it('closes when its button is used again and when the focus leaves the group', async () => {
    const user = userEvent.setup();
    const { action } = actions();
    mount(
      <>
        <ActionGroup more={[action('rename', 'Rename')]} />
        <button type="button">Outside</button>
      </>,
    );
    const more = screen.getByTestId('calm.actions.more');
    await user.click(more);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.click(more);
    expect(screen.queryByRole('menu')).toBeNull();
    await user.click(more);
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'Outside' })).toHaveFocus();
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('closes the menu when the primary action is used', () => {
    const { calls, action } = actions();
    mount(<ActionGroup primary={action('login', 'Log in')} more={[action('rename', 'Rename')]} />);
    fireEvent.click(screen.getByTestId('calm.actions.more'));
    expect(screen.getByRole('menu')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('calm.actions.primary'));
    expect(screen.queryByRole('menu')).toBeNull();
    expect(calls).toEqual(['login']);
  });

  it('keeps the menu while a press on an action has not become a click yet', () => {
    const { action } = actions();
    mount(<ActionGroup more={[action('rename', 'Rename')]} />);
    fireEvent.click(screen.getByTestId('calm.actions.more'));
    // a browser that does not focus a pressed button would report the focus as gone
    expect(fireEvent.mouseDown(screen.getByRole('menuitem', { name: 'Rename' }))).toBe(false);
    expect(screen.getByRole('menu')).toBeInTheDocument();
  });

  it('shows destructive actions alone without a divider and survives a menu without a usable action', async () => {
    const user = userEvent.setup();
    const { calls, action } = actions();
    mount(<ActionGroup destructive={[action('remove', 'Remove', true)]} />);
    const more = screen.getByRole('button', { name: 'More actions' });
    await user.click(more);
    expect(screen.getByTestId('calm.actions.destructive').className).not.toContain('border-t');
    expect(items()).toEqual(['remove']);
    // nothing to focus: the focus stays on the button, the arrow keys do nothing
    expect(more).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowDown' });
    expect(more).toHaveFocus();
    expect(calls).toEqual([]);
  });

  it('opens above its button where below it the menu would end under the bottom navigation or the viewport', () => {
    const rect = (top: number, height: number) => ({ top, bottom: top + height, height }) as DOMRect;
    const bar = document.createElement('nav');
    // no bottom navigation shown: the floor is the viewport's lower edge
    expect(opensUp(rect(600, 200), rect(560, 44), null, 844)).toBe(false);
    expect(opensUp(rect(700, 200), rect(660, 44), null, 844)).toBe(true);
    // not enough room above either: it stays below
    expect(opensUp(rect(120, 200), rect(100, 44), null, 260)).toBe(false);
    // a bottom navigation that is shown is the floor
    document.body.append(bar);
    bar.getClientRects = () => [rect(780, 64)] as unknown as DOMRectList;
    bar.getBoundingClientRect = () => rect(780, 64);
    expect(opensUp(rect(600, 200), rect(560, 44), bar, 844)).toBe(true);
    // a hidden one (above `md`) is none
    bar.getClientRects = () => [] as unknown as DOMRectList;
    expect(opensUp(rect(600, 200), rect(560, 44), bar, 844)).toBe(false);
    bar.remove();
  });

  it('keeps the 8 px gap between the button and a menu above it, and stays inside a clipping frame', () => {
    const rect = (top: number, height: number) => ({ top, bottom: top + height, height }) as DOMRect;
    // the menu above ends 8 px over its button (`mb-2`): it needs its height and the gap above the button
    expect(opensUp(rect(800, 100), rect(108, 44), null, 844)).toBe(true);
    expect(opensUp(rect(800, 100), rect(107, 44), null, 844)).toBe(false);
    // a scroll frame that clips (the capped table, frame top 420 in a 1280 x 720 window): the menu above would end
    // over the frame's top edge and lose its first entry, so it stays below
    const frame = rect(420, 300);
    expect(opensUp(rect(522, 230), rect(470, 44), null, 720, frame)).toBe(false);
    // the frame's lower edge is the floor too: a menu that ends under it opens above where the frame has room
    expect(opensUp(rect(652, 100), rect(600, 44), null, 900, frame)).toBe(true);
    expect(opensUp(rect(552, 100), rect(500, 44), null, 900, frame)).toBe(false);
    expect(opensUp(rect(552, 200), rect(500, 44), null, 900, frame)).toBe(false);
  });

  it('marks the opened menu above its button by what the page shows around it, only where it is asked to', () => {
    const { action } = actions();
    const tall = 2000;
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const menu = this.getAttribute('role') === 'menu';
      return { top: menu ? tall : 900, bottom: menu ? tall + 100 : 944, height: menu ? 100 : 44 } as DOMRect;
    };
    try {
      const view = mount(<ActionGroup flipUp more={[action('edit', 'Edit')]} />);
      expect(screen.getByTestId('calm.actions')).toHaveAttribute('data-flips-up', 'true');
      fireEvent.click(screen.getByTestId('calm.actions.more'));
      expect(screen.getByRole('menu')).toHaveAttribute('data-up', 'true');
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
      expect(screen.queryByRole('menu')).toBeNull();
      // without the opt-in the menu opens below as it always did, whatever is around it
      view.update(<ActionGroup more={[action('edit', 'Edit')]} />);
      expect(screen.getByTestId('calm.actions')).not.toHaveAttribute('data-flips-up');
      fireEvent.click(screen.getByTestId('calm.actions.more'));
      expect(screen.getByRole('menu')).not.toHaveAttribute('data-up');
      expect(screen.getByRole('menu').className).not.toContain('data-[up=true]');
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
    fireEvent.click(screen.getByTestId('calm.actions.more'));
    expect(screen.getByRole('menu')).not.toHaveAttribute('data-up');
  });

  it('opens from the start of its group where from its end the menu would leave the viewport on the left', () => {
    const box = (left: number, width: number) => ({ left, right: left + width, width }) as DOMRect;
    // a phone (412 px): the group at the page's left edge is narrower than the menu, which would start at -30
    expect(opensStart(box(-30, 220), box(20, 170), 412)).toBe(true);
    // from the group's start it would leave the viewport on the right: it stays at the end
    expect(opensStart(box(-30, 220), box(200, 170), 412)).toBe(false);
    // a menu inside the viewport keeps its place at the end of the group
    expect(opensStart(box(0, 220), box(20, 240), 412)).toBe(false);
    expect(opensStart(box(1000, 220), box(1050, 170), 1280)).toBe(false);
  });

  it('marks the opened menu at the start of its group by the viewport, only where it is asked to', () => {
    const { action } = actions();
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const menu = this.getAttribute('role') === 'menu';
      return (menu ? { left: -30, right: 190, width: 220 } : { left: 20, right: 190, width: 170 }) as DOMRect;
    };
    const width = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 412 });
    try {
      const view = mount(<ActionGroup flipStart more={[action('edit', 'Edit')]} />);
      expect(screen.getByTestId('calm.actions')).toHaveAttribute('data-flips-start', 'true');
      fireEvent.click(screen.getByTestId('calm.actions.more'));
      expect(screen.getByRole('menu')).toHaveAttribute('data-start', 'true');
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
      // without the opt-in the menu stays at the end of its group as it always did
      view.update(<ActionGroup more={[action('edit', 'Edit')]} />);
      expect(screen.getByTestId('calm.actions')).not.toHaveAttribute('data-flips-start');
      fireEvent.click(screen.getByTestId('calm.actions.more'));
      expect(screen.getByRole('menu')).not.toHaveAttribute('data-start');
      expect(screen.getByRole('menu').className).not.toContain('data-[start=true]');
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: width });
    }
  });

  it('keeps an existing row menu in a capped scroll frame opening downward; an opted-in one flips only with room', () => {
    const { action } = actions();
    const original = HTMLElement.prototype.getBoundingClientRect;
    // the capped table of the desktop (`md:max-h-[480px] md:overflow-y-auto`): frame 420-720, the row's button at the
    // frame's lower edge, so a menu below ends under the frame
    let button = { top: 660, height: 44 };
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      if (this.getAttribute('role') === 'menu') return { top: 712, bottom: 942, height: 230 } as DOMRect;
      if (this.dataset.frame === 'true') return { top: 420, bottom: 720, height: 300 } as DOMRect;
      return { top: button.top, bottom: button.top + button.height, height: button.height } as DOMRect;
    };
    const framed = (flip: boolean) => (
      <div data-frame="true" style={{ overflowY: 'auto', maxHeight: 300 }}>
        <RowMenu
          name="Office"
          items={[action('edit', 'Edit'), action('stop', 'Stop')]}
          {...(flip && { flipUp: true })}
        />
      </div>
    );
    try {
      // an existing user (SessionsTab, OperationsTab, ConsumptionTab): no opt-in, develop's menu below
      const view = mount(framed(false));
      fireEvent.click(screen.getByTestId('calm.row-menu.more'));
      expect(screen.getByRole('menu')).not.toHaveAttribute('data-up');
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
      // opted in (the WM-19a rows): room above inside the frame (660 - 8 - 230 >= 420), so it flips
      view.update(framed(true));
      fireEvent.click(screen.getByTestId('calm.row-menu.more'));
      expect(screen.getByRole('menu')).toHaveAttribute('data-up', 'true');
      fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
      // no room above inside the frame (480 - 8 - 230 < 420): it stays below, never clipped at the frame's top
      button = { top: 480, height: 44 };
      fireEvent.click(screen.getByTestId('calm.row-menu.more'));
      expect(screen.getByRole('menu')).toHaveAttribute('data-up', 'false');
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });
});
