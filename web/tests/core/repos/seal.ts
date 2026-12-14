// Test helper of the repository overview: a pull request body sealed by the browser as the runner seals it
// (`agent_runner.crypto.repos.seal_pull`), for the tests of the data layer and the pages.
import * as aead from '../../../src/core/crypto/aead';
import * as repos from '../../../src/core/crypto/repos';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { utf8 } from '../../../src/core/encoding/bytes';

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
