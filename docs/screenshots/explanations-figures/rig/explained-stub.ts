// Stands in for `tests/ui/explained.ts`: where a test would open a symbol, the page stops and stays.
let calls = 0;
const stop = () => {
  if (calls++ === Number(new URLSearchParams(location.search).get('n') ?? 0)) throw new Error('STOP');
};
export function explained(_testId: string, _where?: HTMLElement): string {
  stop();
  return '';
}
export function infoTexts(_testId: string, _where?: HTMLElement): string[] {
  stop();
  return [];
}
