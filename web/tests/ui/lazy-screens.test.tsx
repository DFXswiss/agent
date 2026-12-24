// U-WEB-ui-lazy-screens-setup: a UI test file that says it renders no lazy screen (`lazy-screens.ts`) has none loaded
// by the setup, though the router it imports registered every screen of the client; a lazy screen it renders after all
// shows its frame first, so a test that expected the screen would fail and name what is missing. The default, a file
// that says nothing, is the last test of `lazy-screen.test.tsx`.
import { render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import { lazyScreen } from '../../src/ui/lazy/screen';
import { screenRoutes } from '../../src/ui/router';
import { lazyScreensWanted, withoutLazyScreens } from './lazy-screens';

withoutLazyScreens();

let loads = 0;
// registered before the setup's hook runs, like the screens of every `routes.tsx`
const Demo = lazyScreen(() => {
  loads += 1;
  return Promise.resolve({ Demo: (): ReactElement => <p>demo screen</p> });
}, 'Demo');

describe('a test file without lazy screens', () => {
  it('gets no screen loaded by the setup and shows the frame of one it renders after all', async () => {
    expect(lazyScreensWanted()).toBe(false);
    // the router is imported, so every screen of the client is registered beside this one
    expect(screenRoutes().length).toBeGreaterThan(40);
    expect(loads).toBe(0);
    render(
      <I18nProvider value={createI18n('en')}>
        <Demo />
      </I18nProvider>,
    );
    expect(screen.getByTestId('screen.loading')).toBeTruthy();
    expect(screen.queryByText('demo screen')).toBeNull();
    expect(loads).toBe(1);
    expect(await screen.findByText('demo screen')).toBeTruthy();
    expect(loads).toBe(1);
  });
});
