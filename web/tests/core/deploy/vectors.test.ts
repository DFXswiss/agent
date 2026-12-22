// CON-02 (TypeScript side) for the deploy mailbox (`vector-suite.ts`): every positive vector of
// `contracts/vectors/deploy-mailbox.json` reproduced byte for byte by `src/core/deploy`, every negative case of a browser
// operation refused with exactly its code, and every operation and case left to the hub named with its reason.
import { describe, expect, it } from 'vitest';
import { codeOf } from '../crypto/helpers';
import {
  DEPLOY_CONSUMED,
  DEPLOY_OPS,
  deployFile,
  deployNegative,
  deployPositive,
  HUB_ONLY_CASES,
  HUB_ONLY_OPS,
} from './vector-suite';

describe.each(DEPLOY_CONSUMED)('contracts/vectors/%s.json', (name) => {
  const file = deployFile(name);

  it('reproduces the keys, the signed texts and one entry of each kind', async () => {
    await deployPositive(file);
  });

  it('refuses every negative case of a browser operation with exactly its code', async () => {
    const cases = deployNegative(file);
    expect(cases.length).toBeGreaterThan(0);
    for (const item of cases)
      expect(`${item.name}: ${await codeOf(() => DEPLOY_OPS[item.op]!(item.args))}`).toBe(
        `${item.name}: ${item.error}`,
      );
  });

  it("names each operation once: the browser's or the hub's, and no case of the hub that is not in the file", () => {
    const named = new Set<string>(file.invalid.map((item: { op: string }) => item.op));
    expect([...named].filter((op) => Object.hasOwn(DEPLOY_OPS, op) === Object.hasOwn(HUB_ONLY_OPS, op))).toEqual([]);
    expect([...Object.keys(DEPLOY_OPS), ...Object.keys(HUB_ONLY_OPS)].filter((op) => !named.has(op))).toEqual([]);
    const cases = new Map<string, string>(
      file.invalid.map((item: { name: string; op: string }) => [item.name, item.op]),
    );
    expect(
      Object.keys(HUB_ONLY_CASES).filter((item) => !cases.has(item) || !Object.hasOwn(DEPLOY_OPS, cases.get(item)!)),
    ).toEqual([]);
  });
});
