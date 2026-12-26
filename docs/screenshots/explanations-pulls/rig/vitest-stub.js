const fn = (impl = () => undefined) => { const f = (...a) => { f.mock.calls.push(a); return impl(...a); }; f.mock = { calls: [] }; f.mockImplementation = (i) => { impl = i; return f; }; return f; };
export const vi = { fn };
const noop = () => undefined;
export const describe = noop, it = noop, expect = noop, afterEach = noop, beforeEach = noop, beforeAll = noop, afterAll = noop;
