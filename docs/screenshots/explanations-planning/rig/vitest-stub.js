// Stands in for `vitest` (no test runs here) and for the three Node modules a test file reads sources with.
const noop = () => undefined;
const fn = (impl = noop) => {
  const f = (...a) => {
    f.mock.calls.push(a);
    return impl(...a);
  };
  f.mock = { calls: [] };
  f.mockImplementation = (i) => {
    impl = i;
    return f;
  };
  return f;
};
export const vi = new Proxy({ fn, hoisted: (make) => make() }, { get: (own, key) => own[key] ?? noop });
export const describe = Object.assign(noop, { each: () => noop });
export const it = describe, test = describe;
export const afterEach = noop, beforeEach = noop, beforeAll = noop, afterAll = noop;
/** Every matcher of `expect` answers nothing. */
export const expect = new Proxy(noop, { get: () => expect, apply: () => expect });
export const readFileSync = () => '', readdirSync = () => [], existsSync = () => false;
export const join = (...parts) => parts.join('/'), dirname = (path) => path, resolve = join, relative = join, basename = dirname;
export const fileURLToPath = String, pathToFileURL = String;
