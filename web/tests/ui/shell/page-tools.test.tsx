// The place of the open page in the header (ADR-4707, 06-web.md sections 4.0 and 12.3a): the period of the start page
// stands directly after the organization switcher, in both forms of that page and on no other one; the choice, its
// address and its reload are those of before; the compact form is one button with the chosen range and a menu of the
// same ranges, and one of the two menus is open at a time. The real app over the simulated hub; the widths that pick a
// form are measured in the browser (`e2e/start-net-free.spec.ts`), as jsdom lays nothing out.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { preparePrivateOrg } from '../../../src/core/account/genesis';
import { signIn } from '../../../src/core/account/login';
import { register } from '../../../src/core/account/register';
import { START_NET_FREE } from '../../../src/core/work/features';
import { preloadScreens } from '../../../src/ui/lazy/screen';
import { appRoutes, createAppRouter } from '../../../src/ui/router';
import { PeriodFilter, usePeriod } from '../../../src/ui/screens/home/PeriodFilter';
import { App } from '../../../src/ui/shell/App';
import { PageTools, PageToolsSlot } from '../../../src/ui/shell/PageTools';
import { ORIGIN } from '../../core/account/hub';
import { address, mount } from '../calm/harness';
import { makeApp } from '../harness';
import { resized } from '../resize-observer';

type Made = Awaited<ReturnType<typeof makeApp>>;

const routers: { dispose: () => void }[] = [];
function closeAll() {
  cleanup();
  for (const router of routers.splice(0)) router.dispose();
  window.history.replaceState(null, '', '/');
}
beforeEach(() => preloadScreens());
afterEach(closeAll);

/** A signed-in user with an organization, on a hub with the start page of net free on or off. */
async function signedIn(netFree: boolean): Promise<{ made: Made; org: string }> {
  const made = await makeApp();
  made.auth.prf = true;
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  const login = await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN });
  await made.app.begin(login);
  await made.app.unlock(registration.identity);
  await made.app.uploadPasskeySlot(login, registration.identity);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  made.app.store.update('config', (config) => ({
    ...config,
    config: { ...config.config, features: { [START_NET_FREE]: netFree } } as never,
  }));
  return { made, org: prepared.org };
}

/** Opens `path` in the browser with the router the app makes for itself. */
function open(made: Made, path: string) {
  window.history.replaceState(null, '', path);
  const router = createAppRouter(appRoutes(), () => made.app.store.getState().me.profile);
  routers.push(router);
  render(<App env={{ app: made.app, credentials: made.auth, origin: ORIGIN }} languages={['en']} router={router} />);
  return router;
}

/** A press and its click as Safari does them: the pressed button gets no focus, what had it loses it to nothing. */
function press(element: HTMLElement) {
  fireEvent.pointerDown(element);
  act(() => (document.activeElement as HTMLElement).blur());
  fireEvent.click(element);
}

/** The layer an element's class gives it (`z-40`, `z-[35]`); jsdom paints nothing. */
const layer = (element: HTMLElement) => Number(/(?:^|\s)z-\[?(\d+)/.exec(element.className)![1]);

const FORMS = [
  { form: 'Home', netFree: false, page: 'home.screen' },
  { form: 'the start page of net free', netFree: true, page: 'home.netfree' },
];

describe('the period of the start page in the header', () => {
  it.each(FORMS)('stands after the organization switcher, and $form has no row for it', async ({ netFree, page }) => {
    const { made, org } = await signedIn(netFree);
    open(made, `/o/${org}`);
    const main = await screen.findByTestId(page);
    const filter = screen.getByTestId('home.filters');
    const place = screen.getByTestId('shell.header.page');
    expect(screen.getAllByTestId('home.filters')).toHaveLength(1);
    expect(place).toContainElement(filter);
    expect(main).not.toContainElement(filter);
    // the first tile follows the head of the page directly
    expect(screen.getByTestId('home.head').nextElementSibling).toBe(screen.getByTestId('home.deploys.first'));
    // directly after the switcher and before the other items, for the eye as for the Tab key
    // (the signed-in parts of the header are a chunk of their own)
    const switcher = await screen.findByTestId('org-switcher.current');
    expect(screen.getByTestId('shell.header.start')).toContainElement(switcher);
    expect(screen.getByTestId('shell.header.start').nextElementSibling).toBe(place);
    expect(place.nextElementSibling).toBe(screen.getByTestId('shell.header.items'));
    // the bar keeps its height, and the place its width of what is left
    expect(screen.getByTestId('shell.header')).toHaveClass('h-16');
    expect(place).toHaveClass('flex-1', '[container-type:inline-size]', 'empty:hidden');
    // from `lg` the header items give up the width of their search before it
    expect(place).toHaveClass('lg:basis-[27rem]', 'lg:shrink-[1000000]');
    expect(screen.getByTestId('shell.header.items')).toHaveClass('lg:shrink-[1000000000000]', 'min-w-min');
  });

  it('leaves the bar to one row and one line beside a long balance of the credit', async () => {
    const { made, org } = await signedIn(true);
    // the simulated hub has no billing: its answer for a large balance, in front of the client
    const { client } = made.app;
    const request = client.request.bind(client);
    client.request = (async (method: string, target: string, options?: { body?: unknown }) =>
      target.startsWith(`/v1/orgs/${org}/billing?`)
        ? { balance_micro_usd: 123_456_780_000, exhausted: false, billing_active: true }
        : request(method, target, options)) as typeof client.request;
    open(made, `/o/${org}`);
    const badge = await screen.findByTestId('credit.badge');
    expect(badge).toHaveTextContent('Credit $123,456.78');
    expect(screen.getByTestId('shell.header.items')).toContainElement(badge);
    // the credit takes at most 160 px and cuts its words there, on a phone the icon alone (44 px); it stays whole from
    // `lg`, where the place of the page gives up the width and shows the button (measured in the browser)
    expect(badge).toHaveClass('w-11', 'sm:w-auto', 'sm:max-w-40', 'lg:shrink-0');
    expect(screen.getByText('Credit $123,456.78')).toHaveClass('truncate');
    expect(screen.getByTestId('shell.header.page')).toContainElement(screen.getByTestId('home.period.open'));
    // the ranges never take a second row in the bar
    const wide = within(screen.getByTestId('home.period.wide')).getByRole('radiogroup');
    expect(wide).toHaveClass('flex-nowrap');
    expect(wide).not.toHaveClass('flex-wrap');
  });

  it('has one menu open at a time: the one of the organizations or the one of the period', async () => {
    const { made, org } = await signedIn(true);
    open(made, `/o/${org}`);
    const summary = await screen.findByTestId('org-switcher.current');
    const switcher = screen.getByTestId<HTMLDetailsElement>('org-switcher');
    const period = screen.getByTestId('home.period.open');
    const periods = () => screen.queryByTestId('home.period.menu');
    press(summary);
    expect(switcher.open).toBe(true);
    // a press inside its own menu leaves it open
    fireEvent.pointerDown(screen.getByTestId('org-switcher.create.open'));
    expect(switcher.open).toBe(true);
    press(period);
    expect(periods()).not.toBeNull();
    expect(switcher.open).toBe(false);
    press(summary);
    expect(switcher.open).toBe(true);
    expect(periods()).toBeNull();
    // with the keyboard, which moves the focus and presses nothing
    act(() => period.focus());
    expect(switcher.open).toBe(false);
    fireEvent.click(period);
    expect(periods()).not.toBeNull();
    fireEvent.focusIn(summary);
    expect(periods()).toBeNull();
  });

  it('lies below a dialog opened from the switcher and above the page and the bottom bar', async () => {
    const { made, org } = await signedIn(true);
    open(made, `/o/${org}`);
    fireEvent.click(await screen.findByTestId('org-switcher.create.open'));
    const backdrop = (await screen.findByTestId('org-switcher.create')).parentElement!;
    const place = screen.getByTestId('shell.header.page');
    // the dialog stands before the place in the document, so on the same layer the place would lie above it
    expect(backdrop.compareDocumentPosition(place) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(layer(place)).toBeLessThan(layer(backdrop));
    // the opened choices are inside the place and have its layer
    expect(layer(place)).toBeGreaterThan(layer(await screen.findByTestId('shell.bottom')));
    expect(place).toContainElement(screen.getByTestId('home.period.compact'));
  });

  it.each(FORMS)('keeps an open menu and the focus when $form ends its loading', async ({ netFree, page }) => {
    const { made, org } = await signedIn(netFree);
    open(made, `/o/${org}`);
    await screen.findByTestId(page);
    // as while another organization loads: its verified log is not there yet
    const { store } = made.app;
    const { byId } = store.getState().orgs;
    const show = (entries: typeof byId) => act(() => store.update('orgs', (orgs) => ({ ...orgs, byId: entries })));
    show({ ...byId, [org]: { ...byId[org]!, log: null } });
    expect(screen.queryByTestId('home.org-card')).toBeNull();
    fireEvent.click(screen.getByTestId('home.period.open'));
    const menu = screen.getByTestId('home.period.menu');
    expect(screen.getByTestId('home.period.menu.24h')).toHaveFocus();
    show(byId);
    expect(screen.getByTestId('home.org-card')).toBeInTheDocument();
    expect(screen.getByTestId('home.period.menu')).toBe(menu);
    expect(screen.getByTestId('home.period.menu.24h')).toHaveFocus();
  });

  // that the charts follow the period is tested with their figures in `../start-net-free.test.tsx`
  it.each(FORMS)('sets the address of $form, and a reload keeps it', async ({ netFree, page }) => {
    const { made, org } = await signedIn(netFree);
    const router = open(made, `/o/${org}`);
    await screen.findByTestId(page);
    expect(screen.getByTestId('home.period.24h')).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByTestId('home.period.7d'));
    await waitFor(() => expect(screen.getByTestId('home.period.7d')).toHaveAttribute('aria-checked', 'true'));
    expect(router.state.location.search).toBe('?range=7d');
    const link = window.location.pathname + window.location.search;
    closeAll();
    open(made, link);
    await screen.findByTestId(page);
    expect(screen.getByTestId('home.period.7d')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('home.period.open')).toHaveTextContent(/^7 days$/);
  });

  it('goes with the page and comes back with it', async () => {
    const { made, org } = await signedIn(false);
    const router = open(made, `/o/${org}?range=30d`);
    await screen.findByTestId('home.screen');
    await act(async () => router.navigate(`/o/${org}/workgroups`));
    await screen.findByTestId('workgroups.screen');
    // nothing is left in the bar, and an empty place takes no room (`empty:hidden`)
    expect(screen.getByTestId('shell.header.page')).toBeEmptyDOMElement();
    act(() => window.history.back());
    await screen.findByTestId('home.screen');
    expect(screen.getByTestId('shell.header.page')).toContainElement(screen.getByTestId('home.filters'));
    expect(screen.getByTestId('home.period.30d')).toHaveAttribute('aria-checked', 'true');
  });
});

describe('the place of the page', () => {
  it('shows nothing until the header has it, and leaves the control in the page without a shell', () => {
    const view = mount(
      <PageToolsSlot.Provider value={null}>
        <PageTools>control</PageTools>
      </PageToolsSlot.Provider>,
    );
    expect(view.container).not.toHaveTextContent('control');
    view.update(<PageTools>control</PageTools>);
    expect(view.container).toHaveTextContent('control');
  });
});

function Period() {
  const [period, setPeriod] = usePeriod();
  return (
    <>
      <PeriodFilter period={period} onPeriod={setPeriod} />
      <button type="button" data-testid="after">
        after
      </button>
    </>
  );
}

describe('the compact form of the period', () => {
  const button = () => screen.getByTestId('home.period.open');
  const menu = () => screen.queryByTestId('home.period.menu');

  it('is a button with the chosen range, named like the segmented control, that opens the same ranges', () => {
    mount(<Period />, 'de', '/page?range=30d');
    expect(button()).toHaveTextContent(/^30 Tage$/);
    expect(button()).toHaveAccessibleName('Zeitraum: 30 Tage');
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    // a touch target below `md`, from there the design's size, as the switcher (06-web.md section 12.3a)
    expect(button()).toHaveClass('h-11', 'min-w-11', 'md:h-9');
    // from `md` its hit area is still 44 px high: 36 px and 4 px above and below, over the border of 1 px, never wider
    // than the button (section 12.1; measured in the browser)
    expect(button()).toHaveClass(
      'relative',
      'border',
      'md:after:absolute',
      'md:after:inset-x-[-1px]',
      'md:after:inset-y-[-5px]',
    );
    expect(menu()).toBeNull();
    // it names no ranges that are not there
    expect(button()).not.toHaveAttribute('aria-controls');
    fireEvent.click(button());
    expect(button()).toHaveAttribute('aria-expanded', 'true');
    expect(menu()).toHaveAttribute('id', button().getAttribute('aria-controls'));
    const group = within(menu()!).getByRole('radiogroup', { name: 'Zeitraum' });
    // a radio group is none of the popups `aria-haspopup` can name
    expect(button()).not.toHaveAttribute('aria-haspopup');
    expect(group).toHaveClass('flex-col');
    // side by side the ranges stand closer where the place is just wide enough, never below a touch target
    expect(screen.getByTestId('home.period.30d')).toHaveClass(
      'px-2',
      '[@container_(min-width:27rem)]:px-3',
      'min-w-11',
    );
    expect(screen.getByTestId('home.period.menu.30d')).toHaveClass('px-3');
    const words = (radios: HTMLElement[]) => radios.map((radio) => radio.textContent);
    expect(words(within(group).getAllByRole('radio'))).toEqual(
      words(within(screen.getByTestId('home.period.wide')).getAllByRole('radio')),
    );
    expect(screen.getByTestId('home.period.menu.30d')).toHaveFocus();
    fireEvent.click(button());
    expect(menu()).toBeNull();
    expect(button()).not.toHaveAttribute('aria-controls');
  });

  /** The width shows the segmented control instead of the button, or the button again; jsdom has no container query. */
  const widen = (wide: boolean) => {
    screen.getByTestId('home.period.compact').style.display = wide ? 'none' : '';
  };

  it('closes when the width changes the form, and the focus goes to the other form, there and back', () => {
    mount(<Period />, 'en', '/page?range=7d');
    fireEvent.click(button());
    // a width that leaves the form leaves the menu
    act(resized);
    expect(screen.getByTestId('home.period.menu.7d')).toHaveFocus();
    widen(true);
    act(resized);
    expect(menu()).toBeNull();
    expect(screen.getByTestId('home.period.7d')).toHaveFocus();
    widen(false);
    act(resized);
    expect(menu()).toBeNull();
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    expect(button()).toHaveFocus();
  });

  it('finds the focus again that the browser took from the form that went', () => {
    mount(<Period />);
    fireEvent.click(button());
    widen(true);
    act(() => (document.activeElement as HTMLElement).blur());
    expect(document.body).toHaveFocus();
    act(resized);
    expect(menu()).toBeNull();
    expect(screen.getByTestId('home.period.24h')).toHaveFocus();
  });

  it('takes no focus when the form changes while the focus is elsewhere', () => {
    mount(<Period />);
    act(() => button().focus());
    act(() => button().blur());
    widen(true);
    act(resized);
    expect(document.body).toHaveFocus();
    act(() => screen.getByTestId('after').focus());
    widen(false);
    act(resized);
    expect(screen.getByTestId('after')).toHaveFocus();
  });

  it('chooses with the arrow keys, and Escape closes it with the focus back on the button', () => {
    mount(<Period />);
    fireEvent.keyDown(button(), { key: 'Escape' });
    expect(menu()).toBeNull();
    fireEvent.click(button());
    expect(screen.getByTestId('home.period.menu.24h')).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' });
    expect(address()).toBe('/page?range=7d');
    expect(screen.getByTestId('home.period.menu.7d')).toHaveFocus();
    expect(button()).toHaveTextContent(/^7 days$/);
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(menu()).toBeNull();
    expect(button()).toHaveFocus();
    expect(address()).toBe('/page?range=7d');
  });

  it('closes on a chosen range and when the focus leaves it, not on a press beside the ranges', () => {
    mount(<Period />);
    fireEvent.click(button());
    // a press inside takes no focus away
    expect(fireEvent.mouseDown(menu()!)).toBe(false);
    fireEvent.click(menu()!);
    expect(menu()).not.toBeNull();
    fireEvent.click(screen.getByTestId('home.period.menu.90d'));
    expect(address()).toBe('/page?range=90d');
    expect(menu()).toBeNull();
    expect(button()).toHaveFocus();
    fireEvent.click(button());
    act(() => screen.getByTestId('after').focus());
    expect(menu()).toBeNull();
    expect(screen.getByTestId('after')).toHaveFocus();
  });

  it('closes on a second click and on a press outside, also where a clicked button gets no focus', () => {
    mount(<Period />);
    press(button());
    expect(menu()).not.toBeNull();
    press(button());
    expect(menu()).toBeNull();
    press(button());
    expect(menu()).not.toBeNull();
    // the press alone closes it, on a text as on a control, without a focus that moves
    fireEvent.pointerDown(document.body);
    expect(menu()).toBeNull();
    expect(button()).toHaveAttribute('aria-expanded', 'false');
  });
});
