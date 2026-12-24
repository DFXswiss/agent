// Whether `setup.ts` loads the lazy screens before the tests of a file.
//
// `src/ui/router.tsx` imports every `routes.tsx` at once, and each registers its screens (`lazyScreen`), 125 of them.
// A test file that imports the router - directly, or through `harness.tsx` for `makeApp` alone - registers them all,
// and the setup then loads the whole client before the file's first test: every screen module is transformed and run in the
// file's own worker. That is the right default, because a test that renders a route needs its screen at once. For a
// file that renders no lazy screen it is the heaviest part of the file, and beside other work on the runner it ran
// into the limit of its hook (run 51547383463: the hook of `release-keys.test.tsx` ended at its 10 s).
//
// Such a file says so with `withoutLazyScreens()` at its top, before its tests are collected. It loses no check: a lazy
// screen it would render after all shows the frame `screen.loading` instead of the screen, so a test that expects the
// screen fails and names what is missing. The state is the file's own: Vitest gives every test file its own modules.

let wanted = true;

/** For a test file that renders no lazy screen: the setup loads none before its tests. */
export function withoutLazyScreens(): void {
  wanted = false;
}

/** Whether the setup loads every registered lazy screen before the tests of this file (the default). */
export function lazyScreensWanted(): boolean {
  return wanted;
}
