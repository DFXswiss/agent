// U-WEB-core-net (ADR-1191, the hidden tabs of 2026-12-19): outside a browser (tests of the core, a worker) the page
// counts as shown – `onceShown` runs at once and `subscribeVisibility` subscribes nothing.
import { describe, expect, it, vi } from 'vitest';
import { onceShown, pageHidden, subscribeVisibility } from '../../../src/core/net/visibility';

describe('visibility without a document', () => {
  it('counts the page as shown, runs at once and subscribes nothing', () => {
    expect(pageHidden()).toBe(false);
    const run = vi.fn();
    onceShown(run);
    expect(run).toHaveBeenCalledTimes(1);
    const listener = vi.fn();
    const end = subscribeVisibility(listener);
    end();
    expect(listener).not.toHaveBeenCalled();
  });
});
