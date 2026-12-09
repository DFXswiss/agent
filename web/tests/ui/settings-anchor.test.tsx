// The anchor of a settings section (`#settings-<id>`, `sectionAnchor`) in jsdom: following a link to it - the credential
// list's link to the section "Telegram" (`/settings/connections#settings-telegram`, tests/ui/credentials.test.tsx) -
// scrolls the section's heading into view, again while lazy sections render around it, and no more once the user
// scrolls (`useHashScroll`). jsdom has no `scrollIntoView`: the test records the elements it is called on.
import { act, fireEvent, screen } from '@testing-library/react';
import { type ComponentType, lazy, Suspense } from 'react';
import { Link } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { SettingsSection } from '../../src/ui/registries/settings-sections';
import { SettingsScreen } from '../../src/ui/settings/SettingsScreen';
import { section as telegram } from '../../src/ui/settings/sections/telegram';
import { telegramWorld } from '../core/credentials/telegram-hub';
import { mount } from './chat-world';

const TELEGRAM_PLACE = '/settings/connections#settings-telegram';

let scrolled: Element[] = [];

beforeEach(() => {
  scrolled = [];
  Object.defineProperty(Element.prototype, 'scrollIntoView', {
    configurable: true,
    value(this: Element) {
      scrolled.push(this);
    },
  });
});

afterEach(() => {
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

/** A section above "Telegram" whose chunk loads only when the test lets it go. */
function slowSection(): { section: SettingsSection; release: () => void } {
  let release = () => {};
  const Content = lazy(
    () =>
      new Promise<{ default: ComponentType }>((resolve) => {
        release = () => resolve({ default: () => <div data-testid="above.content">a section that came late</div> });
      }),
  );
  const Component = () => (
    <Suspense fallback={<p data-testid="above.loading">…</p>}>
      <Content />
    </Suspense>
  );
  return {
    section: { id: 'above', page: 'connections', order: 1, titleKey: 'shell.page.connections', Component },
    release: () => release(),
  };
}

async function open(sections: readonly SettingsSection[]) {
  const { t } = await telegramWorld();
  mount(
    t,
    [
      {
        path: '/from',
        element: (
          <Link to={TELEGRAM_PLACE} data-testid="go">
            to the bot
          </Link>
        ),
      },
      { path: '/settings/connections', element: <SettingsScreen page="connections" sections={sections} /> },
    ],
    '/from',
  );
  fireEvent.click(await screen.findByTestId('go'));
  return screen.findByTestId('settings.telegram');
}

const heading = () => document.getElementById('settings-telegram');

describe('the anchor of a settings section', () => {
  it('scrolls the section into view, again after the lazy sections rendered, until the user scrolls', async () => {
    const above = slowSection();
    await open([above.section, telegram]);
    expect(heading()).not.toBeNull();
    expect(scrolled.at(-1)).toBe(heading());
    // the section "Telegram" renders lazily: the page follows its anchor
    const before = scrolled.length;
    await screen.findByTestId('telegram.section');
    expect(scrolled.length).toBeGreaterThan(before);
    expect(scrolled.at(-1)).toBe(heading());
    // a section above it came late and pushed it down: scrolled to it again
    const rendered = scrolled.length;
    await act(async () => above.release());
    await screen.findByTestId('above.content');
    expect(scrolled.length).toBeGreaterThan(rendered);
    expect(scrolled.every((element) => element === heading())).toBe(true);
    // the user scrolls: the page is theirs, nothing scrolls any more
    fireEvent.wheel(window);
    const settled = scrolled.length;
    await act(async () => {
      screen.getByTestId('settings.page').append(document.createElement('p'));
    });
    expect(scrolled.length).toBe(settled);
  });

  it.each(['', '#nothing-here', '#%E0%A4%A'])('scrolls nothing for the address part "%s"', async (hash) => {
    // no anchor, one that names no element, and one that is no text at all (not URI-decodable)
    const { t } = await telegramWorld();
    mount(
      t,
      [{ path: '/settings/connections', element: <SettingsScreen page="connections" sections={[telegram]} /> }],
      `/settings/connections${hash}`,
    );
    await screen.findByTestId('telegram.section');
    expect(scrolled).toEqual([]);
  });
});
