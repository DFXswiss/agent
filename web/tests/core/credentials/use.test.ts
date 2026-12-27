// U-WEB-credentials (ADR-090 section 3, ADR-1882 as amended on 2026-12-27): the sealed use of a subscription has one
// form for both agent programs, `use` of their two contracts: exactly the pool and at most 50 different organizations.
import { describe, expect, it } from 'vitest';
import { isContractUse, MAX_ORGS } from '../../../src/core/credentials/use';

const org = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const orgs = (count: number) => Array.from({ length: count }, (_, n) => org(n));

describe('isContractUse', () => {
  it('takes the pool and up to the most organizations', () => {
    for (const use of [
      { pool: false, orgs: [] },
      { pool: true, orgs: [org(1)] },
      { pool: false, orgs: orgs(MAX_ORGS) },
    ])
      expect(isContractUse(use)).toBe(true);
  });

  it('refuses everything else', () => {
    for (const use of [
      null,
      [],
      { pool: true },
      { orgs: [] },
      { pool: true, orgs: [], extra: 1 },
      { pool: 'yes', orgs: [] },
      { pool: true, orgs: org(1) },
      { pool: true, orgs: [1] },
      { pool: true, orgs: ['x'] },
      { pool: true, orgs: ['0190f000-0000-4000-8000-000000000001'] },
      { pool: true, orgs: [org(1), org(1)] },
      { pool: true, orgs: orgs(MAX_ORGS + 1) },
    ])
      expect(isContractUse(use)).toBe(false);
  });
});
