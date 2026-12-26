// The fixed orders of the two reviews of a release (`core/release/reviewOrder.ts`), compared with their exact texts in
// `orders/`: a change of an order is a change of these files, to be read as a whole.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { type OrderFacts, reviewOrder, reviewTitle } from '../../../src/core/release/reviewOrder';
import { sendable } from '../../../src/core/tasks/send';

const FULL: OrderFacts = {
  repo: 'dfxswiss/agent',
  number: 2292,
  baseSha: 'c'.repeat(40),
  headSha: 'a'.repeat(40),
  fromSha: null,
  buildsOn: null,
};
const ADDED: OrderFacts = {
  ...FULL,
  fromSha: 'b'.repeat(40),
  buildsOn: { taskId: '0190f000-0000-7000-8000-000000000001', headSha: 'b'.repeat(40) },
};
/** Another core repository with `staging` -> `main`, which holds none of the platform's documents. */
const OTHER: OrderFacts = { ...FULL, repo: 'dfxswiss/app', number: 1207 };
const text = (name: string): string =>
  readFileSync(new URL(`./orders/${name}.txt`, import.meta.url), 'utf8').replace(/\n$/, '');

describe('reviewOrder', () => {
  it('gives the exact order of each review', () => {
    expect(reviewOrder('release_review', FULL)).toBe(text('release-review'));
    expect(reviewOrder('security_review', FULL)).toBe(text('security-review'));
    expect(reviewOrder('security_review', ADDED)).toBe(text('security-review-added'));
  });

  it('gives orders that hold for a repository without the documents of the platform', () => {
    expect(reviewOrder('release_review', OTHER)).toBe(text('release-review-other'));
    expect(reviewOrder('security_review', OTHER)).toBe(text('security-review-other'));
  });

  it('adds to an earlier run only for a security review that names one with its head', () => {
    // a release review always judges the whole diff
    expect(reviewOrder('release_review', ADDED)).toBe(text('release-review'));
    expect(reviewOrder('security_review', { ...ADDED, fromSha: null })).toBe(text('security-review'));
    expect(reviewOrder('security_review', { ...ADDED, buildsOn: null })).toBe(text('security-review'));
  });

  it('is a prompt the hub takes, also with the longest names', () => {
    const long = { ...ADDED, repo: `${'o'.repeat(100)}/${'r'.repeat(100)}` };
    for (const type of ['release_review', 'security_review'] as const) {
      const order = reviewOrder(type, long);
      expect(sendable(order)).toBe(true);
      expect(order).toContain(`\`github.comment\` on ${long.repo}#2292`);
    }
  });

  it('names the review, the pull request and the head in the title', () => {
    expect(reviewTitle('release_review', FULL)).toBe('Release review: dfxswiss/agent#2292 at aaaaaaaaaaaa');
    expect(reviewTitle('security_review', FULL)).toBe('Security review: dfxswiss/agent#2292 at aaaaaaaaaaaa');
  });
});
