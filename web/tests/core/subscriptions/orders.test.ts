// U-WEB-subscriptions (SUB-HOURS-ORDER): a read that waits for its order beside the next refresh – a read that was
// replaced while it paused asks for nothing more, the newest read that ended counts, and an older one that ends later
// changes nothing; a passing failure (no answer, 5xx) is asked again a few times, and so is the limit of requests (429
// with its time) on a request that names an order, a refusal never; a pause that ends late (a tab in the background) does
// not end the read; and how many requests an order takes.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError, VERIFICATION_FAILURES } from '../../../src/core/net/signedFetch';
import { ordered, refreshed } from '../../../src/core/subscriptions/orders';

const EVERY = 60_000;
const ORDER = 'a'.repeat(22);
const FIGURES = { figures: [1, 2, 3] };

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
    expect(asked).toBeLessThan(45); // 61 without the limit of time
  });

  it.each([
    [1000, 6],
    [5000, 10],
    [30_000, 35],
  ])('asks an order the hub makes in %i ms with %i requests in all', async (ms, requests) => {
    const start = Date.now();
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          return Date.now() - start < ms ? { order: { id: ORDER, state: 'working' } } : FIGURES;
        },
      },
    } as never;
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(ms + 1000);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toBe(requests);
  });

  it('goes on after a pause that ends long after its time, as in a tab in the background', async () => {
    const asked: string[] = [];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          return asked.length === 1 ? { order: { id: ORDER, state: 'waiting' } } : FIGURES;
        },
      },
    } as never;
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(50); // the first answer is there, the read pauses for 100 ms
    vi.setSystemTime(Date.now() + 90_000); // the page did not run for 90 s
    await vi.advanceTimersByTimeAsync(100);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toEqual(['/v1/figures', `/v1/figures?order=${ORDER}`]);
  });

  it('counts a pause that ends only a little late, and ends when that passes the minute', async () => {
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          await new Promise((resolve) => setTimeout(resolve, 59_850)); // a slow answer at the end of the minute
          return { order: { id: ORDER, state: 'waiting' } };
        },
      },
    } as never;
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(59_900); // the answer is there, the read pauses for 100 ms
    vi.setSystemTime(Date.now() + 500); // half a second late: within what a busy page loses
    await vi.advanceTimersByTimeAsync(100);
    await read;
    expect(asked).toBe(1);
  });

  it('still ends after its asks when every pause ends late', async () => {
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          return { order: { id: ORDER, state: 'waiting' } };
        },
      },
    } as never;
    let ended = false;
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code: 'unavailable' });
    void read.then(() => {
      ended = true;
    });
    await vi.advanceTimersByTimeAsync(50); // the first answer is there, the read pauses
    for (let turn = 0; turn < 200 && !ended; turn += 1) {
      vi.setSystemTime(Date.now() + 90_000);
      await vi.advanceTimersByTimeAsync(500);
    }
    await read;
    expect(asked).toBe(61); // the first request and 60 more
  });
});

describe('a read through a passing failure', () => {
  /** A client whose answers are `answers` in turn, a failure thrown, the last one for every later request. */
  function hub(...answers: unknown[]) {
    const asked: string[] = [];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          const answer = answers[Math.min(asked.length - 1, answers.length - 1)];
          if (answer instanceof Error) throw answer;
          return answer;
        },
      },
    } as never;
    return { asked, context };
  }
  const waiting = { order: { id: ORDER, state: 'waiting' } };

  it('asks the first request again after one 503', async () => {
    const { asked, context } = hub(new HubError('unavailable', 503), FIGURES);
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(249);
    expect(asked).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toEqual(['/v1/figures', '/v1/figures']);
  });

  it('asks a later request again with the same order after a failure of the network', async () => {
    const { asked, context } = hub(waiting, new HubError('unavailable', 0), FIGURES);
    const read = ordered(context, '/v1/figures?since=1', () => true);
    await vi.advanceTimersByTimeAsync(350);
    await expect(read).resolves.toEqual(FIGURES);
    const named = `/v1/figures?since=1&order=${ORDER}`;
    expect(asked).toEqual(['/v1/figures?since=1', named, named]);
  });

  it('asks the first order of a route again that is ordered only when asked to', async () => {
    const { asked, context } = hub(new HubError('unavailable', 502), FIGURES);
    const read = ordered(context, '/v1/figures', () => true, 'new');
    await vi.advanceTimersByTimeAsync(250);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toEqual(['/v1/figures?order=new', '/v1/figures?order=new']);
  });

  it('waits the time a 503 names when it fits, and fails at once with one that does not', async () => {
    const { asked, context } = hub(new HubError('unavailable', 503, null, 2), FIGURES);
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(1999);
    expect(asked).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    await expect(read).resolves.toEqual(FIGURES);
    const long = hub(new HubError('unavailable', 503, null, 30), FIGURES);
    await expect(ordered(long.context, '/v1/figures', () => true)).rejects.toMatchObject({ status: 503 });
    expect(long.asked).toHaveLength(1);
  });

  it('ends with the real failure when it lasts, within a few seconds', async () => {
    const lasting = new HubError('unavailable', 503);
    const { asked, context } = hub(lasting);
    const start = Date.now();
    let failure: unknown = null;
    const read = ordered(context, '/v1/figures', () => true).catch((error: unknown) => {
      failure = error;
    });
    await vi.advanceTimersByTimeAsync(4999);
    expect(failure).toBeNull();
    await vi.advanceTimersByTimeAsync(1);
    await read;
    expect(failure).toBe(lasting);
    expect(asked).toHaveLength(5);
    expect(Date.now() - start).toBe(5000);
  });

  it('asks passing failures again at most four times over the whole read, answers between them included', async () => {
    const down = new HubError('unavailable', 0);
    const { asked, context } = hub(down, down, waiting, down, down, FIGURES);
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(5000);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toHaveLength(6);
    const fifth = hub(down, down, waiting, down, down, down, FIGURES);
    const failed = expect(ordered(fifth.context, '/v1/figures', () => true)).rejects.toBe(down);
    await vi.advanceTimersByTimeAsync(5000);
    await failed;
    expect(fifth.asked).toHaveLength(6);
  });

  it('ends with the failure of work that fails every time, though each failure is followed by a new order', async () => {
    // the hub hands a failed order out once and answers the next request that names it with a new order
    const down = new HubError('unavailable', 503);
    const asked: string[] = [];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          if (asked.length % 2 === 0) throw down;
          return { order: { id: `order-${asked.length}`, state: 'waiting' } };
        },
      },
    } as never;
    let failure: unknown = null;
    const read = ordered(context, '/v1/figures', () => true).catch((error: unknown) => {
      failure = error;
    });
    await vi.advanceTimersByTimeAsync(2399); // the pauses 100, 150, 250, 400 and 500 ms, and four times 250 ms
    expect(failure).toBeNull();
    await vi.advanceTimersByTimeAsync(1);
    await read;
    expect(failure).toBe(down);
    expect(asked).toHaveLength(10); // five orders and five failures, the last one shown
  });

  it.each([
    ['a refusal', new HubError('forbidden', 403)],
    ['a refusal for the rate', new HubError('rate_limited', 429, null, 1)],
    ['an answer that does not verify', new HubError('signature_invalid', 200)],
    ['an error of the page', new Error('aborted')],
  ])('does not ask again after %s', async (_name, refusal) => {
    const { asked, context } = hub(refusal, FIGURES);
    await expect(ordered(context, '/v1/figures', () => true)).rejects.toBe(refusal);
    await vi.advanceTimersByTimeAsync(5000);
    expect(asked).toHaveLength(1);
  });

  it.each([...VERIFICATION_FAILURES])(
    'ends at once with %s on a 503 whose check failed, before its status is looked at',
    async (code) => {
      const unverifiedAnswer = new HubError(code, 503);
      const { asked, context } = hub(unverifiedAnswer, FIGURES);
      await expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code, status: 503 });
      await vi.advanceTimersByTimeAsync(5000);
      expect(asked).toHaveLength(1);
      // also on a request that names an order, and with the time to wait of a 503
      const later = hub(waiting, new HubError(code, 503, null, 1), FIGURES);
      const read = expect(ordered(later.context, '/v1/figures', () => true)).rejects.toMatchObject({ code });
      await vi.advanceTimersByTimeAsync(5000);
      await read;
      expect(later.asked).toHaveLength(2);
    },
  );

  it('still asks an ordinary 503 again beside the codes of a failed check', async () => {
    expect(VERIFICATION_FAILURES).toEqual(new Set(['signature_invalid', 'time_skew']));
    const { asked, context } = hub(new HubError('unavailable', 503), FIGURES);
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(250);
    await expect(read).resolves.toEqual(FIGURES);
    expect(asked).toHaveLength(2);
  });

  it('does not ask again after a malformed order', async () => {
    const { asked, context } = hub({ order: { id: 7 } }, FIGURES);
    await expect(ordered(context, '/v1/figures', () => true)).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(5000);
    expect(asked).toHaveLength(1);
  });

  it('asks for nothing more once it was replaced during the pause after a failure', async () => {
    const down = new HubError('unavailable', 503);
    const { asked, context } = hub(down, FIGURES);
    let live = true;
    const read = expect(ordered(context, '/v1/figures', () => live)).rejects.toBe(down);
    await vi.advanceTimersByTimeAsync(100);
    live = false;
    await vi.advanceTimersByTimeAsync(5000);
    await read;
    expect(asked).toHaveLength(1);
    // replaced before the pause: no pause at all
    const again = hub(down, FIGURES);
    await expect(ordered(again.context, '/v1/figures', () => false)).rejects.toBe(down);
    expect(again.asked).toHaveLength(1);
  });

  it('asks a failure no more once the read has asked as often as it may', async () => {
    const down = new HubError('unavailable', 503);
    const answers: unknown[] = Array.from({ length: 60 }, () => waiting);
    const { asked, context } = hub(...answers, down);
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toBe(down);
    await vi.advanceTimersByTimeAsync(65_000);
    await read;
    expect(asked).toHaveLength(61);
  });

  it('waits the time the limit of requests names on a request that names an order, also beyond a few seconds', async () => {
    const { asked, context } = hub(waiting, new HubError('rate_limited', 429, null, 8), FIGURES);
    const read = ordered(context, '/v1/figures', () => true);
    await vi.advanceTimersByTimeAsync(8099); // the first answer, 100 ms, the 429, then its 8 s
    expect(asked).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    await expect(read).resolves.toEqual(FIGURES);
    const named = `/v1/figures?order=${ORDER}`;
    expect(asked).toEqual(['/v1/figures', named, named]);
  });

  it('ends with rate_limited when the limit of requests lasts', async () => {
    const limited = new HubError('rate_limited', 429, null, 1);
    const { asked, context } = hub(waiting, limited);
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toBe(limited);
    await vi.advanceTimersByTimeAsync(6100); // 100 ms, then 1 s, 1 s, 1.5 s and 2.5 s
    await read;
    expect(asked).toHaveLength(6);
  });

  it.each([
    ['without the time to wait', new HubError('rate_limited', 429)],
    ['with more time to wait than the read has left', new HubError('rate_limited', 429, null, 60)],
  ])('does not wait for the limit of requests %s', async (_name, limited) => {
    const { asked, context } = hub(waiting, limited, FIGURES);
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toBe(limited);
    await vi.advanceTimersByTimeAsync(100);
    await read;
    expect(asked).toHaveLength(2);
  });

  it('does not wait for the limit of requests on the first order of a route that is ordered only when asked to', async () => {
    const limited = new HubError('rate_limited', 429, null, 1);
    const { asked, context } = hub(limited, FIGURES);
    await expect(ordered(context, '/v1/figures', () => true, 'new')).rejects.toBe(limited);
    expect(asked).toEqual(['/v1/figures?order=new']);
  });

  it('fails with the failure when the time of the read is up', async () => {
    const down = new HubError('unavailable', 503);
    let asked = 0;
    const context = {
      client: {
        request: async () => {
          asked += 1;
          if (asked === 1) {
            await new Promise((resolve) => setTimeout(resolve, 59_900)); // a slow answer at the end of the minute
            return { order: { id: ORDER, state: 'waiting' } };
          }
          throw down;
        },
      },
    } as never;
    const read = expect(ordered(context, '/v1/figures', () => true)).rejects.toBe(down);
    await vi.advanceTimersByTimeAsync(61_000);
    await read;
    expect(asked).toBe(2);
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
