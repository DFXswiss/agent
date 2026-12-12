// U-WEB-text-composer: the text composer shared by the community and a conversation of direct messages
// (`ui/composer/TextComposer.tsx`) on its own - the cleaned text to `onSend`, Enter and Shift+Enter, the label while a
// send runs, the counter near the limit, a caller that is not ready, offline, the refusals (`429` with and without the
// wait time, everything else from the error catalog) and the text typed while a send ran. The screens that use it keep
// their own tests (tests/ui/community.test.tsx, tests/ui/messages.test.tsx).
import '../../src/core/i18n/lazy/direct';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore } from '../../src/core/store';
import { setOnline } from '../../src/core/store/slices/connection';
import {
  type ComposerTexts,
  NEAR_LIMIT,
  TextComposer,
  type TextComposerProps,
} from '../../src/ui/composer/TextComposer';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';

const TEXTS: ComposerTexts = {
  label: 'direct.composer.label',
  placeholder: 'direct.composer.placeholder',
  send: 'direct.composer.send',
  offline: 'direct.composer.offline',
  hint: 'direct.composer.hint',
  left: 'direct.composer.left',
  over: 'direct.composer.over',
  rate: 'direct.rate',
  rateShort: 'direct.rate.short',
};

function mount(props: Partial<TextComposerProps> = {}) {
  const store = createStore();
  setOnline(store, true);
  const onSend = vi.fn(async (_text: string) => undefined);
  const app = { store };
  const view = render(
    <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <TextComposer
          onSend={onSend}
          limit={20}
          codeOf={(failure) => (failure instanceof HubError ? failure.code : 'unknown')}
          texts={TEXTS}
          labelParams={{ name: 'Bob' }}
          testId="t"
          {...props}
        >
          <p data-testid="t.own">above the field</p>
        </TextComposer>
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { store, onSend, view };
}

const field = () => screen.getByTestId('t.text');
const send = () => screen.getByTestId('t.send');

describe('the text composer', () => {
  it("sends the cleaned text with Enter or the button, never with Shift+Enter or while composing, and shows the caller's part", async () => {
    const { onSend } = mount();
    expect(screen.getByTestId('t.own')).toHaveTextContent('above the field');
    expect(screen.getByLabelText('Message to Bob')).toBe(field());
    expect(send()).toBeDisabled();
    fireEvent.submit(screen.getByTestId('t'));
    fireEvent.change(field(), { target: { value: '  Hallo  ' } });
    fireEvent.keyDown(field(), { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(field(), { key: 'Enter', isComposing: true });
    fireEvent.keyDown(field(), { key: 'a' });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(onSend).toHaveBeenCalledWith('Hallo'));
    await waitFor(() => expect(field()).toHaveValue(''));
    fireEvent.change(field(), { target: { value: 'again' } });
    fireEvent.click(send());
    await waitFor(() => expect(onSend).toHaveBeenLastCalledWith('again'));
  });

  it('keeps what was typed while the send ran, and names the running send only when the caller has a text for it', async () => {
    let release: () => void = () => undefined;
    const onSend = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    mount({ onSend, texts: { ...TEXTS, sending: 'direct.composer.sending' } });
    fireEvent.change(field(), { target: { value: 'first' } });
    fireEvent.click(send());
    await waitFor(() => expect(send()).toHaveTextContent('Sending…'));
    expect(send()).toBeDisabled();
    fireEvent.change(field(), { target: { value: 'second' } });
    await act(async () => release());
    await waitFor(() => expect(send()).toHaveTextContent('Send'));
    expect(field()).toHaveValue('second');
  });

  it('keeps the button text while a send runs without a text for it', async () => {
    const onSend = vi.fn(() => new Promise<void>(() => undefined));
    mount({ onSend });
    fireEvent.change(field(), { target: { value: 'x' } });
    fireEvent.click(send());
    await waitFor(() => expect(send()).toBeDisabled());
    expect(send()).toHaveTextContent('Send');
  });

  it('counts down near the limit, refuses a text over it, waits for a caller that is not ready and says offline', () => {
    const { store, view } = mount();
    // the counter appears at NEAR_LIMIT of the limit (20): from 2 characters left
    expect(NEAR_LIMIT * 20).toBe(2);
    fireEvent.change(field(), { target: { value: 'x'.repeat(17) } });
    expect(screen.queryByTestId('t.counter')).toBeNull();
    fireEvent.change(field(), { target: { value: 'x'.repeat(18) } });
    expect(screen.getByTestId('t.counter')).toHaveTextContent('2 characters left');
    fireEvent.change(field(), { target: { value: 'x'.repeat(23) } });
    expect(screen.getByTestId('t.counter')).toHaveTextContent('3 characters too many');
    expect(send()).toBeDisabled();
    fireEvent.change(field(), { target: { value: 'ok' } });
    expect(send()).toBeEnabled();
    act(() => setOnline(store, false));
    expect(send()).toHaveTextContent('Offline');
    expect(send()).toBeDisabled();
    view.unmount();
    mount({ ready: false });
    fireEvent.change(field(), { target: { value: 'ok' } });
    expect(send()).toBeDisabled();
  });

  it('keeps the text after a refusal and shows the wait time of 429 or the error catalog', async () => {
    const refusals = [
      new HubError('rate_limited', 429, null, 0),
      new HubError('rate_limited', 429),
      new HubError('forbidden', 403),
      new Error('broken'),
    ];
    const onSend = vi.fn(async () => {
      throw refusals.shift();
    });
    mount({ onSend });
    fireEvent.change(field(), { target: { value: 'Hallo' } });
    const error = () => screen.getByTestId('t.error');
    fireEvent.click(send());
    // a wait time below one second is shown as one second
    await waitFor(() => expect(error()).toHaveTextContent('wait 1 seconds'));
    expect(error()).toHaveAttribute('data-code', 'rate_limited');
    fireEvent.click(send());
    await waitFor(() => expect(error()).toHaveTextContent('wait a moment'));
    fireEvent.click(send());
    await waitFor(() => expect(error()).toHaveAttribute('data-code', 'forbidden'));
    expect(error()).toHaveTextContent('No accessYou do not have the rights for this.');
    fireEvent.click(send());
    await waitFor(() => expect(error()).toHaveAttribute('data-code', 'unknown'));
    expect(field()).toHaveValue('Hallo');
  });
});
