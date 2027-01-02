// Prints the places of the web client that turn a refused write into nothing (`scan.ts`), as JSON. The guard
// (`../swallowed.test.ts`) starts it as a program of its own: where the unit tests count their coverage, every statement
// of a test's process is counted too, also those of the TypeScript parser, and reading the whole client takes four times
// as long there.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { swallowed } from './scan.ts';

const SRC = join(import.meta.dirname, '../../../src');

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? files(full) : [full];
  });
}

const sources = files(SRC)
  .filter((path) => /\.tsx?$/.test(path))
  .map((path) => ({ path: relative(SRC, path), text: readFileSync(path, 'utf8') }));
process.stdout.write(JSON.stringify(swallowed(sources)));
