// U-WEB-home-availability: the trend of the card "Model availability" of Home (the prototype's `quotaCourse`): the
// past of a line as an SVG path in a box of 100 × 100 (0 % at the bottom), a gap of the course a break of the line,
// and the hub's preview as steps from now in the middle to the end at the right edge.
import { describe, expect, it } from 'vitest';
import { aheadPath, trendPath } from '../../src/ui/screens/home/ModelAvailability';

describe('the trend of "Model availability"', () => {
  it('draws the past over the whole box, breaking the line at a step without a figure', () => {
    expect(trendPath([100, 50, 0])).toBe('M0 0 L50 50 L100 100');
    expect(trendPath([20, null, 40, 60])).toBe('M0 80 M66.67 60 L100 40');
    expect(trendPath([null, null])).toBeNull();
    // a value beyond the scale stays in the box
    expect(trendPath([120, -5])).toBe('M0 0 L100 100');
  });

  it('draws the preview as steps from now to the end, each value held until the next point', () => {
    const from = 1_000;
    const to = 1_000 + 24 * 3_600_000;
    expect(aheadPath([from, from + 12 * 3_600_000, to], [10, 100, 100], from, to)).toBe('M50 90 H75 V0 H100 V0 H100');
    expect(aheadPath([from], [null], from, to)).toBeNull();
    expect(aheadPath([from], [50], from, from)).toBeNull();
  });
});
