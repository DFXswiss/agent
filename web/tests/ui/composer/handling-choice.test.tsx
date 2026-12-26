// The choice of how a task is handled (`HandlingChoice`, ADR-1012) in its two forms - the radio group of the capture
// form and the select of the settings page - with and without a label, without a chosen value, and with an option that
// cannot be chosen (and why); `useHandling`'s `choose` takes a choice back with null (WM-18).
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HandlingChoice, useHandling } from '../../../src/ui/composer/HandlingChoice';
import { I18nProvider } from '../../../src/ui/i18n';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { taskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { infoText } from '../calm/info-text';

afterEach(cleanup);

const wrap = (node: ReactNode) => <I18nProvider value={createI18n('en')}>{node}</I18nProvider>;

describe('the choice of the handling', () => {
  it('is a select with the default label and no value, then with a label and a value', () => {
    const onChange = vi.fn();
    const { rerender } = render(wrap(<HandlingChoice select value={null} onChange={onChange} testId="h" />));
    // no value: none is marked as chosen
    expect(screen.getByTestId('h')).not.toHaveAttribute('data-value');
    expect(screen.getByText('How is the task handled?')).toBeInTheDocument();
    rerender(wrap(<HandlingChoice select value="session" label="Handling" onChange={onChange} testId="h" />));
    expect(screen.getByTestId('h')).toHaveValue('session');
    expect(screen.getByTestId('h')).toHaveAttribute('data-value', 'session');
    expect(screen.getByText('Handling')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('h'), { target: { value: 'todo' } });
    expect(onChange).toHaveBeenCalledWith('todo');
  });

  it('says why an option of the radio group cannot be chosen', () => {
    render(
      wrap(
        <HandlingChoice
          value="todo"
          onChange={() => undefined}
          testId="h"
          unavailable={{ option: 'orchestrator', why: 'Another agent program.' }}
        />,
      ),
    );
    expect(screen.getByTestId('h.orchestrator')).toBeDisabled();
    expect(screen.getByTestId('h.orchestrator.unavailable')).toHaveTextContent('Another agent program.');
    expect(screen.getByTestId('h.orchestrator')).toHaveAccessibleDescription('Another agent program.');
    expect(screen.queryByTestId('h.session.unavailable')).toBeNull();
    expect(screen.getByTestId('h.session')).not.toHaveAttribute('aria-describedby');
  });

  it('says what each option does behind the (i) of the group, outside its name', () => {
    render(wrap(<HandlingChoice value="todo" label="Handling" onChange={() => undefined} testId="h" />));
    expect(screen.getByRole('group', { name: 'Handling' })).toBe(screen.getByTestId('h'));
    expect(screen.getByTestId('h.info')).toHaveAccessibleName('About “Handling”');
    expect(infoText('h.info')).toBe(
      'To-do only: nothing starts until someone starts it. One session: one session works on the task directly. ' +
        'Orchestrator session: a session coordinates subagents, reviews and merges, and writes no code itself.',
    );
  });

  it('takes a choice back with null', async () => {
    const t = await taskWorld();
    const app = appStandIn({ store: t.store, tasks: t.context });
    const { result } = renderHook(() => useHandling(t.org), {
      wrapper: ({ children }: { readonly children: ReactNode }) => (
        <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://agent.test' }}>
          {children}
        </AppEnvProvider>
      ),
    });
    act(() => result.current.choose('orchestrator'));
    expect(result.current).toMatchObject({ value: 'orchestrator', picked: true });
    act(() => result.current.choose(null));
    expect(result.current).toMatchObject({ value: null, picked: false });
  });
});
