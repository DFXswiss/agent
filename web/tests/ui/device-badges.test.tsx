// The badges of a device the platform overview shows, on their own: the capacity warning of a hub that names no reasons
// (contracts/changes/CAPACITY-STATE.md), and the features a device has more or lacks (rule E-78).
import { render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import '../../src/core/i18n/lazy/devices';
import type { Capacity } from '../../src/core/org/capacity';
import { I18nProvider } from '../../src/ui/i18n';
import { CapacityBadge } from '../../src/ui/screens/devices/CapacityBadge';
import { FeaturesDiffer } from '../../src/ui/screens/devices/FeaturesDiffer';
import { StorageWarning } from '../../src/ui/screens/devices/StorageWarning';

const show = (element: ReactElement) => render(<I18nProvider value={createI18n('en')}>{element}</I18nProvider>);

describe('the capacity badge', () => {
  it('says the plain warning in red while the hub names no reason, and is amber where the host itself is not short', () => {
    const badge = (reasons: Parameters<typeof CapacityBadge>[0]['reasons']) => (
      <I18nProvider value={createI18n('en')}>
        <CapacityBadge capacity={{} as Capacity} reasons={reasons} plain="devices.capacity-low" testId="badge" />
      </I18nProvider>
    );
    const { rerender } = render(badge(null));
    expect(screen.getByTestId('badge')).toHaveTextContent(/^Capacity low$/);
    expect(screen.getByTestId('badge')).toHaveAttribute('data-reasons', '');
    expect(screen.getByTestId('badge')).toHaveAttribute('data-tone', 'red');
    rerender(badge(['memory', 'promised']));
    expect(screen.getByTestId('badge')).toHaveAttribute('data-reasons', 'memory promised');
    expect(screen.getByTestId('badge')).toHaveAttribute('data-tone', 'red');
    rerender(badge(['promised']));
    expect(screen.getByTestId('badge')).toHaveAttribute('data-reasons', 'promised');
    expect(screen.getByTestId('badge')).toHaveAttribute('data-tone', 'amber');
  });
});

describe('the warning of what fills the disk', () => {
  it('names only the part the hub names, and the number alone while no size is measured', () => {
    const low = { need: 'start', free_bytes: 1024 ** 3, needed_bytes: 2 * 1024 ** 3 } as const;
    const start = show(<StorageWarning notice={{ held_vms: null, low_disk: low }} testId="storage" />);
    // a size below ten units keeps one decimal (`formatBytes`), as everywhere on the monitoring pages
    expect(screen.getByTestId('storage')).toHaveTextContent(
      /^Disk too full for another VM1\.0 GiB free, 2\.0 GiB needed$/,
    );
    start.unmount();
    const build = show(
      <StorageWarning notice={{ held_vms: null, low_disk: { ...low, need: 'build' } }} testId="storage" />,
    );
    expect(screen.getByTestId('storage')).toHaveTextContent(
      /^Disk too full for the next image build1\.0 GiB free, 2\.0 GiB needed$/,
    );
    build.unmount();
    show(
      <StorageWarning
        notice={{ held_vms: { count: 2, bytes: null, reasons: [] }, low_disk: null }}
        detail
        testId="storage"
      />,
    );
    expect(screen.getByTestId('storage')).toHaveTextContent(/^Stopped VMs held for long2$/);
  });
});

describe('the badge of a device with other features', () => {
  it('names only the features it has more, only the ones it lacks, or both', () => {
    const text = (extra: string[], missing: string[]) => {
      const { unmount } = show(<FeaturesDiffer difference={{ extra, missing }} testId="differs" />);
      const found = screen.getByTestId('differs').textContent!;
      unmount();
      return found;
    };
    const more = text(['snapshots'], []);
    expect(more).toContain('snapshots');
    expect(more).not.toContain('·');
    const less = text([], ['egress']);
    expect(less).toContain('egress');
    expect(less).not.toContain('·');
    const both = text(['snapshots'], ['egress']);
    expect(both).toMatch(/snapshots · .*egress/);
  });
});
