// The merge of a release through the approving person's own GitHub account (ADR-3726, ADR-1821 section 16): the request
// `github.person_act`, sealed to the platform's central executor with the release text, the approval's signature and the
// approval key's point, which the executor verifies itself before it merges exactly the text's head with a merge commit.
// It is never posted on its own: `releaseApproval.send` hands the envelope in with the approval. A release that was
// merged on GitHub needs none: nothing is written there.
import type { Envelope } from '../crypto/request';
import { b64uEncode } from '../encoding/b64u';
import { type Order, sealAct } from '../personacts/acts';
import { RequestError, type RequestsContext } from '../requests/client';
import type { Signed } from './releaseApproval';
import { RELEASE_REPOSITORY } from './releaseText';

/** The sealed merge of a signed approval, null for a rollout; `no_device` when no central executor is online. */
export async function sealRelease(context: RequestsContext, signed: Signed): Promise<Envelope | null> {
  if (signed.own?.act !== 'merge') return null;
  const { text, pull, head } = signed.proposal.request;
  const order: Order = {
    act: 'merge',
    repo: RELEASE_REPOSITORY,
    number: pull,
    base: 'main',
    head_sha: head,
    method: 'merge',
  };
  const approval = { text, signature: signed.signature, key: b64uEncode(signed.key.point) };
  const sealed = await sealAct(context, { wg: signed.wg }, order, { node: signed.own.node_id, approval });
  if (sealed === null) throw new RequestError('no_device');
  return sealed;
}
