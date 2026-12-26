// Stands in for `vitest` in the browser: it keeps the steps of a UI test so that `entry.tsx` can replay one up to a
// point and leave the page there. Nothing is asserted (`expect` accepts everything): this makes pictures, no test.
import { fn, spyOn } from '@vitest/spy';
const RealDate = Date;
let shift = null;
class PageDate extends RealDate {
  constructor(...a) { if (a.length === 0) super(PageDate.now()); else super(...a); }
  static now() { return shift ?? RealDate.now(); }
}
const setNow = (v) => { shift = v === undefined ? RealDate.now() : new RealDate(v).getTime(); globalThis.Date = PageDate; };
export const vi = {
  fn, spyOn, mock() {}, hoisted: (f) => f(), mocked: (x) => x,
  stubGlobal(k, v) { globalThis[k] = v; }, unstubAllGlobals() {}, restoreAllMocks() {},
  useFakeTimers(o = {}) { if (o.now !== undefined) setNow(o.now); return vi; },
  setSystemTime(v) { setNow(v); return vi; },
  useRealTimers() { return vi; },
  advanceTimersByTime() { return vi; }, async advanceTimersByTimeAsync() { return vi; },
};
export const steps = { all: [], before: [], each: [] };
const add = (name, run) => steps.all.push({ name, run });
export const it = Object.assign(add, {
  each: (rows) => (name, run) => rows.forEach((row, i) => add(`${name} #${i}`, () => run(...(Array.isArray(row) ? row : [row])))),
  skip() {},
});
export const test = it;
export const describe = Object.assign((_n, f) => f(), { each: (rows) => (_n, f) => rows.forEach((r) => f(...(Array.isArray(r) ? r : [r]))) });
export const beforeEach = (f) => steps.each.push(f);
export const beforeAll = (f) => steps.before.push(f);
export const afterEach = () => {};
export const afterAll = () => {};
const accept = new Proxy(function () {}, { get: (_t, k) => (k === 'then' ? undefined : accept), apply: () => undefined });
export const expect = Object.assign(() => accept, {
  stringContaining: (x) => x, stringMatching: (x) => x, arrayContaining: (x) => x, objectContaining: (x) => x, any: (x) => x, anything: () => null, extend() {},
});
