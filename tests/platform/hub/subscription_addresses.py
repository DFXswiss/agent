"""The addresses the hub tests' subscriptions carry (ADR-1892 section 6e): the hub stores no subscription without the
sealed address of its account and names none in an organization that holds no address of it.

Hundreds of tests write a subscription as a mere scene, in a statement of their own or through a route. They get the
addresses every real writer sends from here:

- `FIXTURES`: triggers in the test database of a hub (`hub_config`) that complete a row a test inserts itself - the
  owner's address of the record, and an address for each organization a use, the ownership or a use figure names.
- `addressed`: the test client completes the body of a subscription write that names none.

A test of the rule itself takes both away: `without_fixtures` and `extensions={"addressed": False}`; its records are
written by the routes alone."""

from __future__ import annotations

import re
from typing import Any

import psycopg

SEALED = "A" * 496
"""A sealed address in form; the hub reads none."""
KINDS = ("claude_subscription", "openai_subscription")
FIXTURES = """
CREATE FUNCTION hub.fixture_address() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.kind IN ('claude_subscription', 'openai_subscription') AND NEW.address IS NULL AND NOT NEW.address_legacy THEN
    NEW.address := repeat('A', 496);
    NEW.address_epoch := NEW.epoch;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER a_fixture_address BEFORE INSERT ON hub.credential
  FOR EACH ROW EXECUTE FUNCTION hub.fixture_address();
CREATE FUNCTION hub.fixture_shown() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
  IF TG_TABLE_NAME = 'credential' THEN
    INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)
      SELECT n.id, n.owner_id, 1, n.address, 'written', n.owner_id, n.updated_at FROM new_rows n
      WHERE n.owner_kind = 'org' AND n.address = repeat('A', 496);
  ELSIF TG_TABLE_NAME = 'subscription_use' THEN
    INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)
      SELECT n.credential_id, o.id, 1, repeat('A', 496), 'written', n.owner_id, n.set_at FROM new_rows n
      JOIN hub.org o ON n.pool OR n.orgs ? o.id::text WHERE NOT EXISTS (SELECT 1 FROM hub.subscription_address_head h
      WHERE h.record_id = n.credential_id AND h.org_id = o.id);
  ELSE
    INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)
      SELECT DISTINCT n.credential_id, n.org_id, 1, repeat('A', 496), 'written', n.owner_id, '2026-01-01Z'::timestamptz
      FROM new_rows n WHERE NOT EXISTS (SELECT 1 FROM hub.subscription_address_head h
      WHERE h.record_id = n.credential_id AND h.org_id = n.org_id);
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER fixture_shown AFTER INSERT ON hub.credential REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fixture_shown();
CREATE TRIGGER fixture_shown AFTER INSERT ON hub.subscription_use REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fixture_shown();
CREATE TRIGGER fixture_shown_again AFTER UPDATE ON hub.subscription_use REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fixture_shown();
CREATE TRIGGER fixture_shown AFTER INSERT ON hub.subscription_usage REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fixture_shown();
"""
REMOVE = "DROP FUNCTION hub.fixture_address() CASCADE; DROP FUNCTION hub.fixture_shown() CASCADE;"
_ID = r"([0-9a-f-]{36})"
_OWN = re.compile(rf"/v1/me/credentials/({'|'.join(KINDS)})")
_BROWSER = re.compile(rf"/v1/subscriptions/{_ID}")
_DEVICE = re.compile(rf"/v1/device/subscriptions/{_ID}")
_DEVICE_OWN = re.compile(rf"/v1/device/credentials/{_ID}/({'|'.join(KINDS)})")
_ITEM = re.compile(rf"/v1/orgs/{_ID}/subscription-transfers/{_ID}/items/{_ID}")


def without_fixtures(connection: psycopg.Connection[Any]) -> None:
    """Take the triggers away (module docstring); `connection` as the owner or the superuser."""
    connection.execute(REMOVE)


def legacy(owner: psycopg.Connection[Any], record: object) -> None:
    """The record as the migration left the ones of before: marked, without an address; `owner` owns the table."""
    with owner.transaction():
        owner.execute("ALTER TABLE hub.credential DISABLE TRIGGER credential_address")
        owner.execute(
            "UPDATE hub.credential SET address = NULL, address_epoch = NULL, address_legacy = true WHERE id = %s",
            (record,),
        )
        owner.execute("ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_address")


def own_address(epoch: int = 1) -> dict[str, Any]:
    """`address` of a write."""
    return {"epoch": epoch, "sealed": SEALED}


def org_address(org: object, epoch: int = 1) -> dict[str, Any]:
    """An entry of `addresses` of a write."""
    return {"org_id": str(org), "epoch": epoch, "sealed": SEALED}


def _wanted(url: str, body: dict[str, Any]) -> tuple[bool, list[str]] | None:
    """Whether a real client sends `address` with this write, and the organizations of its `addresses`; None: the write
    is no subscription's, or one that keeps the stored ones."""
    if _OWN.fullmatch(url):
        return True, []
    if _BROWSER.fullmatch(url):
        orgs = list((body.get("use") or {}).get("orgs", []))
        return body.get("expected_version") == 0, [*orgs, *([body["org_id"]] if body.get("org_id") else [])]
    device = _DEVICE.fullmatch(url) or _DEVICE_OWN.fullmatch(url)
    if device is not None and body.get("request_id"):
        return True, [str(body.get("owner_id") or device.group(1))]
    item = _ITEM.fullmatch(url)
    return None if item is None else (True, [item.group(1)])


def addressed(method: str, url: str, body: Any) -> Any:
    """`body` of a subscription write completed as every real client sends it (module docstring)."""
    if method != "PUT" or not isinstance(body, dict) or "address" in body or "addresses" in body:
        return body
    header = (body.get("record") or {}).get("header") if isinstance(body.get("record"), dict) else None
    found = _wanted(url, body) if isinstance(header, dict) and header.get("kind") in KINDS else None
    if found is None:
        return body
    named, orgs = found
    epoch = header.get("epoch") if isinstance(header, dict) else None
    own = {"address": own_address(epoch)} if named and isinstance(epoch, int) and epoch >= 1 else {}
    listed = {"addresses": [org_address(org) for org in dict.fromkeys(orgs)]} if orgs else {}
    return {**body, **own, **listed}
