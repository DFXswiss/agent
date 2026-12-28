// U-WEB-subscriptions (SUB-HOURS-ORDER): a read that waits for its order beside the next refresh – a read that was
// replaced while it paused asks for nothing more, the newest read that ended counts, and an older one that ends later
// changes nothing.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ordered, refreshed } from '../../../src/core/subscriptions/orders';

const EVERY = 60_000;

interface Open {
  readonly live: () => boolean;
  readonly resolve: (value: string) => void;
  readonly reject: (failure: unknown) => void;
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('a read by its order', () => {
  it('asks for nothing more once it was replaced during its pause', async () => {
    const asked: string[] = [];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          return { order: { id: 'a'.repeat(22), state: 'waiting' } };
        },
      },
    } as never;
    let live = true;
    const read = expect(ordered(context, '/v1/figures', () => live)).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(50); // the first answer is there, the read pauses for 100 ms
    live = false;
    await vi.advanceTimersByTimeAsync(5000);
    await read;
    expect(asked).toEqual(['/v1/figures']);
  });

  it('ends within a minute also when every answer is slow', async () => {
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          await new Promise((resolve) => setTimeout(resolve, 500));
          return { order: { id: 'a'.repeat(22), state: 'waiting' } };
        },
      },
    } as never;
    let ended = false;
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code: 'unavailable' });
    void read.then(() => {
      ended = true;
    });
    await vi.advanceTimersByTimeAsync(58_000);
    expect(ended).toBe(false);
    await vi.advanceTimersByTimeAsync(2500); // the last answer may come up to 500 ms after the minute
    expect(ended).toBe(true);
    await read;
    expect(asked).toBeLessThan(65); // 121 without the limit of time
  });

  it('asks for nothing more when its pause ends after the minute', async () => {
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          return { order: { id: 'a'.repeat(22), state: 'waiting' } };
        },
      },
    } as never;
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(50); // the first answer is there, the read pauses for 100 ms
    vi.setSystemTime(Date.now() + 90_000);
    await vi.advanceTimersByTimeAsync(5000);
    await read;
    expect(asked).toBe(1);
  });
});

describe('the reads of every refresh', () => {
  function reads() {
    const open: Open[] = [];
    const seen: string[] = [];
    const stop = refreshed(
      (live) => new Promise<string>((resolve, reject) => open.push({ live, resolve, reject })),
      EVERY,
      (found) => seen.push(found),
      (failure) => seen.push(`failed ${String(failure)}`),
    );
    return { open, seen, stop };
  }

  it('drops the result and the failure of an older read that ends after a newer one', async () => {
    const { open, seen, stop } = reads();
    await vi.advanceTimersByTimeAsync(2 * EVERY);
    expect(open).toHaveLength(3);
    expect(open.map((read) => read.live())).toEqual([true, true, true]);
    open[2]!.resolve('newest');
    await vi.advanceTimersByTimeAsync(0);
    expect(open.map((read) => read.live())).toEqual([false, false, false]);
    open[0]!.resolve('oldest');
    open[1]!.reject('late');
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual(['newest']);
    stop();
  });

  it('shows a slow read that ends before the next one, and recovers from its failure', async () => {
    const { open, seen, stop } = reads();
    await vi.advanceTimersByTimeAsync(EVERY);
    open[0]!.reject('slow'); // the second read is open already: the failure is shown, not waited out
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual(['failed slow']);
    expect(open[1]!.live()).toBe(true);
    open[1]!.resolve('again');
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual(['failed slow', 'again']);
    stop();
  });

  it('ends with the page: no read follows and none that is open shows anything', async () => {
    const { open, seen, stop } = reads();
    stop();
    expect(open[0]!.live()).toBe(false);
    open[0]!.resolve('late');
    await vi.advanceTimersByTimeAsync(3 * EVERY);
    expect(open).toHaveLength(1);
    expect(seen).toEqual([]);
  });
});
