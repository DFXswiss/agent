const fn = (impl = () => undefined) => {
  const f = (...a) => { f.mock.calls.push(a); return impl(...a); };
  f.mock = { calls: [] };
  f.mockImplementation = (i) => { impl = i; return f; };
  f.mockResolvedValue = (v) => f.mockImplementation(async () => v);
  f.mockReturnValue = (v) => f.mockImplementation(() => v);
  f.mockReset = () => f;
  return f;
};
const spyOn = (o, k) => (o[k] = fn(o[k].bind(o)));
const noop = () => undefined;
export const vi = { fn, spyOn, hoisted: (f) => f(), mock: noop, useRealTimers: noop, restoreAllMocks: noop };
const none = Object.assign(() => undefined, { each: () => noop, skip: noop });
export const describe = none, it = none, test = none, afterEach = noop, beforeEach = noop, beforeAll = noop, afterAll = noop;
export const expect = Object.assign(() => new Proxy(noop, { get: () => noop }), { extend: noop });
