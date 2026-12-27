// The coverage provider of Vitest: vitest-monocart-coverage, but with the V8 data merged per source file before it
// reaches the report. The package keeps the raw data of every test file in memory until the last one is read, so its
// memory grows with the number of test files: at 707 of them the run ended with "JavaScript heap out of memory". The
// V8 provider below it already merges file by file for the thresholds; the report takes that same merged data.
// @ts-expect-error the package declares only its option types
import monocart from 'vitest-monocart-coverage';

interface Entry {
  url: string;
}

export interface Provider {
  readCoverageFiles(options: unknown): Promise<void>;
  convertCoverage(coverage: { result: Entry[] }, project: unknown, environment: string): Promise<unknown>;
  addSources(entries: Entry[], project: unknown, environment: string): Promise<void>;
  coverageReport: { add(entries: Entry[]): Promise<unknown> };
}

/** Gives the report of `provider` one entry per source file instead of one per source file and test file. */
export function mergedPerFile(provider: Provider): Provider {
  const v8 = Object.getPrototypeOf(Object.getPrototypeOf(provider)) as Provider;
  provider.readCoverageFiles = (options) => v8.readCoverageFiles.call(provider, options);
  provider.convertCoverage = async (coverage, project, environment) => {
    // copies: the report adds sources to its entries and rewrites their URLs
    const entries = coverage.result.map((entry) => ({ ...entry }));
    await provider.addSources(entries, project, environment);
    await provider.coverageReport.add(entries);
    return v8.convertCoverage.call(provider, coverage, project, environment);
  };
  return provider;
}

export default {
  getProvider: async (): Promise<Provider> => mergedPerFile((await monocart.getProvider()) as Provider),
};
