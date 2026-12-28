// The large figure of a free share with its bar (`ui/calm/ShareFigure.tsx`), shared by "Model availability" and the
// section "GitHub quota": the caller's text, the bar as wide as the share within its track, red when nothing is left.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ShareBar, ShareFigure } from '../../../src/ui/calm/ShareFigure';

const bar = (percent: number, fill = false) =>
  render(<ShareBar percent={percent} fill={fill} />).container.firstElementChild as HTMLElement;

describe('the large figure of a free share', () => {
  it('shows the text of its caller with the bar beside it', () => {
    render(<ShareFigure percent={34.9} text="34.9% free" testId="figure" />);
    const figure = screen.getByTestId('figure');
    expect(figure).toHaveTextContent(/^34.9% free$/);
    expect(figure.nextElementSibling!.firstElementChild).toHaveStyle({ width: '34.9%' });
  });

  it.each([
    [-5, '0%', 'bg-red-700'],
    [0, '0%', 'bg-red-700'],
    [0.1, '0.1%', 'bg-blue-700'],
    [120, '100%', 'bg-blue-700'],
  ])('draws %d as a bar of %s', (percent, width, colour) => {
    const part = bar(percent).firstElementChild!;
    expect(part).toHaveStyle({ width });
    expect(part).toHaveClass(colour);
  });

  it('is as wide as its cell in a row', () => {
    expect(bar(50)).toHaveClass('w-60');
    expect(bar(50, true)).toHaveClass('w-full');
  });
});
