// The matchers of the platform E2E suite's GitHub request sequences (`e2e/platform/fixtures/routes.ts`): the expected
// routes at the double with and without the repository's fresh answer (E2E-21, E2E-09, E2E-32), and the calls at the
// live bridge against their wants (LIVE-02), with every branch of both.
import { describe, expect, it } from 'vitest';
import {
  type Call,
  escape,
  expectedRoutes,
  MAYBE_REPO_READ,
  mismatches,
  REPO_READ,
  want,
} from '../../../e2e/platform/fixtures/routes.ts';

const CHECKOUT = 'GET /repos/{owner}/{repo}/commits/{ref}';
const REF = 'GET /repos/{owner}/{repo}/git/ref/{ref}';
const CREATE = 'POST /repos/{owner}/{repo}/git/refs';
const EXPECTED = [REPO_READ, CHECKOUT, MAYBE_REPO_READ, REF, CREATE, MAYBE_REPO_READ, REF];

describe('expectedRoutes', () => {
  it('drops every later read of the repository while its answer is fresh', () => {
    const routes = [REPO_READ, CHECKOUT, REF, CREATE, REF];
    expect(expectedRoutes(routes, EXPECTED, true)).toEqual(routes);
  });

  it('refuses a later read of the repository while its answer is fresh', () => {
    const routes = [REPO_READ, CHECKOUT, REPO_READ, REF, CREATE, REF];
    expect(expectedRoutes(routes, EXPECTED, true)).not.toEqual(routes);
  });

  it('takes a read at the start of a later pre-check once the answer may have expired, or none', () => {
    const some = [REPO_READ, CHECKOUT, REF, CREATE, REPO_READ, REF];
    expect(expectedRoutes(some, EXPECTED, false)).toEqual(some);
    const all = [REPO_READ, CHECKOUT, REPO_READ, REF, CREATE, REPO_READ, REF];
    expect(expectedRoutes(all, EXPECTED, false)).toEqual(all);
    const none = [REPO_READ, CHECKOUT, REF, CREATE, REF];
    expect(expectedRoutes(none, EXPECTED, false)).toEqual(none);
  });

  it('refuses a second read at one place and a read at another place', () => {
    const twice = [REPO_READ, CHECKOUT, REPO_READ, REPO_READ, REF, CREATE, REF];
    expect(expectedRoutes(twice, EXPECTED, false)).not.toEqual(twice);
    const elsewhere = [REPO_READ, CHECKOUT, REF, REPO_READ, CREATE, REF];
    expect(expectedRoutes(elsewhere, EXPECTED, false)).not.toEqual(elsewhere);
  });

  it('keeps the checkout read, which no freshness drops', () => {
    expect(expectedRoutes([], EXPECTED, true)).toEqual([REPO_READ, CHECKOUT, REF, CREATE, REF]);
  });
});

const call = (method: string, path: string, status: number): Call => ({ method, path, status });

describe('mismatches', () => {
  const repo = want('GET', `^/repos/${escape('octo/hello.js')}$`, [200, 304]);
  const later = want('GET', `^/repos/${escape('octo/hello.js')}$`, [200, 304], 0);
  const pages = want('GET', '^/user/repos$', [200], 1, 2);
  const create = want('POST', '^/repos/octo/hello\\.js/git/refs$', [201]);

  it('finds nothing when the calls match in order', () => {
    const calls = [call('GET', '/repos/octo/hello.js', 200), call('POST', '/repos/octo/hello.js/git/refs', 201)];
    expect(mismatches(calls, [repo, later, create])).toEqual([]);
  });

  it('takes a call the want allows at most once, also as a 304', () => {
    const calls = [
      call('GET', '/repos/octo/hello.js', 200),
      call('GET', '/repos/octo/hello.js', 304),
      call('POST', '/repos/octo/hello.js/git/refs', 201),
    ];
    expect(mismatches(calls, [repo, later, create])).toEqual([]);
  });

  it('names a call with a status the want does not allow', () => {
    const calls = [call('GET', '/repos/octo/hello.js', 404), call('POST', '/repos/octo/hello.js/git/refs', 201)];
    expect(mismatches(calls, [repo, create])).toEqual(['call 1: status 404']);
  });

  it('names a missing call by its want and position', () => {
    expect(mismatches([call('POST', '/repos/octo/hello.js/git/refs', 201)], [repo, create])).toEqual([
      'want 1 (GET): missing at call 1',
    ]);
    expect(mismatches([call('GET', '/repos/octo/hello.js', 200)], [repo, create])).toEqual([
      'want 2 (POST): missing at call 2',
    ]);
  });

  it('matches neither another method nor another path', () => {
    expect(mismatches([call('POST', '/repos/octo/hello.js', 200)], [repo])).toEqual([
      'want 1 (GET): missing at call 1',
      'call 1 (POST): not expected',
    ]);
    expect(mismatches([call('GET', '/repos/octo/helloXjs', 200)], [repo])).toEqual([
      'want 1 (GET): missing at call 1',
      'call 1 (GET): not expected',
    ]);
  });

  it('takes at most `max` calls of one want and names the rest as not expected', () => {
    const page = call('GET', '/user/repos', 200);
    expect(mismatches([page, page], [pages])).toEqual([]);
    expect(mismatches([page, page, page], [pages])).toEqual(['call 3 (GET): not expected']);
  });

  it('compares paths without regard to case', () => {
    expect(mismatches([call('GET', '/repos/Octo/Hello.js', 304)], [repo])).toEqual([]);
  });
});
