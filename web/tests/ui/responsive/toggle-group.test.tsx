// The segmented control (`ToggleGroup`, 06-web.md section 12.3a): below `sm` each button is as narrow as its 44 px touch
// target allows, so the four choices of the age filter of the one Pull Requests page fit a 360 px screen without
// scrolling sideways (`devices/pulls.spec.ts` measures it in the browser); from `sm` each is at least 88 px wide.
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { ToggleGroup } from '../../../src/ui/responsive/ToggleGroup';

afterEach(() => {
  cleanup();
});

describe('the segmented control', () => {
  it('keeps a 44 px target for every button and widens the buttons only from sm', () => {
    render(
      <ToggleGroup
        value=""
        values={['', '24h', '3d', '7d']}
        label="Age"
        text={(value) => (value === '' ? 'All' : `> ${value}`)}
        onChange={() => undefined}
        testId="age"
      />,
    );
    for (const value of ['', '24h', '3d', '7d']) {
      const classes = screen.getByTestId(`age.${value}`).className.split(' ');
      expect(classes).toEqual(expect.arrayContaining(['min-h-11', 'min-w-11', 'sm:min-w-[88px]']));
      expect(classes).not.toContain('min-w-[88px]');
    }
    expect(screen.getByRole('group', { name: 'Age' })).toHaveAttribute('data-testid', 'age');
  });
});
