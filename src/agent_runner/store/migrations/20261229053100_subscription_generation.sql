-- 20261229053100_subscription_generation: when the present generation of a subscription record began, by record ID (05-runner.md section 10.6)
-- requires: 0032_subscription_cache
--
-- A record removed and stored again under its ID begins at version 1 again. A version of the generation before may be
-- higher, so the versions alone cannot tell it: `began` is the signed time (`ts`) of the login that was taken in place
-- of a higher or the same version, and no version signed before it is taken again. One row serves both caches
-- (`runner.credential_cache` under the owner, `runner.subscription_cache` by the ID), so it holds whichever of them is
-- filled, emptied or written, and through a restart. NULL: the record was never stored again, and no time is compared.
--
-- `gone_version` and `gone_ts` name the latest signed login that left a cache: a record that comes back at a lower or
-- the same version and was signed later begins a generation as well.
-- `changed_at` is when the row was written last or a former version of the record was last served and refused: the row
-- goes 90 days later once neither cache holds the record (`credentials.cache.prune_generations`).
-- The signed times are texts in the one fixed form of the signed header, compared as they are. IDs, versions and times
-- only.
-- Additive: no row exists before, and a cached login gets its boundary with its next reset.
CREATE TABLE runner.subscription_generation (
    id uuid PRIMARY KEY,
    began text,
    gone_version integer CHECK (gone_version > 0),
    gone_ts text,
    changed_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((gone_version IS NULL) = (gone_ts IS NULL)),
    CHECK (began IS NOT NULL OR gone_ts IS NOT NULL)
);
