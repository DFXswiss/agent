// The sealed fields of the repository overview (ADR-1035 section 5): the browser opens what `agent_runner.crypto.repos`
// sealed (the values below are its output with fixed nonces, `tests/platform/runner/crypto/test_repos_seal.py`
// asserts the same), seals a watched name the runner opens, and refuses every text out of form.
import { describe, expect, it } from 'vitest';
import * as aead from '../../../src/core/crypto/aead';
import * as repos from '../../../src/core/crypto/repos';
import { Secret } from '../../../src/core/crypto/secret';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { utf8 } from '../../../src/core/encoding/bytes';
import { codeOf } from './helpers';

export const VECTOR = {
  wk: 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8',
  org: '11111111-1111-7111-8111-111111111111',
  wg: '22222222-2222-7222-8222-222222222222',
  watchId: '33333333-3333-7333-8333-333333333333',
  epoch: 3,
  watch: {
    repo: 'Example-Org/Example.Repo',
    sealed:
      'AAAAAAAAAAAAAAAAlW0i53hYBar99evL3bz3ynAFGnqaG5RX4jj2i6p9-BKf_sOtZMfZ9-HCJqKpdPeL3Lyl7Prs7dLV_lks24-W4oVZzhUTisfFIvq6D4a59pbWWRlk38Y0P6qOyGFTfGKMkjqkKIhcw0xJDAVwQvJ8BIpXWyqIrq11J0QLGtabrnFDjYs7JL24it7j7F2R9fjIOTxsEg_xsCutmD0W2SnUZvD3KA2uQ9muQF6FvIrFN2c',
  },
  pull: {
    body: {
      author: 'someone',
      base: 'develop',
      head: 'feature/grüezi',
      number: 42,
      repo: 'Example-Org/Example.Repo',
      title: 'Grüezi – a title with "quotes" and \\ backslash',
      updated_at: '2026-12-12T12:00:00Z',
    },
    tag: 'e3bPuu4YESfhbaO03-UxZ5P3fwoeHk7wr7U0nEA9lPw',
    sealed:
      'AQEBAQEBAQEBAQEBDmeViFj931603RlNzIV77eg0MBGC12mUxVgkpMUXxanqB14AWyEMdIIHIw-W78zAyjiUvwT6q1iZPDHYEPe7ZEmio0UALmZ_VTygsO8RDCHjAhj6VvLVI9-G31j_MNPoKjwsKLz2qrPisx4d4vyXoKgSudm_pWdFd4scJ4wLj_x-406m1W9BIhwzIV64LYWsDKZ7gLC9JgCwC-C6p9utBF-8-rUQ1DzX6SNVZbMZUpEovCMzTYMVK4wTYymAaaINlaEryKVHGv2nVbHe_Nr-Ac0tKuDkCBFY91HYgCHRi030lLY571DXgjzqRAmwDTmm4Ti2b2hYTMjwwEkQEjhOHUFMgf3N9VAEhyymOmVbsW0',
  },
} as const;

const workgroupKey = () => Secret.of(b64uDecode(VECTOR.wk));
const binding = { org: VECTOR.org, wg: VECTOR.wg, epoch: VECTOR.epoch, watchId: VECTOR.watchId };

/** A pull request body sealed by the browser as the runner seals it (for the tests of the data layer). */
export async function sealPull(
  keys: repos.RepoKeys,
  watchId: string,
  epoch: number,
  body: repos.PullBody,
): Promise<{ tag: string; sealed: string }> {
  const tag = await repos.pullTag(keys.tag, body.repo, body.number);
  const text = utf8(repos.pullBodyText(body));
  const padded = new Uint8Array(Math.ceil(text.length / repos.PULL_BLOCK) * repos.PULL_BLOCK);
  padded.set(text);
  return { tag, sealed: b64uEncode(await aead.sealBlob(keys.pull, padded, repos.pullAad(watchId, epoch, tag))) };
}

describe('repository overview sealing', () => {
  it('opens what the runner sealed', async () => {
    const keys = await repos.repoKeys(workgroupKey());
    expect(await repos.openWatch(keys.watch, binding, VECTOR.watch.sealed)).toBe(VECTOR.watch.repo);
    expect(await repos.pullTag(keys.tag, VECTOR.pull.body.repo, 42)).toBe(VECTOR.pull.tag);
    const body = await repos.openPull(keys, VECTOR.watchId, VECTOR.epoch, VECTOR.pull.tag, VECTOR.pull.sealed);
    expect(body).toEqual(VECTOR.pull.body);
  });

  it('seals a name the runner opens, bound to its entry', async () => {
    const keys = await repos.repoKeys(workgroupKey());
    const sealed = await repos.sealWatch(keys.watch, binding, 'a/b');
    expect(await repos.openWatch(keys.watch, binding, sealed)).toBe('a/b');
    expect(await codeOf(() => repos.openWatch(keys.watch, { ...binding, epoch: 4 }, sealed))).toBe('decrypt_failed');
    expect(await codeOf(() => repos.sealWatch(keys.watch, binding, 'no slash'))).toBe('header_invalid');
  });

  it('refuses keys, epochs and texts out of form', async () => {
    expect(await codeOf(() => repos.repoKeys(Secret.of(new Uint8Array(16))))).toBe('header_invalid');
    const keys = await repos.repoKeys(workgroupKey());
    expect(await codeOf(() => repos.openWatch(keys.watch, { ...binding, epoch: 0 }, VECTOR.watch.sealed))).toBe(
      'header_invalid',
    );
    const seal = async (text: string) => {
      const padded = new Uint8Array(repos.WATCH_BYTES);
      padded.set(utf8(text));
      return b64uEncode(await aead.sealBlob(keys.watch, padded, repos.watchAad(binding)));
    };
    for (const text of ['not json', '{"other":"a/b"}', '{"repo":"bad name"}', '{"repo": "a/b"}', '[1]']) {
      expect(await codeOf(async () => repos.openWatch(keys.watch, binding, await seal(text)))).toBe('header_invalid');
    }
  });

  it('refuses a pull request body out of form or of another tag', async () => {
    const keys = await repos.repoKeys(workgroupKey());
    const { watchId, epoch } = VECTOR;
    const other = await repos.pullTag(keys.tag, VECTOR.pull.body.repo, 43);
    expect(await codeOf(() => repos.openPull(keys, watchId, epoch, other, VECTOR.pull.sealed))).toBe('decrypt_failed');
    expect(await codeOf(() => repos.openPull(keys, watchId, epoch, VECTOR.pull.tag, 5))).toBe('header_invalid');
    expect(await codeOf(() => repos.openPull(keys, watchId, epoch, VECTOR.pull.tag, b64uEncode(new Uint8Array(128))))).toBe(
      'header_invalid',
    );
    const sealText = async (text: string, tag = VECTOR.pull.tag) => {
      const padded = new Uint8Array(repos.PULL_BLOCK);
      padded.set(utf8(text));
      return b64uEncode(await aead.sealBlob(keys.pull, padded, repos.pullAad(watchId, epoch, tag)));
    };
    const spaced = JSON.stringify(VECTOR.pull.body, null, 1);
    const moved = repos.pullBodyText({ ...VECTOR.pull.body, number: 43 });
    const bad = repos.pullBodyText({ ...VECTOR.pull.body, repo: 'bad name' });
    for (const text of ['[1]', '{"a":1}', 'not json', spaced, moved, bad]) {
      expect(await codeOf(async () => repos.openPull(keys, watchId, epoch, VECTOR.pull.tag, await sealText(text)))).toBe(
        'header_invalid',
      );
    }
    // a body whose bytes are no UTF-8
    const padded = new Uint8Array(repos.PULL_BLOCK);
    padded.set([0xff, 0xfe]);
    const raw = b64uEncode(await aead.sealBlob(keys.pull, padded, repos.pullAad(watchId, epoch, VECTOR.pull.tag)));
    expect(await codeOf(() => repos.openPull(keys, watchId, epoch, VECTOR.pull.tag, raw))).toBe('header_invalid');
  });

  it('seals a body the browser opens again (the test helper)', async () => {
    const keys = await repos.repoKeys(workgroupKey());
    const { tag, sealed } = await sealPull(keys, VECTOR.watchId, 1, VECTOR.pull.body);
    expect(await repos.openPull(keys, VECTOR.watchId, 1, tag, sealed)).toEqual(VECTOR.pull.body);
  });
});
