-- 20261210092540_row_history: what the hub deletes or overwrites is kept (rule E-66 of KONZEPT: the hub does not delete).
-- requires: 0106_production_logs
-- requires: 0108_outside_claims
--
-- The live tables keep their rows, columns, indexes and readers. A trigger of `hub.keep_row()` on each table of
-- `agent_hub.storage.history.HISTORY` copies a row into the append-only table `hub.row_history` before the hub loses
-- it: the whole old row (without its secrets) when it is deleted, and the old values of the changed watched columns
-- (never a secret) when an update changes one of them. The trigger fires for every writer - the hub code of this
-- release, the previous hub code during a rollout and the `ON DELETE CASCADE` children of a deleted row (each child's
-- own trigger) - so no code path has to remember it. No API and no reader reads `hub.row_history`: a removed passkey,
-- credential, agent or link stays unusable exactly as before.
--
-- `hub.keep_row()` runs with the owner's rights (SECURITY DEFINER, fixed search_path, as `hub.prune_terminal`): the
-- writer holds only SELECT on `hub.row_history`, so the hub code cannot write or forge a history row; only the trigger
-- writes one. The table is append-only like `hub.event` (`hub.refuse_change()` for UPDATE, DELETE and TRUNCATE, for
-- every role and also under `session_replication_role = replica`).
--
-- Arguments of `hub.keep_row()` (each a comma-separated list; `agent_hub.storage.history` documents them):
-- 0 the selection kinds, 1 their columns, 2 the key columns, 3 the excluded columns, 4 the watched columns (empty:
-- every column), 5 the digested columns (kept as `<column>_sha256`, the hex SHA-256 of the UTF-8 text). The selection
-- is read from the old row (the old values belong to its scope then). `credential` names a credential record's owner:
-- the live record's, else the one the record's own history row names. That row exists before the record's cascade
-- reaches its children, because the triggers of `hub.credential` run BEFORE the change (they return the row
-- unchanged, so the change itself is the same); `row_history_credential` finds it. A row that had no owner yet takes
-- the new row's (a confirmed pairing belongs to its new user). `agent` names a pairing's agent (its user, else the
-- session of an orchestrator pairing; live or its kept delete row), `invite` an invitation (its org; a platform
-- invitation: the hub). `hub` only where the trigger names it (a hub-wide table such as the community); a row
-- without any owner (an anonymous pairing, a login ceremony, a record the history does not know) is kept as `none`:
-- it belongs to no org, may carry a network address or another org's IDs, and goes into no export.
--
-- `hub.ui_health_daily` (anonymous daily counters, ADR-086 section 5) is no longer purged: the job is gone, and the
-- trigger `ui_health_daily_kept` turns a delete of the previous hub code into nothing.
--
-- Nothing else changes: no column, no index and no grant of a live table. The previous hub code runs on this schema
-- unchanged; its deletes and overwrites are kept by the same triggers.

CREATE TABLE hub.row_history (
  id         uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  table_name text        NOT NULL,
  op         text        NOT NULL CHECK (op IN ('update', 'delete')),
  row_key    jsonb       NOT NULL,
  old_values jsonb       NOT NULL,
  sel_kind   text        NOT NULL
    CHECK (sel_kind IN ('org', 'wg', 'user', 'device', 'task', 'session', 'hub', 'none')),
  sel_id     uuid        NULL,
  changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  xact       bigint      NOT NULL DEFAULT txid_current()
);
CREATE INDEX row_history_table ON hub.row_history (table_name, changed_at);
CREATE INDEX row_history_sel ON hub.row_history (sel_kind, sel_id);
CREATE INDEX row_history_credential ON hub.row_history ((row_key ->> 'id'))
  WHERE table_name = 'credential' AND op = 'delete';

CREATE TRIGGER row_history_no_change BEFORE UPDATE OR DELETE ON hub.row_history
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER row_history_no_truncate BEFORE TRUNCATE ON hub.row_history
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.row_history ENABLE ALWAYS TRIGGER row_history_no_change;
ALTER TABLE hub.row_history ENABLE ALWAYS TRIGGER row_history_no_truncate;

REVOKE ALL ON hub.row_history FROM PUBLIC;
GRANT SELECT ON hub.row_history TO {writer};

CREATE FUNCTION hub.keep_row() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  old_row  jsonb := to_jsonb(OLD);
  new_row  jsonb := CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW) END;
  kinds    text[] := string_to_array(TG_ARGV[0], ',');
  columns  text[] := string_to_array(TG_ARGV[1], ',');
  keys     text[] := string_to_array(TG_ARGV[2], ',');
  excluded text[] := string_to_array(TG_ARGV[3], ',');
  watched  text[] := string_to_array(TG_ARGV[4], ',');
  digested text[] := string_to_array(TG_ARGV[5], ',');
  kept     jsonb;
  kind     text;
  sel      uuid;
  col      text;
  base     jsonb;
  ref      text;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    SELECT COALESCE(jsonb_object_agg(o.key, o.value), '{{}}'::jsonb) INTO kept FROM jsonb_each(old_row) o
      WHERE o.value IS DISTINCT FROM new_row -> o.key AND (cardinality(watched) = 0 OR o.key = ANY (watched));
  ELSE
    kept := old_row;
  END IF;
  FOREACH col IN ARRAY digested LOOP
    IF kept ? col THEN
      kept := (kept - col)
        || jsonb_build_object(col || '_sha256', encode(sha256(convert_to(old_row ->> col, 'UTF8')), 'hex'));
    END IF;
  END LOOP;
  kept := kept - excluded;
  IF TG_OP = 'UPDATE' AND kept = '{{}}'::jsonb THEN
    IF TG_WHEN = 'AFTER' THEN
      RETURN NULL;
    END IF;
    RETURN NEW;
  END IF;
  -- the scope of the old values: the old row's (an update may move the row to another scope); a row that had no
  -- owner yet takes the new row's (a confirmed pairing belongs to its new user)
  base := old_row;
  FOR pass IN 1 .. 2 LOOP
    FOR i IN 1 .. cardinality(kinds) LOOP
      kind := kinds[i];
      ref := NULLIF(base ->> columns[i], '');
      EXIT WHEN ref IS NOT NULL;
    END LOOP;
    EXIT WHEN ref IS NOT NULL OR new_row IS NULL OR kind = 'hub';
    base := new_row;
  END LOOP;
  IF left(kind, 1) = '=' THEN
    kind := base ->> substr(kind, 2);
    kind := CASE kind WHEN 'cred' THEN 'owner' WHEN 'platform' THEN 'hub' ELSE kind END;
  END IF;
  sel := CASE WHEN kind = 'invite' THEN NULL ELSE ref::uuid END;
  IF kind = 'credential' THEN
    -- the owner of a credential record: the live record, else the history row its own delete wrote before
    SELECT CASE c.owner_kind WHEN 'org' THEN 'org' ELSE 'user' END, c.owner_id INTO kind, sel
      FROM hub.credential c WHERE c.id = sel;
    IF NOT FOUND THEN
      SELECT h.sel_kind, h.sel_id INTO kind, sel FROM hub.row_history h
        WHERE h.table_name = 'credential' AND h.op = 'delete' AND h.row_key ->> 'id' = ref
        ORDER BY h.changed_at DESC LIMIT 1;
    END IF;
  ELSIF kind = 'owner' THEN
    kind := CASE WHEN EXISTS (SELECT 1 FROM hub.org o WHERE o.id = sel) THEN 'org' ELSE 'user' END;
  ELSIF kind = 'agent' THEN
    -- a pairing's agent: its user, else the session of an orchestrator pairing; live, else its kept delete row
    SELECT CASE WHEN a.user_id IS NULL THEN 'session' ELSE 'user' END, COALESCE(a.user_id, a.session_id)
      INTO kind, sel FROM hub.agent a WHERE a.id = sel;
    IF NOT FOUND THEN
      SELECT CASE WHEN h.old_values ->> 'user_id' IS NULL THEN 'session' ELSE 'user' END,
          COALESCE(h.old_values ->> 'user_id', h.old_values ->> 'session_id')::uuid
        INTO kind, sel FROM hub.row_history h
        WHERE h.table_name = 'agent' AND h.op = 'delete' AND h.row_key ->> 'id' = ref
        ORDER BY h.changed_at DESC LIMIT 1;
    END IF;
  ELSIF kind = 'invite' THEN
    -- an invitation: its org; a platform invitation belongs to the whole hub
    SELECT CASE WHEN i.org_id IS NULL THEN 'hub' ELSE 'org' END, i.org_id INTO kind, sel
      FROM hub.invite i WHERE i.id = ref;
  END IF;
  -- `hub` only where the trigger names it (a hub-wide table, a platform invitation); a row without any owner (an
  -- anonymous pairing, a login ceremony, a record the history does not know) is kept but goes into no export
  IF kind = 'hub' THEN
    sel := NULL;
  ELSIF sel IS NULL OR kind IS NULL THEN
    kind := 'none';
    sel := NULL;
  END IF;
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT TG_TABLE_NAME, lower(TG_OP), jsonb_object_agg(k, old_row -> k), kept, kind, sel FROM unnest(keys) AS k;
  IF TG_WHEN = 'AFTER' THEN
    RETURN NULL;
  ELSIF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.keep_row() FROM PUBLIC;

CREATE FUNCTION hub.keep_in_place() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.keep_in_place() FROM PUBLIC;
CREATE TRIGGER ui_health_daily_kept BEFORE DELETE ON hub.ui_health_daily
  FOR EACH ROW EXECUTE FUNCTION hub.keep_in_place();

-- The triggers of `agent_hub.storage.history.HISTORY`, by table.
CREATE TRIGGER agent_history AFTER UPDATE OR DELETE ON hub.agent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user,session', 'user_id,session_id', 'id', 'bundle_ct,user_ct,handover_ct,handover_sig,claim_hash,nonce', 'user_id,kem_pub,sig_pub,state,label_ct,claim_misses,source,source_net,created_at,expires_at,confirmed_at,claimed_at,revoked_at,replaces,remote,own_identity,held_identity,gen,cert,session_id,revoked_reason,device_id,device_sig', '');
CREATE TRIGGER agent_profile_history AFTER UPDATE OR DELETE ON hub.agent_profile
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'scope,scope_id,name', '', '', '');
CREATE TRIGGER browser_session_history AFTER UPDATE OR DELETE ON hub.browser_session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'key_id', '', '', '');
CREATE TRIGGER ceremony_history AFTER UPDATE OR DELETE ON hub.ceremony
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user,agent,invite', 'user_id,pairing_id,invite_id', 'id', 'challenge,hub_value', '', '');
CREATE TRIGGER charge_pending_history AFTER UPDATE OR DELETE ON hub.charge_pending
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'charge_id', '', '', '');
CREATE TRIGGER community_member_history AFTER UPDATE OR DELETE ON hub.community_member
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('hub', '', 'user_id', '', 'muted_at,muted_by', '');
CREATE TRIGGER community_moderator_history AFTER UPDATE OR DELETE ON hub.community_moderator
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('hub', '', 'user_id', '', '', '');
CREATE TRIGGER community_request_history AFTER UPDATE OR DELETE ON hub.community_request
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('hub', '', 'user_id', 'wrap,wrap_sig', '', '');
CREATE TRIGGER credential_history_rules BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind = 'personal_rules') EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', '', '', '');
CREATE TRIGGER credential_history BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind <> 'personal_rules') EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'ct', '', '');
CREATE TRIGGER credential_notice_history AFTER UPDATE OR DELETE ON hub.credential_notice
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'device_id,owner_id,kind', '', '', '');
CREATE TRIGGER device_history AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind <> 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,kem_pub,sig_pub,owner_org,state,certified_seq,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason', '');
CREATE TRIGGER device_history_platform AFTER UPDATE OR DELETE ON hub.device
  FOR EACH ROW
  WHEN (OLD.kind = 'platform') EXECUTE FUNCTION hub.keep_row('device', 'id', 'id', '', 'kind,owner_org,agent_version,os,arch,capacity,features,offline_since,name_hint,placement_paused_at,placement_paused_by,placement_pause_reason', '');
CREATE TRIGGER device_presence_history AFTER UPDATE ON hub.device_presence
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', 'hub_instance,connected_at,inbox_drained,disconnected_at', '');
CREATE TRIGGER device_vm_queue_history AFTER UPDATE OR DELETE ON hub.device_vm_queue
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', 'counts,entries', '');
CREATE TRIGGER dfx_issuer_history AFTER UPDATE OR DELETE ON hub.dfx_issuer
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', '', '');
CREATE TRIGGER dfx_key_history AFTER UPDATE OR DELETE ON hub.dfx_key
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'request_id', 'envelope', '', '');
CREATE TRIGGER dfx_key_cost_history AFTER UPDATE OR DELETE ON hub.dfx_key_cost
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'device_id,session_id', '', 'cost_micro_usd', '');
CREATE TRIGGER github_app_history AFTER UPDATE OR DELETE ON hub.github_app
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('credential', 'identity_id', 'identity_id', '', '', '');
CREATE TRIGGER github_default_history AFTER UPDATE OR DELETE ON hub.github_default
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('=scope', 'scope_id', 'scope,scope_id', '', '', '');
CREATE TRIGGER github_enablement_history AFTER UPDATE OR DELETE ON hub.github_enablement
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'identity_id,wg_id', '', '', '');
CREATE TRIGGER hosted_orchestrator_history AFTER UPDATE OR DELETE ON hub.hosted_orchestrator
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'user_id', '', '', '');
CREATE TRIGGER hosted_orchestrator_task_history AFTER UPDATE OR DELETE ON hub.hosted_orchestrator_task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', '', '');
CREATE TRIGGER identity_bundle_history AFTER UPDATE OR DELETE ON hub.identity_bundle
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id,slot', 'ct', '', '');
CREATE TRIGGER invite_history AFTER UPDATE OR DELETE ON hub.invite
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('=scope', 'org_id', 'id', 'package_ct', '', '');
CREATE TRIGGER key_wrap_history AFTER UPDATE OR DELETE ON hub.key_wrap
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('=scope', 'scope_id', 'scope,scope_id,epoch,recipient_id', 'wrap', '', '');
CREATE TRIGGER logs_release_history AFTER UPDATE OR DELETE ON hub.logs_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');
CREATE TRIGGER mailbox_use_history AFTER UPDATE OR DELETE ON hub.mailbox_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '');
CREATE TRIGGER notification_history AFTER UPDATE OR DELETE ON hub.notification
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org,user', 'org_id,recipient_id', 'id', '', '', '');
CREATE TRIGGER operator_quota_history AFTER UPDATE OR DELETE ON hub.operator_quota
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', 'snapshot', '');
CREATE TRIGGER operator_sample_history AFTER UPDATE OR DELETE ON hub.operator_sample
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id,label,bucket', '', '', '');
CREATE TRIGGER passkey_history AFTER UPDATE OR DELETE ON hub.passkey
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'credential_id', '', 'public_key,transports,prf_seen,removed_at', '');
CREATE TRIGGER personal_rules_use_history AFTER UPDATE OR DELETE ON hub.personal_rules_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '');
CREATE TRIGGER platform_cred_wrap_history AFTER UPDATE OR DELETE ON hub.platform_cred_wrap
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id,cred_epoch,platform_epoch', 'wrap', '', '');
CREATE TRIGGER pr_involvement_history AFTER UPDATE OR DELETE ON hub.pr_involvement
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');
CREATE TRIGGER pr_link_history AFTER UPDATE OR DELETE ON hub.pr_link
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');
CREATE TRIGGER pr_link_notice_history AFTER UPDATE OR DELETE ON hub.pr_link_notice
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');
CREATE TRIGGER pr_link_watch_history AFTER UPDATE OR DELETE ON hub.pr_link_watch
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', 'state,conflict_key,conflict_since,told_key,told_at,told_session_id', '');
CREATE TRIGGER principal_history AFTER UPDATE OR DELETE ON hub.principal
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('=kind', 'id', 'id', '', '', '');
CREATE TRIGGER prompt_withdrawal_history AFTER UPDATE OR DELETE ON hub.prompt_withdrawal
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'event_id', '', '', '');
CREATE TRIGGER push_subscription_history AFTER UPDATE OR DELETE ON hub.push_subscription
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'id', 'p256dh,auth', 'user_id,endpoint,service,lang', 'endpoint');
CREATE TRIGGER quota_limit_history AFTER UPDATE OR DELETE ON hub.quota_limit
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'owner_id', '', 'until,readable', '');
CREATE TRIGGER quota_snapshot_history AFTER UPDATE OR DELETE ON hub.quota_snapshot
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'owner_id,window', '', 'used_percent,resets_at,severity', '');
CREATE TRIGGER quota_unreadable_history AFTER UPDATE OR DELETE ON hub.quota_unreadable
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'owner_id', '', '', '');
CREATE TRIGGER scope_epoch_history AFTER UPDATE OR DELETE ON hub.scope_epoch
  FOR EACH ROW
  WHEN (OLD.scope = 'cred') EXECUTE FUNCTION hub.keep_row('owner', 'scope_id', 'scope,scope_id,epoch', '', '', '');
CREATE TRIGGER session_history AFTER UPDATE OR DELETE ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'id', 'id', '', 'device_id,vm_id,estimate_ms,placed_at,wait_until,wait_at,github_wait_until,github_wait_at,not_before,release_requested_at,release_closed_at,release_target,release_cut,release_event_id,release_outcome,release_need_mib,outside_claimed_at,outside_claim_position', '');
CREATE TRIGGER subscription_account_history AFTER UPDATE OR DELETE ON hub.subscription_account
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', 'account_ref,source', '');
CREATE TRIGGER subscription_need_history AFTER UPDATE OR DELETE ON hub.subscription_need
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', 'cause,blocker,device_id', '');
CREATE TRIGGER subscription_quota_history AFTER UPDATE OR DELETE ON hub.subscription_quota
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', 'windows,unreadable', '');
CREATE TRIGGER subscription_sample_history AFTER UPDATE OR DELETE ON hub.subscription_sample
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id,bucket', '', '', '');
CREATE TRIGGER subscription_usage_history AFTER UPDATE OR DELETE ON hub.subscription_usage
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id,slot,user_id,session_id', '', 'owner_id,org_id', '');
CREATE TRIGGER subscription_use_history AFTER UPDATE OR DELETE ON hub.subscription_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'credential_id', '', '', '');
CREATE TRIGGER task_history AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'moved_at,move_after_turn', '');
CREATE TRIGGER task_link_history AFTER UPDATE OR DELETE ON hub.task_link
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER task_mode_history AFTER UPDATE OR DELETE ON hub.task_mode
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id,mode', '', 'reason,driver_state', '');
CREATE TRIGGER usage_counter_history AFTER UPDATE OR DELETE ON hub.usage_counter
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'session_id', '', 'cost_basis,last_provider,context_window_tokens,context_used_tokens', '');
CREATE TRIGGER user_identity_history AFTER UPDATE OR DELETE ON hub.user_identity
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', '', '');
CREATE TRIGGER user_settings_history AFTER UPDATE OR DELETE ON hub.user_settings
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', '', '');
CREATE TRIGGER vm_history AFTER UPDATE OR DELETE ON hub.vm
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg,device', 'wg_id,device_id', 'id', '', '', '');
CREATE TRIGGER wg_placement_history AFTER UPDATE OR DELETE ON hub.wg_placement
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');
CREATE TRIGGER wg_vm_policy_history AFTER UPDATE OR DELETE ON hub.wg_vm_policy
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');
