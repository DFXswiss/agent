// The coverage provider of the unit tests (e2e/fixtures/coverage-provider.ts): the report gets the data of a source file
// once, merged over all test files, and the thresholds still get theirs.
import { expect, it, vi } from 'vitest';
import { mergedPerFile, type Provider } from '../../e2e/fixtures/coverage-provider.ts';

it('hands the report one merged entry per source file and leaves the thresholds their data', async () => {
  const read = vi.fn(async () => {});
  const convert = vi.fn(async () => 'the map of the thresholds');
  const perTestFile = vi.fn(async () => {});
  class V8 {}
  Object.assign(V8.prototype, { readCoverageFiles: read, convertCoverage: convert });
  class Monocart extends V8 {
    coverageReport = { add: vi.fn(async () => {}) };
    addSources = vi.fn(async (entries: { url: string; source?: string }[]) => {
      for (const entry of entries) entry.source = 'const a = 1;';
    });
  }
  Object.assign(Monocart.prototype, { readCoverageFiles: perTestFile });
  const report = new Monocart();
  const provider = mergedPerFile(report as unknown as Provider);

  const options = { onFileRead: () => {} };
  await provider.readCoverageFiles(options);
  expect(read).toHaveBeenCalledWith(options);
  expect(perTestFile).not.toHaveBeenCalled();

  const merged = { result: [{ url: 'file:///src/a.ts' }] };
  expect(await provider.convertCoverage(merged, 'node', 'ssr')).toBe('the map of the thresholds');
  expect(report.coverageReport.add).toHaveBeenCalledExactlyOnceWith([
    { url: 'file:///src/a.ts', source: 'const a = 1;' },
  ]);
  expect(convert).toHaveBeenCalledExactlyOnceWith({ result: [{ url: 'file:///src/a.ts' }] }, 'node', 'ssr');
});
