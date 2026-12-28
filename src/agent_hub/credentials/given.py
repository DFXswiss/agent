"""The addresses a write of a subscription record brings with it (ADR-1892 section 6e; 04-crypto.md section 4.4d).

A subscription record of either agent program is stored only with the e-mail address of its account: `address`, sealed
under the owner's credential key of the record's epoch (`hub.credential.address`), and `addresses`, the same address
sealed for the members of organizations (`agent_hub.subscriptions.addresses`). The hub reads neither.

- `OwnerAddressBody`, `SealedAddressBody`: their form in a request.
- `Given`: what one write brings, and whether the write needs `address` (`needed`: a login, an upload of the user's own
  record, a transfer; a new record needs it always). `Given.checked` refuses one for any other kind of record
  (`params_invalid`), one under another epoch than the record's, and a needed one that is missing (`refusal`).
- `refusal(pointer)`: the one refusal of a missing address, `400 request_invalid` with the reason `address_required`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.errors import HubError
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS

KINDS = SUBSCRIPTION_KINDS
"""The kinds of subscription records, which are stored only with their address (`hub.credential.kind`)."""
REASON = "address_required"
MAX_ADDRESSES = 50
"""The most organizations one write names an address for (the contracts' bound of the organizations of a use)."""
Epoch = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
Sealed = Annotated[str, Field(min_length=496, max_length=496, pattern="^[A-Za-z0-9_-]+$")]
"""A sealed address as base64url text; every one has the same length, so the length tells nothing of the address."""


class OwnerAddressBody(BaseModel):
    """`owner_subscription_address`: sealed under the owner's credential key of `epoch`."""

    model_config = ConfigDict(extra="forbid")
    epoch: Epoch
    sealed: Sealed


class SealedAddressBody(BaseModel):
    """`sealed_subscription_address`: sealed for the members of `org_id` under its scope key of `epoch`."""

    model_config = ConfigDict(extra="forbid")
    org_id: Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]
    epoch: Epoch
    sealed: Sealed


Addresses = Annotated[list[SealedAddressBody], Field(max_length=MAX_ADDRESSES)]


def refusal(pointer: str) -> HubError:
    """The refusal of a write that lacks an address (module docstring)."""
    return HubError("request_invalid", detail={"pointers": [pointer], "reason": REASON})


@dataclass(frozen=True)
class Given:
    """The addresses of one write (module docstring): `address` `(epoch, sealed)`, `addresses` `(organization, epoch,
    sealed)`."""

    address: tuple[int, str] | None = None
    addresses: tuple[tuple[str, int, str], ...] = ()
    needed: bool = False

    def checked(self, kind: str, epoch: object, *, new: bool) -> tuple[int | None, str | None]:
        """`address_epoch` and `address` to store with a version of a record of `kind` sealed under `epoch`; both None
        keep the stored ones."""
        if kind not in KINDS:
            if self.address is not None or self.addresses:
                raise HubError("params_invalid")
            return None, None
        if self.address is None:
            if new or self.needed:
                raise refusal("/address")
            return None, None
        if self.address[0] != epoch:
            raise HubError("request_invalid", detail={"pointers": ["/address/epoch"]})
        return self.address


NONE = Given()


def given(
    address: OwnerAddressBody | None, addresses: Sequence[SealedAddressBody] | None, *, needed: bool = False
) -> Given:
    """The addresses of a request's body."""
    return Given(
        None if address is None else (address.epoch, address.sealed),
        tuple((item.org_id, item.epoch, item.sealed) for item in addresses or ()),
        needed,
    )
