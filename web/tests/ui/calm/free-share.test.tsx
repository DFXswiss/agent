// The large figure of a free share with its bar (`ui/calm/FreeShare.tsx`), shared by "Model availability" and the
// section "GitHub quota": the caller's text, the bar as wide as the share within its track, red when nothing is left.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { FreeShare } from '../../../src/ui/calm/FreeShare';

describe('the large figure of a free share', () => {
  it.each([
    [-5, '0%', 'bg-red-700'],
    [0, '0%', 'bg-red-700'],
    [0.1, '0.1%', 'bg-blue-700'],
    [34.9, '34.9%', 'bg-blue-700'],
    [120, '100%', 'bg-blue-700'],
  ])('draws %d beside its text as a bar of %s', (percent, width, colour) => {
    render(<FreeShare percent={percent} text="The text of the page" testId="figure" />);
    expect(screen.getByTestId('figure')).toHaveTextContent(/^The text of the page$/);
    const fill = screen.getByTestId('figure').nextElementSibling!.firstElementChild!;
    expect(fill).toHaveStyle({ width });
    expect(fill).toHaveClass(colour);
  });
});
