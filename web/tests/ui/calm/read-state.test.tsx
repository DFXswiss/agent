// U-WEB-calm-read-state (06-web.md section 9): the calm read state - loading, a failed read with its reason and
// "Reload", a failed re-read above a kept answer - and where the focus goes when "Reload" read again and the failure
// goes while the focus is in it: to the page's heading, never to the body (`focusHeadingAfter`), for every page that
// uses it; a failure that goes while the focus is elsewhere moves nothing.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { type ReactNode, useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { type HubReadView, ListFailed, ReadState, StaleFailure } from '../../../src/ui/calm/ReadState';
import { I18nProvider } from '../../../src/ui/i18n';
// the sentences of the probe (the topics' own, WM-18; the approval keys' for a read that says how far it is)
import '../../../src/core/i18n/lazy/release';
import '../../../src/core/i18n/lazy/worknav';

afterEach(cleanup);

/** A page with a heading whose read failed first; "Reload" reads it again (`answer` once it is back). */
function Probe({ stale = false }: { readonly stale?: boolean }) {
  const [read, setRead] = useState<HubReadView>({
    answer: stale ? ['kept'] : null,
    error: 'unavailable',
    reload: () => setRead({ answer: ['read'], error: null, reload: () => undefined }),
  });
  const props = { read, failed: 'worknav.topics.failed', loading: 'worknav.topics.loading', testId: 'probe' };
  return (
    <main>
      <h1 data-testid="probe.title">Probe</h1>
      {stale ? <StaleFailure {...props} /> : <ReadState {...props} />}
      <button type="button" data-testid="probe.elsewhere">
        Elsewhere
      </button>
    </main>
  );
}

function mount(node: ReactNode) {
  render(<I18nProvider value={createI18n('en')}>{node}</I18nProvider>);
}

describe('the calm read state', () => {
  it('gives the focus to the heading when "Reload" read again, also above a kept answer', async () => {
    for (const stale of [false, true]) {
      mount(<Probe stale={stale} />);
      expect(screen.getByTestId('probe.failed')).toHaveAttribute('data-code', 'unavailable');
      screen.getByTestId('probe.reload').focus();
      fireEvent.click(screen.getByTestId('probe.reload'));
      expect(screen.queryByTestId('probe.failed')).toBeNull();
      await waitFor(() => expect(screen.getByTestId('probe.title')).toHaveFocus());
      expect(document.activeElement).not.toBe(document.body);
      cleanup();
    }
  });

  it('moves no focus that is elsewhere when the failure goes', async () => {
    mount(<Probe />);
    screen.getByTestId('probe.elsewhere').focus();
    act(() => screen.getByTestId('probe.reload').click());
    expect(screen.queryByTestId('probe.failed')).toBeNull();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(screen.getByTestId('probe.elsewhere')).toHaveFocus();
  });

  it('says loading without an answer, and nothing with one', () => {
    const quiet = { answer: null, error: null, reload: () => undefined };
    const props = { failed: 'worknav.topics.failed', loading: 'worknav.topics.loading', testId: 'probe' };
    mount(<ReadState read={quiet} {...props} />);
    expect(screen.getByTestId('probe.loading')).toHaveTextContent('Loading the topics');
    cleanup();
    mount(
      <>
        <ReadState read={{ ...quiet, answer: [] }} {...props} />
        <StaleFailure read={quiet} {...props} />
      </>,
    );
    expect(screen.queryByTestId('probe.loading')).toBeNull();
    expect(screen.queryByTestId('probe.failed')).toBeNull();
  });

  it('offers "Try again" for a list that could not be read, and nothing while none failed', () => {
    let reads = 0;
    const reload = () => {
      reads += 1;
    };
    mount(
      <>
        <ListFailed code="unavailable" reload={reload} testId="probe.failed" />
        <ListFailed code={null} reload={reload} testId="probe.fine" />
      </>,
    );
    const failure = screen.getByRole('alert');
    expect(failure).toHaveTextContent('The list could not be read: Service unavailable');
    expect(failure).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(screen.getByTestId('probe.failed.retry'));
    expect(reads).toBe(1);
    expect(screen.queryByTestId('probe.fine')).toBeNull();
  });

  it('says how far a read is with the values of its loading text', () => {
    const read = { answer: null, error: null, reload: () => undefined };
    const props = { failed: 'release.keys.all.failed', loading: 'release.keys.loading.read', testId: 'probe' };
    mount(<ReadState read={read} {...props} loadingParams={{ count: '1,200' }} />);
    expect(screen.getByTestId('probe.loading')).toHaveTextContent('Reading your approval keys… (1,200 so far)');
  });
});
