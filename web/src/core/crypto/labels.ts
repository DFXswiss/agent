// The protocol prefix and the labels of 04-crypto.md section 3 (as bytes, without and with the prefix P).
import { concat, utf8 } from '../encoding/bytes';

/** `P = "agent.dfx.swiss/v1/"`: a protocol constant, not a deployment host name. */
export const PREFIX = 'agent.dfx.swiss/v1/';
export const P = utf8(PREFIX);

/** `P || label` as bytes; `label` may contain `\0`. */
export function label(text: string): Uint8Array<ArrayBuffer> {
  return concat(P, utf8(text));
}

export const PRF_INPUT_LABEL = 'agent.dfx.swiss/prf/v1';

// Info labels of the derivations (section 3), without the prefix P.
export const KEK = 'kek\0';
export const RECOVERY_KEK = 'recovery-kek';
export const RECOVERY_ID = 'recovery-id';
/** Browser only (KOR-22, ADR-055): the nonce that marks an unset recovery slot; hub and runner never see the label. */
export const RECOVERY_UNSET = 'recovery-unset\0';
export const INVITE_ID = 'invite-id';
export const INVITE_PACKAGE = 'invite-package';
export const INVITE_SIGN = 'invite-sign';
export const EVENT = 'event';
export const DEDUPE = 'dedupe';
export const CREDENTIAL = 'credential';
/** `k_vault` of a vault item record (04-crypto.md section 4.4a, ADR-904 S1a). */
export const VAULT_ITEM = 'vault-item';
export const RUNNER_STORAGE = 'runner-storage';
// The one account model (ADR-563): the keys of the password and passphrase slots and the session binding.
export const PASSWORD_KEK = 'password-kek\0';
export const PASSPHRASE_KEK = 'passphrase-kek\0';
export const SESSION_BIND = 'session-bind\0';

// Signature/AAD labels (section 3), without the prefix P.
export const LABEL_BUNDLE = 'bundle\0';
export const LABEL_WRAP = 'wrap\0';
export const LABEL_EVENT_SIG = 'event-sig\0';
export const LABEL_LOG = 'log\0';
export const LABEL_PLATFORM_LOG = 'platform-log\0';
export const LABEL_INVITE_PACKAGE = 'invite-package\0';
export const LABEL_CREDENTIAL_SIG = 'credential-sig\0';
export const LABEL_VAULT_SIG = 'vault-sig\0';
export const LABEL_REQUEST_WRAP = 'request-wrap\0';
export const LABEL_REQUEST_SIG = 'request-sig\0';
export const LABEL_DEDUPE = 'dedupe\0';
export const LABEL_RECOVERY_PROOF = 'recovery-proof\0';
export const LABEL_ENROLL = 'enroll\0';
export const LABEL_INVITE_REGISTER = 'invite-register\0';
export const LABEL_INVITE_LOOKUP = 'invite-lookup\0';
// Identity proof, account code and invited user ID (ADR-060).
export const LABEL_INVITE_IDENTITY = 'invite-identity\0';
export const LABEL_ACCOUNT_CODE = 'account-code\0';
export const LABEL_USER_ID = 'user-id\0';

// Delegated agent access (11-agent-access.md section 3), without the prefix P.
export const LABEL_AGENT_KEY = 'agent-key\0';
export const LABEL_AGENT_PAIR = 'agent-pair\0';
export const LABEL_AGENT_BUNDLE = 'agent-bundle\0';
export const LABEL_AGENT_BUNDLE_KEY = 'agent-bundle-key\0';
export const LABEL_AGENT_LABEL = 'agent-label\0';
export const LABEL_AGENT_CLAIM = 'agent-claim\0';
export const LABEL_AGENT_CLAIM_HASH = 'agent-claim-hash\0';
// Pairing from another computer (ADR-067, 11-agent-access.md section 3), without the prefix P.
export const LABEL_AGENT_CODE = 'agent-code\0';
export const LABEL_AGENT_HANDOVER = 'agent-handover\0';
export const LABEL_AGENT_RETURN = 'agent-return\0';
// An account of an agent alone (rule E-27, KOR-62, 11-agent-access.md section 3), without the prefix P.
export const LABEL_AGENT_ACCOUNT = 'agent-account\0';
export const LABEL_AGENT_RECOVER = 'agent-recover\0';
// The agent's own identity (ADR-082): the delegation certificate and the user anchor sealed to the agent.
export const LABEL_AGENT_CERT = 'agent-cert\0';
export const LABEL_AGENT_USER = 'agent-user\0';
export const LABEL_AGENT_ACT = 'agent-act\0';
export const LABEL_AGENT_FRESH = 'agent-fresh\0';
export const LABEL_ORCHESTRATOR_KEY = 'orchestrator-key\0';
export const LABEL_ORCHESTRATOR_HANDOVER = 'orchestrator-handover\0';
// The one account model (ADR-563, 04-crypto.md sections 4.16-4.18), without the prefix P.
export const LABEL_OPAQUE_CLIENT_IDENTITY = 'opaque-cid\0';
export const LABEL_OPAQUE_RECORD_ID = 'opaque-rid\0';
export const LABEL_OPAQUE_SERVER = 'opaque-server';
export const LABEL_ACCESS_KEY = 'access-key\0';
export const LABEL_BUNDLE_KEY = 'bundle-key\0';
export const LABEL_KEY_REGISTER = 'key-register\0';
export const LABEL_KEY_LOGIN = 'key-login\0';
export const LABEL_METHOD_ADD = 'method-add\0';
export const LABEL_METHOD_PROOF = 'method-proof\0';
