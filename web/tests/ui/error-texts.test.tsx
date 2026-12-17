// U-WEB-ui-error-texts (06-web.md sections 2.5 and 12.2): the error texts of each locale are a lazily loaded chunk, not
// part of the first load. The app shows them once they are there: a locale whose texts are not loaded yet shows the
// generic message with the code first and the texts of the catalog as soon as their chunk has loaded.
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { errorCatalogs } from '../../src/core/i18n';
import { useI18n } from '../../src/ui/i18n';
import { createAppRouter } from '../../src/ui/router';
import { App } from '../../src/ui/shell/App';
import { ORIGIN } from '../core/account/hub';
import { makeApp } from './harness';

function Probe() {
  const message = useI18n().error('unavailable');
  return <p data-testid="probe">{`${message.known}: ${message.title}`}</p>;
}

// the texts the setup loaded (tests/ui/setup.ts), restored after each test
let loadedDe: typeof errorCatalogs.de = {};
beforeEach(() => {
  loadedDe = errorCatalogs.de;
});
afterEach(() => {
  errorCatalogs.de = loadedDe;
});

async function show() {
  window.history.replaceState(null, '', '/');
  const made = await makeApp();
  await made.app.restore();
  const router = createAppRouter([{ path: '/', element: <Probe /> }]);
  render(<App env={{ app: made.app, credentials: made.auth, origin: ORIGIN }} languages={['de']} router={router} />);
  return router;
}

describe('the error texts of the app', () => {
  it('load for a locale whose texts are not there yet, and the app shows them once loaded', async () => {
    errorCatalogs.de = {};
    expect(Object.keys(loadedDe).length).toBeGreaterThan(0);
    const router = await show();
    // first the generic message, then the catalog's text once the chunk has loaded
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true: Dienst nicht verfügbar'));
    expect(errorCatalogs.de).toEqual(loadedDe);
    router.dispose();
  });

  it('show the loaded texts at once', async () => {
    const router = await show();
    expect(screen.getByTestId('probe')).toHaveTextContent('true: Dienst nicht verfügbar');
    router.dispose();
  });
});
