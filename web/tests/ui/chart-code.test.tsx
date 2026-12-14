// U-WEB-ui-chart-code: a page with a chart asks for the chart's chunk when it opens on a wide screen (06-web.md
// section 12.2a), never on a phone, and a chunk that fails to load stays the chart's matter.
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const loaded = vi.hoisted(() => ({ count: 0 }));

vi.mock('../../src/ui/charts/UPlotChart', () => {
  loaded.count += 1;
  throw new Error('chunk not loadable');
});

const { useChartCode } = await import('../../src/ui/charts/Chart');

function Page() {
  useChartCode();
  return <p>page</p>;
}

afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia;
});

describe('the chart code of a page', () => {
  it('is not asked for on a phone', async () => {
    window.matchMedia = vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })) as never;
    render(<Page />);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(loaded.count).toBe(0);
  });

  it('is asked for on a wide screen, and a failed chunk does not break the page', async () => {
    const view = render(<Page />);
    await vi.waitFor(() => expect(loaded.count).toBe(1));
    expect(view.getByText('page')).toBeInTheDocument();
  });
});
