// U-WEB-ui-mac: the dedicated Mac of a session (ADR-325, 17-dedicated-mac.md section 8): the contract check of the
// `mac.state` body, its title key and runtime, and every branch of the chat item `mac.state` rendered on its own;
// the operation cards of `mac.request` / `mac.release` and the Mac counters of a device.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { macRuntimeMs, macTitleKey, parseMacState, type MacState } from '../../src/core/mac/state';
import { capacityDetails } from '../../src/core/org/devices';
import { KNOWN_TYPES } from '../../src/ui/chat-items/operation/Card';
import { chatItem } from '../../src/ui/chat-items/mac.state';
import { I18nProvider } from '../../src/ui/i18n';
import { MAIN } from './chat-world';

const START = Date.parse('2026-11-26T18:00:00.000Z');

const mac = (overrides: Record<string, unknown> = {}) => ({
  mac_id: 'mac-0123abcd',
  state: 'assigned',
  scope: 'task',
  purpose: 'Build the iOS app with Xcode',
  box: 'mini-01',
  model: 'Mac mini (M6)',
  chip: 'Apple M6',
  position: null,
  reason: null,
  until: '2026-11-26T22:00:00.000Z',
  started_at: '2026-11-26T18:00:00.000Z',
  ended_at: null,
  runtime_ms: 0,
  ...overrides,
});

const waiting = () =>
  mac({ state: 'waiting', box: null, model: null, chip: null, position: 2, reason: 'erasing', until: null });

function renderItem(body: unknown) {
  const { Component } = chatItem;
  return render(
    <I18nProvider value={createI18n('en')}>
      <Component item={{ key: 'k', kind: 'mac.state', at: START, seq: 1, sessionId: MAIN, author: null, body }} />
    </I18nProvider>,
  );
}

describe('mac.state body', () => {
  it('accepts the contract and refuses everything else', () => {
    expect(parseMacState(mac())).not.toBeNull();
    expect(parseMacState(waiting())).not.toBeNull();
    for (const bad of [
      mac({ state: 'erased' }),
      mac({ position: 0 }),
      mac({ box: 'Mini 01' }),
      mac({ purpose: '' }),
      mac({ model: '' }),
      mac({ reason: 'gone' }),
      mac({ mac_id: 'wvm-0123abcd' }),
      { ...mac(), extra: 1 },
      'x',
    ]) {
      expect(parseMacState(bad)).toBeNull();
    }
  });

  it('names its title and measures its runtime', () => {
    const at = (body: Record<string, unknown>) => parseMacState(body) as MacState;
    expect(macTitleKey(at(mac()))).toBe('state.assigned');
    expect(macTitleKey(at(mac({ state: 'released', reason: 'idle' })))).toBe('state.released');
    expect(macTitleKey(at(mac({ state: 'released' })))).toBe('state.released.plain');
    expect(macRuntimeMs(at(mac()), START + 5000)).toBe(5000);
    expect(macRuntimeMs(at(mac()), START - 5000)).toBe(0);
    expect(macRuntimeMs(at(waiting()), START + 5000)).toBe(0);
    expect(macRuntimeMs(at(mac({ state: 'released', runtime_ms: 90_000 })), START)).toBe(90_000);
  });
});

describe('chat item mac.state', () => {
  it('shows an assigned Mac with its box, purpose and reservation', () => {
    renderItem(mac());
    const card = screen.getByTestId('chat.mac.state');
    expect(card).toHaveAttribute('data-state', 'assigned');
    expect(card).toHaveAttribute('data-mac', 'mac-0123abcd');
    expect(screen.getByTestId('chat.mac.state.title').textContent).toBe('Dedicated Mac assigned');
    expect(screen.getByTestId('chat.mac.state.purpose').textContent).toBe('Build the iOS app with Xcode');
    expect(screen.getByTestId('chat.mac.state.box').textContent).toBe('mini-01: Mac mini (M6), Apple M6');
    expect(screen.getByTestId('chat.mac.state.until').textContent).toContain('Reserved until');
    expect(screen.queryByTestId('chat.mac.state.runtime')).toBeNull();
  });

  it('shows a box whose model and chip the runner does not know with them left empty, never as "null"', () => {
    renderItem(mac({ model: null, chip: null }));
    expect(screen.getByTestId('chat.mac.state.box').textContent).toBe('mini-01: , ');
  });

  it('shows a waiting request with its place and reason', () => {
    renderItem(waiting());
    expect(screen.getByTestId('chat.mac.state.title').textContent).toBe(
      'Waiting for a dedicated Mac (place 2, a Mac is being erased)',
    );
    expect(screen.queryByTestId('chat.mac.state.box')).toBeNull();
    expect(screen.queryByTestId('chat.mac.state.until')).toBeNull();
  });

  it.each([
    ['idle', 'Dedicated Mac released (idle)'],
    ['expired', 'Dedicated Mac released (its time ran out)'],
    ['task_closed', 'Dedicated Mac released (task closed)'],
    [null, 'Dedicated Mac released'],
  ])('shows a released Mac (%s) with its runtime and the erase', (reason, title) => {
    renderItem(mac({ state: 'released', reason, ended_at: '2026-11-26T19:00:00.000Z', runtime_ms: 3_600_000 }));
    expect(screen.getByTestId('chat.mac.state.title').textContent).toBe(title);
    expect(screen.getByTestId('chat.mac.state.runtime').textContent).toBe('Runtime 1 h');
    expect(screen.getByTestId('chat.mac.state.erase').textContent).toContain('erased completely');
  });

  it('shows a wait that ended without a Mac without runtime, and a broken body neutrally', () => {
    const { unmount } = renderItem({ ...waiting(), state: 'released', reason: 'timeout', position: null });
    expect(screen.getByTestId('chat.mac.state.title').textContent).toBe(
      'Dedicated Mac released (no Mac became free in time)',
    );
    expect(screen.queryByTestId('chat.mac.state.runtime')).toBeNull();
    unmount();
    renderItem({ ...mac(), extra: 1 });
    expect(screen.queryByTestId('chat.mac.state')).toBeNull();
  });

  it('shows the German texts', () => {
    const { Component } = chatItem;
    render(
      <I18nProvider value={createI18n('de')}>
        <Component
          item={{ key: 'k', kind: 'mac.state', at: START, seq: 1, sessionId: MAIN, author: null, body: mac() }}
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('chat.mac.state.title').textContent).toBe('Dedizierter Mac zugeteilt');
  });
});

describe('operations and devices', () => {
  it('know mac.request and mac.release', () => {
    expect(KNOWN_TYPES.has('mac.request')).toBe(true);
    expect(KNOWN_TYPES.has('mac.release')).toBe(true);
  });

  it('list the Mac counters of a device', () => {
    const capacity = {
      vm_memory_budget_mib: 1,
      vm_memory_used_mib: 0,
      vm_slots_total: 1,
      vm_slots_free: 1,
      pool_ready: 0,
      macs_total: 3,
      macs_free: 1,
      macs_assigned: 1,
      macs_erasing: 1,
    };
    expect(capacityDetails({ capacity, cpu_use: null })).toEqual([
      ['macs_total', 3],
      ['macs_free', 1],
      ['macs_assigned', 1],
      ['macs_erasing', 1],
    ]);
  });
});
