"""Platform guest agent inside each Lima VM; standard library only (docs/platform/spec/05-runner.md section 5).

`__version__` is derived from the guest's contract changes (`contract_version`, ADR-491).
"""

from agent_guest.contract_version import version as _version

__version__ = _version()
