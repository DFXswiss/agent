// `PrfWarning` and `PrfPlaces` (06-web.md section 3.3): the warning appears only for an explicit "unsupported", and an
// answer that arrives after the page left is dropped.
import { act, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PrfSupport } from '../../src/core/passkey/capabilities';
import { PrfWarning } from '../../src/ui/prf-missing/PrfWarning';

describe('PrfWarning', () => {
  it.each<[PrfSupport, boolean]>([
    ['unsupported', true],
    ['supported', false],
    ['unknown', false],
  ])('for %s shows the warning: %s', async (answer, shown) => {
    render(<PrfWarning check={async () => answer} />);
    await act(async () => undefined);
    expect(screen.queryByTestId('prf-warning') !== null).toBe(shown);
    // the hint and the warning never show together (one presentation per page)
    expect(screen.queryByTestId('prf-hint') !== null).toBe(!shown);
    if (shown) {
      expect(screen.getByTestId('prf-places.works')).toHaveTextContent('Safari on iOS 18 or macOS 15');
      expect(screen.getByTestId('prf-places.works')).toHaveTextContent('over USB');
      expect(screen.getByTestId('prf-places.not')).toHaveTextContent('Windows Hello');
      expect(screen.getByTestId('prf-warning')).toHaveTextContent('You can still try here.');
    } else {
      expect(screen.getByTestId('prf-hint')).toHaveTextContent(
        'save it in Google Password Manager or iCloud Keychain – not in the Chrome profile',
      );
    }
  });

  it('drops an answer that arrives after the unmount', async () => {
    let answer: (value: PrfSupport) => void = () => undefined;
    const pending = new Promise<PrfSupport>((resolve) => {
      answer = resolve;
    });
    const { unmount } = render(<PrfWarning check={() => pending} />);
    expect(screen.queryByTestId('prf-warning')).toBeNull();
    // while the answer is pending the hint stands
    expect(screen.getByTestId('prf-hint')).toBeInTheDocument();
    unmount();
    await act(async () => answer('unsupported'));
    expect(screen.queryByTestId('prf-warning')).toBeNull();
  });
});
