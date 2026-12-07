// U-WEB-ui-vm-queue (VM-QUEUE, 08-monitoring.md section 4.2): the table "Queue" of a device - one row per kind with the number
// waiting, the enqueue range and the longest wait, the entries of a kind on a click (task title or ID, size, reason,
// since), "not available" without a report, "nobody waiting" for an empty one, the measurement time with its age - in
// German and English.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { Locale } from '../../src/core/i18n/locale';
import { parseQueue } from '../../src/core/platform/vm-queue';
import { I18nProvider } from '../../src/ui/i18n';
import { VmQueue, type VmQueueProps } from '../../src/ui/vm-queue/VmQueue';
import { queueFixture, QUEUE_NOW, TASK_A, TASK_B } from '../core/platform/vm-queue-fixtures';

function show(props: Partial<VmQueueProps>, locale: Locale = 'en') {
  return render(
    <I18nProvider value={createI18n(locale)}>
      <VmQueue queue={parseQueue(queueFixture())} testId="queue" {...props} />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(QUEUE_NOW);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('VmQueue', () => {
  it('shows one row per kind with waiting, range and longest wait', () => {
    show({});
    expect(screen.getByRole('heading', { name: 'Queue' })).toBeTruthy();
    expect(screen.getByTestId('queue-measured').textContent).toContain('Measured');
    expect(screen.getByTestId('queue-age').dataset.stale).toBe('false');
    expect(screen.getByTestId('queue-work-waiting').textContent).toBe('2');
    expect(screen.getByTestId('queue-work-range').textContent).toMatch(/\d\d:\d\d – \d\d:\d\d/);
    expect(screen.getByTestId('queue-work-longest').textContent).toBe('10 min');
    expect(screen.getByTestId('queue-session-waiting').textContent).toBe('1');
    expect(screen.queryByTestId('queue-ci')).toBeNull();
    expect(screen.queryByTestId('queue-work-entries')).toBeNull();
  });

  it('opens the entries of a kind with task, size, reason and since', () => {
    show({ taskTitle: (id) => (id === TASK_A ? 'Placeholder task' : undefined) });
    const toggle = screen.getByTestId('queue-work-toggle');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const entries = within(screen.getByTestId('queue-work-entries'))
      .getAllByTestId('queue-work-entry')
      .map((entry) => entry.textContent);
    expect(entries).toEqual([expect.stringContaining('no task'), expect.stringContaining('Placeholder task')]);
    const [newest, oldest] = entries as [string, string];
    expect(newest).toContain('8.0 GiB RAM');
    expect(newest).not.toContain('vCPU');
    expect(newest).toContain('No shortage reported');
    expect(oldest).toContain('16 GiB RAM · 8 vCPU');
    expect(oldest).toContain('Not enough RAM');
    expect(oldest).toContain('(10 min)');
    fireEvent.click(screen.getByTestId('queue-session-toggle'));
    const session = within(screen.getByTestId('queue-session-entries')).getByTestId('queue-session-entry').textContent;
    expect(session).toContain(TASK_B); // no title known: the ID
    expect(session).toContain('CPU busy');
    expect(session).toContain('refused – the hub tries again, here or on another device'); // a refused session's hold
    expect(screen.queryByTestId('queue-work-entry-hold')).toBeNull();
    fireEvent.click(toggle);
    expect(screen.queryByTestId('queue-work-entries')).toBeNull();
  });

  it('says how many of a kind the hub listed', () => {
    show({ queue: parseQueue(queueFixture({ counts: { work: 2, session: 1, ci: 5 } })) });
    expect(screen.getByTestId('queue-ci-range').textContent).toBe('–');
    expect(screen.getByTestId('queue-ci-longest').textContent).toBe('–');
    fireEvent.click(screen.getByTestId('queue-ci-toggle'));
    expect(screen.getByTestId('queue-ci-cut').textContent).toBe('0 of 5 shown (the oldest)');
    expect(screen.queryByTestId('queue-work-cut')).toBeNull();
  });

  it('says "not available" without a report and "nobody waiting" for an empty one', () => {
    const { unmount } = show({ queue: null });
    expect(screen.getByTestId('queue-unavailable').textContent).toBe('not available');
    expect(screen.queryByTestId('queue-table')).toBeNull();
    unmount();
    show({ queue: parseQueue(queueFixture({ counts: { work: 0, session: 0, ci: 0 }, entries: [] })) });
    expect(screen.getByTestId('queue-empty').textContent).toBe('nobody waiting');
  });

  it("greys a report once the clock is past the hub's stale_at, its age counted every second", () => {
    // 60 s old, the hub's stale_at is now: still fresh
    show({ queue: parseQueue(queueFixture({ ts: '2026-12-02T11:59:00.000Z', stale_at: '2026-12-02T12:00:00.000Z' })) });
    expect(screen.getByTestId('queue-age').dataset.stale).toBe('false');
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByTestId('queue-age').dataset.stale).toBe('true');
    expect(screen.getByTestId('queue-age').textContent).toContain('1 min 2 s');
  });

  it('greys a report the hub flags as stale', () => {
    show({ queue: parseQueue(queueFixture({ stale: true })) });
    expect(screen.getByTestId('queue-age').dataset.stale).toBe('true');
  });

  it('speaks German', () => {
    show({}, 'de');
    expect(screen.getByRole('heading', { name: 'Warteschlange' })).toBeTruthy();
    fireEvent.click(screen.getByTestId('queue-work-toggle'));
    expect(screen.getAllByTestId('queue-work-entry').map((entry) => entry.textContent)).toEqual([
      expect.stringContaining('Kein Engpass gemeldet'),
      expect.stringContaining('RAM reicht nicht'),
    ]);
    expect(screen.getByTestId('queue-work-toggle').textContent).toBe('Work-VM');
  });
});
