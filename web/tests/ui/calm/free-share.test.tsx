// The large figure of a free share with its bar (`ui/calm/FreeShare.tsx`), shared by "Model availability" and the
// section "GitHub quota": the caller's text, the bar as wide as the share within its track, the figure red when nothing is left.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { FreeShare } from '../../../src/ui/calm/FreeShare';

describe('the large figure of a free share', () => {
  it.each([
    [-5, '0%', 'text-red-800'],
    [0, '0%', 'text-red-800'],
    [0.1, '0.1%', 'text-gray-900'],
    [34.9, '34.9%', 'text-gray-900'],
    [120, '100%', 'text-gray-900'],
  ])('draws %d beside its text as a bar of %s', (percent, width, colour) => {
    render(<FreeShare percent={percent} text="The text of the page" testId="figure" />);
    expect(screen.getByTestId('figure')).toHaveTextContent(/^The text of the page$/);
    // the warning is on the figure, which is always visible: the bar has no width at 0
    expect(screen.getByTestId('figure')).toHaveClass(colour);
    const fill = screen.getByTestId('figure').nextElementSibling!.firstElementChild!;
    expect(fill).toHaveStyle({ width });
    expect(fill).toHaveClass('bg-blue-700');
  });
});
