// The window of the device list (ADR-086 section 1, "Weight, not only rows"): its rows are heavy cards, so it renders at
// most `DEVICE_MAX_ROWS`, fewer than the 200 of a table, however often the window moves (KOR-35, page budget 6 000).
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import { DEVICE_MAX_ROWS, DeviceList, type DeviceListRow } from '../../src/ui/screens/devices/DevicesScreen';
import { PAGE } from '../../src/ui/screens/members/lists';

/** `count` light rows of the list ("No VMs" below a device), enough to move the window past its largest size. */
const rows = (count: number): DeviceListRow[] =>
  Array.from({ length: count }, (_, index) => ({
    kind: 'none',
    key: `nv d${index}`,
    level: 1,
    of: 'device',
    id: `d${index}`,
  }));

describe('the device list', () => {
  it('renders at most DEVICE_MAX_ROWS rows, below the window of a table', () => {
    // one page of cards: 100 of them already measured over the page budget (KOR-35)
    expect(DEVICE_MAX_ROWS).toBeLessThan(100);
    expect(DEVICE_MAX_ROWS).toBe(PAGE);
    render(
      <I18nProvider value={createI18n('en')}>
        <DeviceList items={rows(3 * DEVICE_MAX_ROWS)} actions={{ org: 'o1', flip: () => undefined }} />
      </I18nProvider>,
    );
    const list = screen.getByTestId('devices.list');
    expect(list).toHaveAttribute('data-total', String(3 * DEVICE_MAX_ROWS));
    // the window moves page by page, as the volume gate moves it, and never holds more than its largest size; at the
    // end of the list only the way back up is left
    let moves = 0;
    while (screen.queryByTestId('devices.list.older') !== null && moves < 10) {
      fireEvent.click(screen.getByTestId('devices.list.older'));
      moves += 1;
      expect(Number(list.getAttribute('data-shown'))).toBeLessThanOrEqual(DEVICE_MAX_ROWS);
    }
    expect(moves).toBe(2);
    expect(list).toHaveAttribute('data-shown', String(DEVICE_MAX_ROWS));
    expect(screen.getAllByTestId('monitoring.device.no-vms')).toHaveLength(DEVICE_MAX_ROWS);
    expect(screen.getByTestId('devices.list.newer')).toBeInTheDocument();
  });
});
