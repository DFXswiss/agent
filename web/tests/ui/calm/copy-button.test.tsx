// U-WEB-calm-blocks (ADR-796): the one copy control of the app – as a labelled button (an enrolment code, a command,
// an invitation link, the user ID) and as a compact icon (the ID beside a name, `NameWithId`): what it copies, what
// its label, its state and its status say, to whom it reports the outcome, and when it returns to its first state.
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CopyButton, type CopyState } from '../../../src/ui/calm/CopyButton';
import { mount } from './harness';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('CopyButton', () => {
  it('copies the text and turns its label into the copied one, which stays', async () => {
    const copy = vi.fn(() => Promise.resolve());
    mount(<CopyButton text="CODE-1" label="Copy code" copiedLabel="Copied" copy={copy} testId="copy" />);
    const button = screen.getByRole('button', { name: 'Copy code' });
    expect(button).toBe(screen.getByTestId('copy'));
    expect(button.className).toBe('min-h-11 rounded border border-gray-300 px-4');
    expect(button).toHaveAttribute('data-copy', 'idle');
    expect(button).not.toHaveAttribute('aria-label');
    expect(button).not.toHaveAttribute('title');
    // no status was asked for
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent(/^Copied$/));
    expect(copy).toHaveBeenCalledWith('CODE-1');
    expect(button).toHaveAttribute('data-copy', 'copied');
  });

  it('keeps its label when the clipboard refuses, also after a copy that worked', async () => {
    let fail = false;
    const copy = vi.fn(() => (fail ? Promise.reject(new Error('denied')) : Promise.resolve()));
    mount(<CopyButton text="CODE-1" label="Copy code" copiedLabel="Copied" copy={copy} testId="copy" />);
    const button = screen.getByTestId('copy');
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveTextContent(/^Copied$/));
    fail = true;
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('data-copy', 'failed'));
    expect(button).toHaveTextContent(/^Copy code$/);
  });

  it('keeps its label without a copied one, takes the classes of its page and reports every outcome', async () => {
    const outcomes: CopyState[] = [];
    let fail = false;
    mount(
      <CopyButton
        text="USER-1"
        label="Copy"
        className="min-h-11 rounded border border-gray-400 px-4"
        copy={() => (fail ? Promise.reject(new Error('denied')) : Promise.resolve())}
        onResult={(state) => outcomes.push(state)}
        testId="copy"
      />,
    );
    const button = screen.getByTestId('copy');
    expect(button.className).toBe('min-h-11 rounded border border-gray-400 px-4');
    fireEvent.click(button);
    await waitFor(() => expect(outcomes).toEqual(['copied']));
    expect(button).toHaveTextContent(/^Copy$/);
    fail = true;
    fireEvent.click(button);
    await waitFor(() => expect(outcomes).toEqual(['copied', 'failed']));
    expect(button).toHaveTextContent(/^Copy$/);
  });

  it('writes to the clipboard of the browser by default, and fails calmly without one', async () => {
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const view = mount(<CopyButton text="LINK" label="Copy link" copiedLabel="Copied" testId="copy" />);
    fireEvent.click(screen.getByTestId('copy'));
    await waitFor(() => expect(screen.getByTestId('copy')).toHaveTextContent(/^Copied$/));
    expect(writeText).toHaveBeenCalledWith('LINK');
    view.unmount();
    vi.stubGlobal('navigator', { clipboard: undefined });
    mount(<CopyButton text="LINK" label="Copy link" copiedLabel="Copied" testId="copy" />);
    fireEvent.click(screen.getByTestId('copy'));
    await waitFor(() => expect(screen.getByTestId('copy')).toHaveAttribute('data-copy', 'failed'));
    expect(screen.getByTestId('copy')).toHaveTextContent(/^Copy link$/);
  });

  it('is a compact icon named for screen readers, with its outcome beside it in a live region', async () => {
    let fail = false;
    mount(
      <CopyButton
        text="ID-1"
        icon
        label="Copy the ID of Office"
        title="Copy ID"
        status={{ copied: 'ID copied', failed: 'The ID could not be copied.' }}
        copy={() => (fail ? Promise.reject(new Error('denied')) : Promise.resolve())}
        testId="copy"
      />,
    );
    const button = screen.getByRole('button', { name: 'Copy the ID of Office' });
    expect(button).toHaveAttribute('title', 'Copy ID');
    // a full touch target around an icon; no visible text
    expect(button.className).toContain('h-11 w-11');
    expect(button).toHaveTextContent(/^$/);
    expect(button.querySelector('svg rect')).not.toBeNull();
    const status = screen.getByRole('status');
    expect(status).toBe(screen.getByTestId('copy.status'));
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(button);
    await waitFor(() => expect(status).toHaveTextContent(/^ID copied$/));
    expect(status.className).toContain('text-green-800');
    // the icon says it too
    expect(button.querySelector('svg rect')).toBeNull();
    expect(button.querySelectorAll('svg path')).toHaveLength(1);
    fail = true;
    fireEvent.click(button);
    await waitFor(() => expect(status).toHaveTextContent(/^The ID could not be copied\.$/));
    expect(status.className).toContain('text-red-800');
    expect(button.querySelector('svg rect')).not.toBeNull();
  });

  it('returns to its first state after the time it is given, and stops that timer when it goes', async () => {
    vi.useFakeTimers();
    const view = mount(
      <CopyButton
        text="CODE-1"
        label="Copy code"
        copiedLabel="Copied"
        resetMs={2000}
        copy={() => Promise.resolve()}
        testId="copy"
      />,
    );
    const button = screen.getByTestId('copy');
    expect(vi.getTimerCount()).toBe(0);
    fireEvent.click(button);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(button).toHaveTextContent(/^Copied$/);
    await act(() => vi.advanceTimersByTimeAsync(1999));
    expect(button).toHaveTextContent(/^Copied$/);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(button).toHaveTextContent(/^Copy code$/);
    expect(button).toHaveAttribute('data-copy', 'idle');
    fireEvent.click(button);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(vi.getTimerCount()).toBe(1);
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
