// The account menu of the header by keyboard, focus and pointer (`src/ui/shell/AccountMenu.tsx`); its look, its entries
// and the connection in it: `design.test.tsx`.
import { act, fireEvent, render, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { Header } from '../../../src/ui/shell/Header';
import { ORIGIN } from '../../core/account/hub';
import { renderApp } from '../harness';

/** The header of a signed-in person, with another control of the page beside it. */
async function header() {
  const harness = await renderApp('/login');
  const env = { app: harness.app, credentials: harness.auth, origin: ORIGIN };
  const page = render(
    <AppEnvProvider value={env}>
      <MemoryRouter initialEntries={['/o/o1']}>
        <Header items={[]} />
        <button type="button">Elsewhere</button>
      </MemoryRouter>
    </AppEnvProvider>,
  );
  act(() => {
    harness.app.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: 'o1' }));
  });
  const own = within(page.container);
  const button = await own.findByTestId('shell.settings');
  const menu = () => own.queryByTestId('shell.account.menu');
  return { harness, own, button, menu };
}

describe('the account menu', () => {
  it('opens with the down arrow on its button and with no other key', async () => {
    const { own, button, menu } = await header();
    // another key keeps its default
    expect(fireEvent.keyDown(button, { key: 'a' })).toBe(true);
    expect(menu()).toBeNull();
    expect(fireEvent.keyDown(button, { key: 'ArrowDown' })).toBe(false);
    expect(menu()).toBeVisible();
    expect(document.activeElement).toBe(own.getByTestId('shell.account.profile'));
  });

  it('moves down and to the end, round after the last entry, and leaves other keys alone', async () => {
    const { own, button, menu } = await header();
    fireEvent.click(button);
    fireEvent.keyDown(menu()!, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(own.getByTestId('shell.account.preferences'));
    fireEvent.keyDown(menu()!, { key: 'End' });
    expect(document.activeElement).toBe(own.getByTestId('shell.account.signout'));
    expect(fireEvent.keyDown(menu()!, { key: 'a' })).toBe(true);
    expect(document.activeElement).toBe(own.getByTestId('shell.account.signout'));
    fireEvent.keyDown(menu()!, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(own.getByTestId('shell.account.profile'));
  });

  it('closes when the focus leaves it, not while the focus moves in it', async () => {
    const { own, button, menu } = await header();
    fireEvent.click(button);
    act(() => own.getByTestId('shell.account.subscriptions').focus());
    expect(menu()).toBeVisible();
    act(() => own.getByRole('button', { name: 'Elsewhere' }).focus());
    expect(menu()).toBeNull();
  });

  it('closes on a chosen place, and stays with its focus on a click beside the entries', async () => {
    const { own, button, menu } = await header();
    fireEvent.click(button);
    const person = own.getByTestId('shell.account.person');
    // the pointer takes no focus away from the entries
    expect(fireEvent.mouseDown(person)).toBe(false);
    fireEvent.click(person);
    expect(menu()).toBeVisible();
    expect(document.activeElement).toBe(own.getByTestId('shell.account.profile'));
    fireEvent.click(own.getByTestId('shell.account.preferences'));
    expect(menu()).toBeNull();
    expect(button).toHaveAttribute('aria-current', 'page');
  });

  it('signs out once, also when Sign out is chosen again while it runs', async () => {
    const { harness, own, button, menu } = await header();
    const signOut = vi.spyOn(harness.app, 'signOut').mockReturnValue(new Promise(() => undefined));
    fireEvent.click(button);
    await act(async () => own.getByTestId('shell.account.signout').click());
    expect(menu()).toBeNull();
    fireEvent.click(button);
    const again = own.getByTestId('shell.account.signout');
    expect(again).toHaveAttribute('aria-disabled', 'true');
    await act(async () => again.click());
    expect(signOut).toHaveBeenCalledOnce();
  });
});
