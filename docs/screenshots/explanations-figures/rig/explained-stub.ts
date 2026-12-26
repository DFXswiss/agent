// Stands in for `tests/ui/explained.ts`: where a test would open a symbol, the page stops and stays.
let calls = 0;
export function explained(_testId: string, _root?: HTMLElement): string[] {
  if (calls++ === Number(new URLSearchParams(location.search).get('n') ?? 0)) throw new Error('STOP');
  return [];
}
