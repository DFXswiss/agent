// U-WEB-home-availability: the trend of the card "Model availability" of Home (the prototype's `quotaCourse`): the
// past of a line as steps in a box of 100 × 100 (0 % at the bottom) up to now, each value standing until the next
// reading, and the hub's preview as steps from now in the middle to the end at the right edge.
import { describe, expect, it } from 'vitest';
import { aheadPath, trendPath } from '../../src/ui/screens/home/ModelAvailability';

describe('the trend of "Model availability"', () => {
  it('draws the past as steps to now, each value standing until the next reading', () => {
    expect(trendPath([100, 50, 0])).toBe('M0 0 H33.33 V50 H66.67 V100 H100');
    // a step without a figure continues the value before it; the line starts at the first reading
    expect(trendPath([null, 20, null, 60])).toBe('M25 80 H50 H75 V40 H100');
    // one reading (a fresh workspace: the hub keeps a sample only where a reading was) is a line to now already
    expect(trendPath([null, null, null, 30])).toBe('M75 70 H100');
    expect(trendPath([null, null])).toBeNull();
    // beside the preview the past ends at the middle ("Now"); a value beyond the scale stays in the box
    expect(trendPath([120, -5], 50)).toBe('M0 0 H25 V100 H50');
  });

  it('draws the preview as steps from now to the end, each value held until the next point', () => {
    const from = 1_000;
    const to = 1_000 + 24 * 3_600_000;
    expect(aheadPath([from, from + 12 * 3_600_000, to], [10, 100, 100], from, to)).toBe('M50 90 H75 V0 H100 V0 H100');
    // the preview of 7 days cut to the 24 hours shown: a later point is not drawn
    expect(aheadPath([from, to + 3_600_000], [10, 100], from, to)).toBe('M50 90 H100');
    expect(aheadPath([from], [null], from, to)).toBeNull();
    expect(aheadPath([from], [50], from, from)).toBeNull();
  });
});
