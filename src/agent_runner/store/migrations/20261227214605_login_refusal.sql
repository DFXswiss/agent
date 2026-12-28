-- 20261227214605_login_refusal: What the usage endpoint's refusals mean for one version of a subscription login, by record ID (ADR-1882, "Built: the need of every login")
-- requires: 20261224224035_program_renewal
--
-- After a `401` of the usage endpoint a login is renewed once; only a `401` for the renewed version, or the provider's
-- refusal of the renewal, says that the login needs a person. `renewed_version` is the version such a renewal wrote or
-- will write: it is noted in the transaction that stores the pending renewal, so it holds however late the hub takes the
-- write and through a restart. `refused_version` is the version whose `401` settled, `refused_at` when: a later `403`
-- for the same version keeps its need, one for another version withdraws it, also after a restart. A row goes with the
-- next reading the endpoint answers with windows. It holds IDs, versions and a time, no token and no record.
CREATE TABLE runner.login_refusal (
    id uuid PRIMARY KEY,
    renewed_version integer CHECK (renewed_version > 0),
    refused_version integer CHECK (refused_version > 0),
    refused_at timestamptz,
    CHECK ((refused_version IS NULL) = (refused_at IS NULL))
);
