"""Fail-closed configuration of the runner (docs/platform/spec/05-runner.md section 1.3, ADR-027 section 7).

Every setting is an environment variable `AGENT_RUNNER_<NAME>`, read once at start. A missing required or
invalid value raises `RunnerError("config_invalid", "<NAME>")`; the value itself is never echoed. The runner
supports macOS (R-3.6) and one more host: the central executor's own Linux aarch64 host, only with the explicit setting
`LOGIN_SANDBOX=container` (ADR-538 sections 1 and 2; `check_platform`). Any other platform raises
`RunnerError("unsupported_os")` before a variable is read.
"""

from __future__ import annotations

import ipaddress
import json
import os
import platform as host_platform
import re
import stat
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import urlsplit

from agent_runner import decisions, vm_size
from agent_runner.encoding import b64u_decode
from agent_runner.errors import RunnerError
from agent_runner.install.layout import Layout

PREFIX = "AGENT_RUNNER_"
SUPPORTED_PLATFORM = "darwin"
DEFAULT_HOME_RELATIVE = ".local/share/agent-runner"
DEFAULT_HOME = "~/" + DEFAULT_HOME_RELATIVE
DEFAULT_LOGIN_ARGV = ("claude", "setup-token")
DEFAULT_SUBSCRIPTION_LOGIN_ARGV = ("claude", "auth", "login", "--claudeai")
LOGIN_SANDBOXES = ("vm", "process", "container")
"""The full login of a further subscription (ADR-092 section 1); `--email <address>` is appended when known."""
CONTAINER_SANDBOX = "container"
"""`LOGIN_SANDBOX=container`: one container per login on the central executor's Linux host (`login.container`; ADR-538
section 2). It is the only setting that admits a Linux host, and only on aarch64 (`check_platform`); on macOS it is
refused."""
CONTAINER_PLATFORM = "linux"
CONTAINER_MACHINES = ("aarch64", "arm64")
"""`platform.machine()` of the Linux host a central executor may run on: aarch64 only."""
CONTAINER_HOST_REFUSED = (
    "GOLDEN_TEMPLATE",
    "WORKVM_TEMPLATE",
    "WORKVM_SLOTS_SELF",
    "MAC_MDM_COMMAND",
    "OPERATOR_SUBSCRIPTION_DIR",
    "OPERATOR_SUBSCRIPTION_ORGS",
    "OPERATOR_GITHUB_TOKEN_FILE",
    "OPERATOR_GITHUB_USERS",
    "OPERATOR_GITHUB_ORG",
    "OPENROUTER_KEY_FILE",
    "OPENROUTER_MANAGEMENT_KEY_FILE",
)
"""Settings a host with `LOGIN_SANDBOX=container` refuses (`config_invalid`): it runs no VM, no work VM and no dedicated
Mac, and holds no operator secret file (central-executor.md sections 1 and 2)."""
PRIVILEGED_GROUPS = frozenset(
    {"root", "sudo", "wheel", "admin", "docker", "lxd", "incus-admin", "libvirt", "disk", "shadow"}
)
"""Groups that give an account root or the system's Docker engine: the service account of the central executor's Linux
host is in none of them (`service` refuses to install it, `login.container.check_account` refuses Docker to it)."""
_CONTAINER_IMAGE_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
"""`LOGIN_CONTAINER_IMAGE`: the local image ID of the login container, `sha256:<64 hex>` (content-addressed: a name or
tag could be moved to other content)."""
DEFAULT_CLAUDE_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
DEFAULT_CLAUDE_OAUTH_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
"""Token endpoint and client ID the pinned Claude Code renews its login with (ADR-092 section 2)."""
# The direct path of the second agent program (owner decision of 2026-12-14, ADR-1027): fixed in the code, no device
# setting (REVIEW.md "A device decides nothing (E-76)"); a test points them at its doubles by patching the constant.
PROGRAM_API_UPSTREAM = "https://api.openai.com"
"""The base of the provider family `openai` for an API key, of the direct path and of the central relay
(`model.access.UPSTREAMS`, `relay.program_families.OWN_UPSTREAMS`); the program's Responses wire is
`<base>/v1/responses`."""
PROGRAM_SUBSCRIPTION_UPSTREAM = "https://chatgpt.com/backend-api/codex"
"""The base of the family `openai` for a subscription login: the pinned second program's `CHATGPT_CODEX_BASE_URL`
(openai/codex tag `rust-v0.166.0`, `codex-rs/model-provider-info/src/lib.rs` line 85, chosen for a ChatGPT login in
`to_api_provider`, lines 468-482); its Responses wire is `<base>/responses` (`codex-rs/codex-api/src/endpoint/
responses.rs` line 67)."""
PROGRAM_LOGIN_ARGV = (
    str(Layout().program_login()),
    "-c",
    'cli_auth_credentials_store="file"',
    "login",
    "--device-auth",
)
"""The device-code login of the second program (tag `rust-v0.166.0`: `codex-rs/cli/src/main.rs` line 544, flow
`codex-rs/login/src/device_code_auth.rs` lines 150-212): it prints the verification address and a one-time code and
stores its tokens in `$CODEX_HOME/auth.json` (forced to the file store, `codex-rs/config/src/types.rs` line 138). The
program is the pinned build the installation put on the host (`install.hosttools.ensure_program`, an absolute path:
never a program of the device's own `PATH`, and no setting); `agent-runner doctor` checks it (`program_login_cli`)."""
PROGRAM_TOKEN_URL = "https://auth.openai.com/oauth/token"
PROGRAM_OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
"""Token endpoint and client ID the pinned second program renews its login with (tag `rust-v0.166.0`:
`codex-rs/login/src/auth/manager.rs` lines 230 and 1794; the JSON grant of `codex-rs/login/src/oauth/client.rs` lines
97-112)."""
PROGRAM_VERSION = "0.166.0"
"""The pinned version of the second program (`images/versions.json` `codex`; a test keeps both equal): the version its
client names in its `User-Agent` (`quota.program_quota.user_agent`)."""
PROGRAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
"""The usage endpoint of the second program's subscription login, the one its pinned client reads the windows of the
login from (tag `rust-v0.166.0`): `GET <chatgpt base>/wham/usage` (`codex-rs/backend-client/src/client/
rate_limit_resets.rs` lines 69-80 and 124-129, path style of `/backend-api` bases `codex-rs/backend-client/src/
client.rs` lines 150-156), the base `https://chatgpt.com/backend-api/` (`codex-rs/model-provider/src/
chatgpt_base_url.rs` line 6), with the login's access token and `ChatGPT-Account-Id` (`client.rs` lines 294-313).
Fixed in the code, no device setting (`quota.program_quota`)."""
OPERATOR_GITHUB_ONE_USER = "OPERATOR_GITHUB_USERS:one_user_only"
"""The error name of an `OPERATOR_GITHUB_USERS` with more than one user (`doctor` and the daemon refuse it)."""
DeviceKind = Literal["org", "platform"]
RETIRED_NAMES = ("POOL_SIZE", "VM_DISK_GIB")
"""Former settings that are no longer read: a set one is accepted (no `config_invalid`, so an old `runner.env` or plist
still starts), listed in `Config.ignored` and reported once at the daemon's start. `VM_DISK_GIB`: the disk of every VM
is 15 GiB per core (`agent_runner.vm_size`, ADR-1085 D3), the golden's the disk of one package. `POOL_SIZE`: the warm
pools are the hub's decision (`pool`, ADR-820)."""
OPERATOR_ROOT_VALUES: Mapping[str, bool] = {"on": True, "off": False}
"""The explicit values of the former `GUEST_OPERATOR_ROOT` (`Config.moved_operator_root`)."""
MOVED_TO_HUB = (
    "VM_POOL_CPUS",
    "VM_CPUS",
    "VM_MEMORY_MIB",
    "SESSION_IDLE_SECONDS",
    "VM_IDLE_SECONDS",
    "WORKVM_IDLE_SECONDS",
    "WORKVM_KEEP_STOPPED_SECONDS",
    "BROWSER_IDLE_SECONDS",
    "MAC_IDLE_SECONDS",
    "MAC_LOST_SECONDS",
    "WORKVM_QUEUE_SECONDS",
    "MAC_QUEUE_SECONDS",
    "WORKVM_POOL_SIZE",
    "TEST_POOL_EMPTY",
    "WORKVM_MAX_CPUS",
    "WORKVM_MAX_SIZE",
    "CONTEXT_INTERVAL_SECONDS",
    "CONTEXT_WORKSPACE_MIB",
    "CONTEXT_TRANSCRIPT_MIB",
    "CONTEXT_WAIT_SECONDS",
    "LOG_MAX_MIB",
    "BROWSER_LIVE_MAX_KBPS",
    "BROWSER_SEARCH_URL",
    "GUEST_OPERATOR_ROOT",
)
"""Former settings whose value the hub decides now (ADR-820, rule E-76, work package WP-00): the device state's
`decisions` (`agent_runner.decisions`), served by the properties of `Config` of the same meaning. The runner never
reads them and holds no default for them: a set one changes nothing, is listed in `Config.moved` and named once at the
daemon's start (`runner.config_moved name=<NAME>`), like `REMOVED_CAPACITY_SETTINGS` - never `config_invalid`, because
the installation itself wrote some of them into every device's service environment (`GUEST_OPERATOR_ROOT` with
`service install --profile`), so a refusal would stop every daemon at the update. `environment` writes none of them."""

# Every name of section 1.3 plus VM_PREFIX (ADR-027 section 7). A variable with the prefix that is not listed is
# refused, so a typo never silently falls back to a default.
NAMES = (
    "HOME",
    "HUB_URL",
    "PLATFORM_ROOT_KEY",
    "MEMORY_RESERVE_MIB",
    "VM_LOAD_MAX_PERCENT",
    "VM_DISK_FREE_MIN_MIB",
    "TEXTFILE_DIR",
    "MODEL_CATALOG",
    "OPENROUTER_KEY_FILE",
    "GITHUB_CLIENT_ID",
    "GITHUB_OAUTH_CLIENT_ID",
    "GITHUB_APP_SLUG",
    "GITHUB_API_URL",
    "GITHUB_WEB_URL",
    "MODEL_UPSTREAM_ANTHROPIC",
    "MODEL_UPSTREAM_OPENROUTER",
    "ANTHROPIC_USAGE_URL",
    "LOGIN_ARGV",
    "SUBSCRIPTION_LOGIN_ARGV",
    "CLAUDE_TOKEN_URL",
    "CLAUDE_OAUTH_CLIENT_ID",
    "LOGIN_AUTOMATION",
    "LOGIN_SANDBOX",
    # The image of the login containers of `LOGIN_SANDBOX=container` (ADR-538 section 2)
    "LOGIN_CONTAINER_IMAGE",
    "APPROVAL_GATE",
    "GOLDEN_TEMPLATE",
    "TEST_MODE",
    "VM_PREFIX",
    "OPERATOR_SUBSCRIPTION_DIR",
    "OPERATOR_SUBSCRIPTION_ORGS",
    "OPERATOR_GITHUB_TOKEN_FILE",
    "OPERATOR_GITHUB_USERS",
    "OPERATOR_GITHUB_ORG",
    # Work VMs (docs/platform/spec/13-work-vm.md, ADR-059)
    "WORKVM_SLOTS_SELF",
    "CPU_LOAD_MAX_PERCENT",
    "WORKVM_SSH_PORT_BASE",
    "WORKVM_TEMPLATE",
    "CONTEXT_CACHE_MIB",
    # The central model relay of a central executor (ADR-538 section 3a)
    "RELAY_URL",
    "RELAY_LISTEN",
    # The address of a central executor's archive channel (ADR-538 section 4b point 3)
    "ARCHIVE_URL",
    # The archive channel's own TLS front (D-538-6, ADR-538 section 4c point 4)
    "ARCHIVE_LISTEN",
    "ARCHIVE_TLS",
    # The image builds of a central executor (ADR-538 section 4c)
    "CENTRAL_BUILDS",
    # The secrets socket of the executor's own device: the credentials of the external image rules (amendment of #1632)
    "BUILD_CREDENTIALS_SOCKET",
    # DFX model access on own hardware (ADR-081 section 7)
    "OPENROUTER_MANAGEMENT_KEY_FILE",
    "DFX_KEY_MAX_HEADROOM_USD",
    "DFX_KEY_MAX_PER_ORG",
    "DFX_KEY_MAX_KEYS",
    "DFX_KEY_MAX_USD_PER_DAY",
    # The store connections of the daemon (HOT-40)
    "STORE_CONNECTIONS",
    # Dedicated Macs (ADR-325; docs/platform/spec/17-dedicated-mac.md)
    "MAC_MDM_COMMAND",
    "MAC_OPERATORS",
)
REMOVED_CAPACITY_SETTINGS = frozenset(
    {
        "WORKVM_SLOTS",
        "WORKVM_MAX_PER_TASK",
        "WORKVM_MAX_PER_ORG",
        "WORKVM_MAX_PER_OWNER",
        "SESSIONS_PER_VM",
        "MAX_VMS",
        "WORKVM_DISK_QUOTA_GIB",
    }
)
"""Fixed capacity limits that no longer exist (the free resources decide, ADR-075 addendum 2): set in an older
`runner.env` they are ignored - no `config_invalid` - and named once in the log at the start (`Config.retired`). The
retired setting `POOL_SIZE` is in `RETIRED_NAMES`. `WORKVM_DISK_QUOTA_GIB` (owner order of 2026-12-19, #1855): the
device's whole usable disk is the hub's to allocate (rule E-76); no aggregate cap of the work VMs' disk stays on the
device, which keeps only the physical last check of the measured free disk (`WorkVms._disk_fits`)."""
# Required for the daemon (`run`, `service install`); commands that never talk to the hub load without them.
HUB_NAMES = frozenset({"HUB_URL", "PLATFORM_ROOT_KEY"})

VM_DISK_FREE_MIN_MIB_DEFAULT = 5120
"""The default of `VM_DISK_FREE_MIN_MIB` (ADR-539), the one source of it (`vm.room` takes it as well). The guest
reports its root file system's free blocks including the 5 % ext4 keeps for root (1 GiB of 20), so 5 GiB measured leave
the sessions about 4 GiB: room for the workspaces the sessions there and a new task write and for the scratch file of
a context export."""

# name: (default, minimum, maximum)
_INTEGERS: dict[str, tuple[int, int, int]] = {
    # a running workgroup VM takes one more session while its load per vCPU is at most this (`vm.room`)
    "VM_LOAD_MAX_PERCENT": (85, 10, 100),
    # ... and while its guest's root file system has at least this free (`vm.room`, ADR-539)
    "VM_DISK_FREE_MIN_MIB": (VM_DISK_FREE_MIN_MIB_DEFAULT, 256, 1_048_576),
    # the pinned SSH ports of the slot accounts: the base and the 250 above it (`firewall.MAX_SLOTS`)
    "WORKVM_SSH_PORT_BASE": (47200, 1024, 65_285),
    # KOR-33: the size cap of the local encrypted checkpoint cache, a bound of the device's own disk
    "CONTEXT_CACHE_MIB": (20_480, 0, 999_999_999),
    # live DFX keys one issuer creates per organization (ADR-081 section 7): a compromised hub cannot ask for more
    "DFX_KEY_MAX_PER_ORG": (50, 1, 100_000),
    # ... and in total, and the USD of room it grants all keys together per UTC day (ADR-081 section 7)
    "DFX_KEY_MAX_KEYS": (1000, 1, 1_000_000),
    "DFX_KEY_MAX_USD_PER_DAY": (500, 1, 1_000_000),
}
# name: (minimum, maximum) of a setting that is empty by default; empty = the rule of every device (05-runner.md 1.3)
_OPTIONAL_INTEGERS: dict[str, tuple[int, int]] = {
    # the host reserve: empty = the host's measured base need, 4 GiB; each VM adds its host share (`vm.capacity`)
    "MEMORY_RESERVE_MIB": (0, 4_194_304),
    # the device's one admission (`agent_runner.admission`): the share of the cores that may be busy; the rest is the
    # host's reserve that work VMs leave idle (above 100: none; measured by idle cores, Release 44) - a work VM waiting
    # in its queue is refused for it only while another start boots (`Demand.booting`); empty = about 1-2 cores stay
    # free (`vm.capacity.host_cpu_ratio`)
    "CPU_LOAD_MAX_PERCENT": (10, 400),
    # the store connections of the daemon (HOT-40): empty = one per daemon task plus the sessions' share, always within
    # the server's max_connections (`store.pool.open_store`)
    "STORE_CONNECTIONS": (8, 1000),
}
_URL_DEFAULTS = {
    "GITHUB_API_URL": "https://api.github.com",
    "GITHUB_WEB_URL": "https://github.com",
    "MODEL_UPSTREAM_ANTHROPIC": "https://api.anthropic.com",
    "MODEL_UPSTREAM_OPENROUTER": "https://openrouter.ai/api",
    "ANTHROPIC_USAGE_URL": "https://api.anthropic.com/api/oauth/usage",
    "CLAUDE_TOKEN_URL": DEFAULT_CLAUDE_TOKEN_URL,
}
_DIGITS_RE = re.compile(r"^[0-9]{1,9}$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_APP_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")
# Lima instance names start with a letter and use [A-Za-z0-9._-]; the prefix is lower case and ends the
# instance name's first segment, e.g. `wp-run01-`.
_VM_PREFIX_RE = re.compile(r"^(?:[a-z][a-z0-9-]{0,31})?$")
_LOOPBACK_NAMES = frozenset({"localhost"})
_ED25519_PUBLIC_LENGTH = 32
DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD = 5_000_000
_MICRO = 1_000_000
_MAX_DFX_KEY_HEADROOM_MICRO_USD = 10_000 * _MICRO
# a USD amount with at most six decimals (micro-USD precision), e.g. `5`, `2.5`, `0.000001`
_USD_RE = re.compile(r"^[0-9]{1,5}(?:\.[0-9]{1,6})?$")


@dataclass(frozen=True)
class Config:
    """The validated runner configuration. `None` means "not set" (or "packaged default" for files)."""

    home: Path
    hub_url: str | None
    platform_root_key: str | None
    memory_reserve_mib: int | None
    """The host reserve when set; None: the host's base need on every device (`vm.capacity.host_reserve_mib`)."""
    textfile_dir: Path | None
    model_catalog: Path | None
    openrouter_key_file: Path | None
    github_client_id: str | None
    github_api_url: str
    github_web_url: str
    model_upstream_anthropic: str
    model_upstream_openrouter: str
    anthropic_usage_url: str
    login_argv: tuple[str, ...]
    login_automation: bool
    # True when LOGIN_AUTOMATION was set explicitly (otherwise the default follows the device kind).
    login_automation_set: bool
    golden_template: Path | None
    test_mode: bool
    vm_prefix: str
    operator_subscription_dir: Path | None = None
    """Directory of the operator's subscription token files (platform devices only; KOR-23, ADR-052)."""
    relay_url: str | None = None
    """`RELAY_URL`: the base URL at which the guests reach this central executor's model relay (`https://…/relay/v1`,
    named in every grant it issues; ADR-538 section 3a). Unset: this installation runs no relay."""
    relay_listen: tuple[str, int] | None = None
    """`RELAY_LISTEN`: `host:port` the relay listens on behind the host's TLS front (ADR-538 section 3a)."""
    archive_url: str | None = None
    """`ARCHIVE_URL`: the `https` URL of this central executor's archive channel (ADR-538 section 4b point 3), which it
    reports to the hub (`agent_runner.central.channel`). Unset: it reports none."""
    archive_listen: tuple[str, int] | None = None
    """`ARCHIVE_LISTEN`: `host:port` the archive channel listens on with its own TLS front (D-538-6; ADR-538 section 4c
    point 4, `agent_runner.central.archive.Server`). Unset: the channel serves nothing."""
    archive_tls: Path | None = None
    """`ARCHIVE_TLS`: the directory with the certificate chain `cert.pem` and the private key `key.pem` of the archive
    channel's TLS front for the name of `ARCHIVE_URL` (`agent_runner.central.archive.tls_context`)."""
    central_builds: bool = False
    """`CENTRAL_BUILDS=on`: this central executor carries out the image builds the hub orders (ADR-538 section 4c,
    `agent_runner.central.buildrun`); it announces `central.builds` only while its archive channel is set up too."""
    build_credentials_socket: Path | None = None
    """`BUILD_CREDENTIALS_SOCKET`: the secrets socket of this central executor's own device, where an external image
    rule's credentials are read at each step (`agent_runner.central.credsocket`; DFX's per-device age and YubiKey
    mechanism of the operator's per-device secrets repository). Unset: every step of an external rule is refused
    (`credential_socket_unavailable`); its credentials never come from the central records."""
    operator_subscription_orgs: frozenset[str] = frozenset()
    """Organizations whose sessions may use the operator's subscriptions; only together with the directory."""
    operator_github_token_file: Path | None = None
    """The operator's GitHub token file (platform devices only; KOR-27, ADR-053)."""
    operator_github_users: frozenset[str] = frozenset()
    """Users whose `github.connect` uses the operator's token; only together with the file."""
    context_cache_mib: int = 20_480
    """Size cap of the local encrypted checkpoint cache `<home>/contexts/` (a bound of the device's own disk)."""
    vm_load_max_percent: int = 85
    """A running workgroup VM takes one more session while its load per vCPU is at most this (`vm.room`)."""
    vm_disk_free_min_mib: int = VM_DISK_FREE_MIN_MIB_DEFAULT
    """... and while its guest's root file system has at least this free; below it the VM takes no session and the
    alert `vm_disk_low` fires (`vm.room`, `metrics.vmdisk`, ADR-539)."""
    cpu_load_max_percent: int | None = None
    """The device's one admission: the share of the cores that may be busy, the rest is the reserve work VMs leave idle
    (`agent_runner.admission`, measured by idle cores) - a work VM waiting in its queue is refused for it only while
    another start boots (`admission.Demand.booting`); None: about 1-2 cores stay free
    (`vm.capacity.host_cpu_ratio`)."""
    store_connections: int | None = None
    """The daemon's store connections when set; None: one per daemon task plus the sessions' share (HOT-40)."""
    retired: tuple[str, ...] = ()
    """Names of `REMOVED_CAPACITY_SETTINGS` set in the environment: ignored, named once in the log at the start."""
    github_oauth_client_id: str | None = None
    """Public client ID of the OAuth App whose device flow "Connect GitHub" prefers (KOR-65, ADR-015 addendum)."""
    github_app_slug: str | None = None
    """URL name of the GitHub App (`https://github.com/apps/<slug>`), for the install link of a next step (KOR-65)."""
    operator_github_org: str | None = None
    """The organization that owns the operator's GitHub account (platform devices only, only together with the file;
    KOR-47, ADR-078 section 7): an admin's company `github.connect` for it answers with the operator's token."""
    openrouter_management_key_file: Path | None = None
    """The OpenRouter management key file of a DFX key issuer (platform devices only, 0600, never logged or sent;
    ADR-081 section 7). It can create, read, change and delete **every** key of the provider account (the platform key
    included), which is why it never leaves the issuing device; the issuer touches only keys named `dfx-...`."""
    dfx_key_max_headroom_micro_usd: int = DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD
    """The issuer's own cap of a key's headroom above its spend (`DFX_KEY_MAX_HEADROOM_USD`, default 5 USD), so a
    compromised hub cannot raise a limit beyond it (ADR-081 section 7)."""
    dfx_key_max_per_org: int = 50
    """Live keys the issuer keeps per organization at most (`DFX_KEY_MAX_PER_ORG`); further requests are refused."""
    dfx_key_max_keys: int = 1000
    """Keys the issuer holds in total at most, those being revoked included (`DFX_KEY_MAX_KEYS`); further requests are
    refused."""
    dfx_key_max_usd_per_day: int = 500
    """USD of room the issuer grants all its keys together per UTC day at most (`DFX_KEY_MAX_USD_PER_DAY`): new limits
    and raises beyond it wait for the next day (ADR-081 section 7)."""
    approval_gate: bool = False
    """`APPROVAL_GATE=on`: this device runs the approval gate (ADR-871) - only the one central executor of an
    environment, a platform device (refused on an organization's device)."""

    @property
    def pg_dir(self) -> Path:
        """Directory of the runner's own PostgreSQL cluster (section 1.4)."""
        return self.home / "pg"

    @property
    def log_dir(self) -> Path:
        return self.home / "log"

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"

    workvm_slots_self: bool = False
    workvm_ssh_port_base: int = 47200
    workvm_template: Path | None = None

    subscription_login_argv: tuple[str, ...] = DEFAULT_SUBSCRIPTION_LOGIN_ARGV
    """The full login of a further subscription (ADR-092 section 1)."""
    claude_token_url: str = DEFAULT_CLAUDE_TOKEN_URL
    """The token endpoint the measuring device renews further subscriptions at (ADR-092 section 2)."""
    claude_oauth_client_id: str = DEFAULT_CLAUDE_OAUTH_CLIENT_ID
    """The client ID of that renewal (the pinned Claude Code's)."""
    mac_mdm_command: Path | None = None
    """The operator's MDM connector, the platform's MDM adapter `mac.mdm.CommandMdm` (ADR-325 section 6a)."""
    mac_operators: frozenset[str] = frozenset()
    """Users who may ask this device for a DFU restore of a box (device request `mac.restore`, ADR-325 section 6b)."""
    login_sandbox: str = "vm"
    """`LOGIN_SANDBOX`: where the mailbox automation drives its browser (ADR-100 section 3): `vm` - a login VM per
    login (the work VMs), `process` - a Chromium process of the device per login (devices without work VMs, the
    hermetic end-to-end topology), `container` - one container per login on the central executor's Linux aarch64 host
    (`login.container`, ADR-538 section 2)."""
    login_container_image: str | None = None
    """`LOGIN_CONTAINER_IMAGE`: the local image ID (`sha256:<64 hex>`) of the login containers; required with
    `LOGIN_SANDBOX=container` and refused without it."""
    ignored: tuple[str, ...] = ()
    """Retired settings (`RETIRED_NAMES`) that were set anyway; their values are not read."""
    moved: tuple[str, ...] = ()
    """Former settings the hub decides now (`MOVED_TO_HUB`) that were set anyway; their values are not read."""
    moved_operator_root: bool | None = None
    """The former explicit `GUEST_OPERATOR_ROOT`: True for `on`, False for `off`, None when it was not set (or held
    another value). It decides nothing on the device, it is only reported once (`runner.alert guest_operator_root_on`
    or `guest_operator_root_off`), so the hub carries an explicit earlier choice over to its own decision once where it
    differs from the device kind's default (ADR-820, `agent_hub.device.decisions.carry_operator_root`)."""
    vm_class: str = vm_size.DEFAULT_CLASS
    """The class of this device as the hub last named it (`vm.device_class`, the file `VM_CLASS_FILE` in the home, read
    at the start; `M6` before the hub named one): the RAM and disk per core of every VM the runner creates
    (`agent_runner.vm_size`). No setting: the hub keeps it (owner decision of 2026-12-14, rule E-76)."""

    # The former settings of MOVED_TO_HUB: the hub's decisions of the last verified device state (ADR-820, WP-00;
    # `agent_runner.decisions`). Each raises `DecisionMissing` (`decision_missing <field>`) while the hub named none;
    # the runner holds no default of its own.

    @property
    def vm_pool_cpus(self) -> int:
        """The cores of the session-VM warm pool and of the golden image (`vm_size.cpus`)."""
        return int(decisions.require("vm_size.cpus"))

    @property
    def vm_pool_memory_mib(self) -> int:
        """The RAM of that size in the device's class, as the hub names it (`vm_size.memory_mib`)."""
        return int(decisions.require("vm_size.memory_mib"))

    @property
    def vm_disk_gib(self) -> int:
        """The disk of that size in the device's class, as the hub names it (`vm_size.disk_gib`, ADR-1085 D3)."""
        return int(decisions.require("vm_size.disk_gib"))

    @property
    def pool_size(self) -> int:
        """The ready session VMs of the warm pool (`pool.session`; the hub's `warm_pool` decides whether there are any,
        ADR-1824)."""
        return int(decisions.require("pool.session"))

    @property
    def workvm_pool_size(self) -> int:
        """The ready work VMs of the warm pool (`pool.workvm`)."""
        return int(decisions.require("pool.workvm"))

    @property
    def session_idle_seconds(self) -> int:
        """An idle main session is suspended after this (`idle.session_s`)."""
        return int(decisions.require("idle.session_s"))

    @property
    def vm_idle_seconds(self) -> int:
        """An idle workgroup VM is stopped after this (`idle.vm_s`)."""
        return int(decisions.require("idle.vm_s"))

    @property
    def workvm_idle_seconds(self) -> int:
        """An idle work VM is stopped after this (`idle.workvm_s`, ADR-059 addendum 4)."""
        return int(decisions.require("idle.workvm_s"))

    @property
    def workvm_keep_stopped_seconds(self) -> int:
        """A stopped work VM is deleted after this (`idle.workvm_keep_stopped_s`)."""
        return int(decisions.require("idle.workvm_keep_stopped_s"))

    @property
    def browser_idle_seconds(self) -> int:
        """Idle teardown of a platform browser session without its own `idle_seconds` (`idle.browser_s`, ADR-085)."""
        return int(decisions.require("idle.browser_s"))

    @property
    def mac_idle_seconds(self) -> int:
        """A dedicated Mac without a call and without a running job this long is released (`idle.mac_s`, ADR-325)."""
        return int(decisions.require("idle.mac_s"))

    @property
    def mac_lost_seconds(self) -> int:
        """A dedicated Mac whose box does not answer this long is released `failed` (`idle.mac_lost_s`)."""
        return int(decisions.require("idle.mac_lost_s"))

    @property
    def workvm_queue_seconds(self) -> int:
        """How long a `workvm.request` waits for room (`queue.workvm_s`)."""
        return int(decisions.require("queue.workvm_s"))

    @property
    def mac_queue_seconds(self) -> int:
        """How long a `mac.request` waits for a free box (`queue.mac_s`, ADR-325 section 2)."""
        return int(decisions.require("queue.mac_s"))

    @property
    def workvm_max_cpus(self) -> int:
        """The cores of the largest work VM of the device (`workvm.max_size`)."""
        return int(decisions.require("workvm.max_size"))

    @property
    def workvm_run_limit(self) -> int | None:
        """The cores a limit gives the test VM of a `test.run`: `workvm.max_size` only where a person set it for this
        one device (`workvm.max_size_by_person`), None (no limit but the hardware, `service.run_max_cpus`) where it is
        a default (ADR-2054 as corrected on 2026-12-24). An older hub names no such word: the limit holds as before."""
        if (decisions.current() or {}).get("workvm.max_size_by_person") is False:
            return None
        return self.workvm_max_cpus

    @property
    def context_interval_seconds(self) -> int:
        """Checkpoint interval of a working main session (`context.interval_s`, KOR-33, ADR-072 section 4)."""
        return int(decisions.require("context.interval_s"))

    @property
    def context_workspace_mib(self) -> int:
        """The bound of an older guest's workspace export (`context.workspace_mib`, ADR-072 addendum 2026-12-12)."""
        return int(decisions.require("context.workspace_mib"))

    @property
    def context_transcript_mib(self) -> int:
        """A transcript above this size cannot be checkpointed (`context.transcript_mib`)."""
        return int(decisions.require("context.transcript_mib"))

    @property
    def context_wait_seconds(self) -> int:
        """How long a restore waits for the final checkpoint of the session it continues (`context.wait_s`)."""
        return int(decisions.require("context.wait_s"))

    @property
    def log_max_mib(self) -> int:
        """The bound of the host mirror of one test run's output (`log_max_mib`, KOR-43)."""
        return int(decisions.require("log_max_mib"))

    @property
    def browser_live_max_kbps(self) -> int:
        """Cap of the live picture's bandwidth in kbit/s (`browser.live_max_kbps`, ADR-085 section 6)."""
        return int(decisions.require("browser.live_max_kbps"))

    @property
    def browser_search_url(self) -> str:
        """URL template with `{q}` that `browser_navigate {query}` opens; empty = automated search is off
        (`browser.search_url`, F9)."""
        return str(decisions.require("browser.search_url"))

    @property
    def guest_operator_root(self) -> bool:
        """The runner account gets root in the guest VMs of this device (`guest_operator_root`; ADR-465 section 6 and
        its addendum, 05-runner.md section 3.1); the guest falls back to the restricted rule for anything but `on`."""
        return bool(decisions.require("guest_operator_root"))

    @property
    def contexts_dir(self) -> Path:
        """The encrypted checkpoint cache (KOR-33)."""
        return self.home / "contexts"

    @property
    def container_host(self) -> bool:
        """The central executor's Linux host (`LOGIN_SANDBOX=container`): it provides no VM of any kind - no session,
        work, login, CI or pool VM and no dedicated Mac - and reports no VM capacity, whatever the hub or a central
        certificate says (ADR-538 sections 1 and 2)."""
        return self.login_sandbox == CONTAINER_SANDBOX


def check_platform(platform: str, env: Mapping[str, str] | None = None, machine: str | None = None) -> None:
    """Refuse every host except macOS (R-3.6) and the central executor's Linux aarch64 host, which only the explicit
    setting `LOGIN_SANDBOX=container` admits (`env`; `machine` is `platform.machine()`)."""
    if platform == SUPPORTED_PLATFORM:
        return
    sandbox = (env or {}).get(PREFIX + "LOGIN_SANDBOX", "")
    found = (host_platform.machine() if machine is None else machine).lower()
    if platform == CONTAINER_PLATFORM and sandbox == CONTAINER_SANDBOX and found in CONTAINER_MACHINES:
        return
    raise RunnerError("unsupported_os")


def load_config(
    env: Mapping[str, str],
    *,
    platform: str,
    device_kind: DeviceKind | None = None,
    require: frozenset[str] = HUB_NAMES,
    expand_user: Callable[[str], str] = os.path.expanduser,
    machine: str | None = None,
) -> Config:
    """Validate `AGENT_RUNNER_*` from `env`.

    `device_kind` is the kind recorded in the device identity (None before enrollment); it selects the
    `LOGIN_AUTOMATION` default (`on` only for `platform`) and refuses `OPENROUTER_KEY_FILE` and
    `OPENROUTER_MANAGEMENT_KEY_FILE` on org devices. `require` names the variables that must be set (default: the hub
    settings needed by the daemon). `machine` is `platform.machine()` of the host (tests name it). The settings of
    `MOVED_TO_HUB` are not read: the hub decides them (`agent_runner.decisions`).
    """
    check_platform(platform, env, machine)
    for key in sorted(env):
        known = (*NAMES, *RETIRED_NAMES, *REMOVED_CAPACITY_SETTINGS, *MOVED_TO_HUB)
        if key.startswith(PREFIX) and key[len(PREFIX) :] not in known:
            raise RunnerError("config_invalid", key[len(PREFIX) :])
    retired = tuple(sorted(name for name in REMOVED_CAPACITY_SETTINGS if PREFIX + name in env))
    ignored = tuple(name for name in RETIRED_NAMES if PREFIX + name in env)
    moved = tuple(name for name in MOVED_TO_HUB if PREFIX + name in env)

    def raw(name: str) -> str:
        return env.get(PREFIX + name, "")

    # first of all: the container sandbox refuses the VM and operator settings before any of them is read
    sandbox = raw("LOGIN_SANDBOX") or "vm"
    if sandbox not in LOGIN_SANDBOXES or (sandbox == CONTAINER_SANDBOX and platform != CONTAINER_PLATFORM):
        raise RunnerError("config_invalid", "LOGIN_SANDBOX")
    container_image = _container_image(raw, sandbox)
    test_mode = _flag(raw("TEST_MODE"), "TEST_MODE")
    hub_url = _optional(raw("HUB_URL"), "HUB_URL", require, lambda v: _url(v, "HUB_URL", test_mode))
    root_key = _optional(raw("PLATFORM_ROOT_KEY"), "PLATFORM_ROOT_KEY", require, _root_key)
    integers = {name: _integer(raw(name), name, *limits) for name, limits in _INTEGERS.items()}
    chosen = {
        name: None if raw(name) == "" else _integer(raw(name), name, low, low, high)
        for name, (low, high) in _OPTIONAL_INTEGERS.items()
    }
    urls = {name: _url(raw(name) or default, name, test_mode) for name, default in _URL_DEFAULTS.items()}
    openrouter = _optional(raw("OPENROUTER_KEY_FILE"), "OPENROUTER_KEY_FILE", require, _key_file)
    if openrouter is not None and device_kind == "org":
        raise RunnerError("config_invalid", "OPENROUTER_KEY_FILE")
    management = _optional(
        raw("OPENROUTER_MANAGEMENT_KEY_FILE"),
        "OPENROUTER_MANAGEMENT_KEY_FILE",
        require,
        lambda v: _key_file(v, "OPENROUTER_MANAGEMENT_KEY_FILE"),
    )
    if management is not None and device_kind == "org":
        raise RunnerError("config_invalid", "OPENROUTER_MANAGEMENT_KEY_FILE")
    operator_dir, operator_orgs = _operator(raw, require, device_kind)
    github_file, github_users, github_org = _operator_github(raw, require, device_kind)
    automation_raw = raw("LOGIN_AUTOMATION") or ("on" if device_kind == "platform" else "off")
    if automation_raw not in ("on", "off"):
        raise RunnerError("config_invalid", "LOGIN_AUTOMATION")
    gate_raw = raw("APPROVAL_GATE") or "off"
    if gate_raw not in ("on", "off") or (gate_raw == "on" and device_kind == "org"):
        raise RunnerError("config_invalid", "APPROVAL_GATE")
    return Config(
        approval_gate=gate_raw == "on",
        home=_home(raw("HOME") or DEFAULT_HOME, expand_user),
        hub_url=hub_url,
        platform_root_key=root_key,
        memory_reserve_mib=chosen["MEMORY_RESERVE_MIB"],
        vm_load_max_percent=integers["VM_LOAD_MAX_PERCENT"],
        vm_disk_free_min_mib=integers["VM_DISK_FREE_MIN_MIB"],
        cpu_load_max_percent=chosen["CPU_LOAD_MAX_PERCENT"],
        store_connections=chosen["STORE_CONNECTIONS"],
        retired=retired,
        textfile_dir=_optional(raw("TEXTFILE_DIR"), "TEXTFILE_DIR", require, lambda v: _absolute(v, "TEXTFILE_DIR")),
        model_catalog=_optional(raw("MODEL_CATALOG"), "MODEL_CATALOG", require, lambda v: _file(v, "MODEL_CATALOG")),
        openrouter_key_file=openrouter,
        github_client_id=_optional(raw("GITHUB_CLIENT_ID"), "GITHUB_CLIENT_ID", require, _client_id),
        github_oauth_client_id=_optional(
            raw("GITHUB_OAUTH_CLIENT_ID"),
            "GITHUB_OAUTH_CLIENT_ID",
            require,
            lambda v: _client_id(v, "GITHUB_OAUTH_CLIENT_ID"),
        ),
        github_app_slug=_optional(raw("GITHUB_APP_SLUG"), "GITHUB_APP_SLUG", require, _app_slug),
        github_api_url=urls["GITHUB_API_URL"],
        github_web_url=urls["GITHUB_WEB_URL"],
        model_upstream_anthropic=urls["MODEL_UPSTREAM_ANTHROPIC"],
        model_upstream_openrouter=urls["MODEL_UPSTREAM_OPENROUTER"],
        anthropic_usage_url=urls["ANTHROPIC_USAGE_URL"],
        login_argv=_login_argv(raw("LOGIN_ARGV")),
        subscription_login_argv=_login_argv(
            raw("SUBSCRIPTION_LOGIN_ARGV"), "SUBSCRIPTION_LOGIN_ARGV", DEFAULT_SUBSCRIPTION_LOGIN_ARGV
        ),
        claude_token_url=urls["CLAUDE_TOKEN_URL"],
        claude_oauth_client_id=_client_id(
            raw("CLAUDE_OAUTH_CLIENT_ID") or DEFAULT_CLAUDE_OAUTH_CLIENT_ID, "CLAUDE_OAUTH_CLIENT_ID"
        ),
        login_automation=automation_raw == "on",
        login_automation_set=raw("LOGIN_AUTOMATION") != "",
        login_sandbox=sandbox,
        login_container_image=container_image,
        golden_template=_optional(
            raw("GOLDEN_TEMPLATE"), "GOLDEN_TEMPLATE", require, lambda v: _file(v, "GOLDEN_TEMPLATE")
        ),
        test_mode=test_mode,
        vm_prefix=_vm_prefix(raw("VM_PREFIX")),
        operator_subscription_dir=operator_dir,
        operator_subscription_orgs=operator_orgs,
        operator_github_token_file=github_file,
        operator_github_users=github_users,
        operator_github_org=github_org,
        openrouter_management_key_file=management,
        dfx_key_max_headroom_micro_usd=_usd_micro(raw("DFX_KEY_MAX_HEADROOM_USD"), "DFX_KEY_MAX_HEADROOM_USD"),
        dfx_key_max_per_org=integers["DFX_KEY_MAX_PER_ORG"],
        dfx_key_max_keys=integers["DFX_KEY_MAX_KEYS"],
        dfx_key_max_usd_per_day=integers["DFX_KEY_MAX_USD_PER_DAY"],
        **_workvm(raw, require, integers, test_mode),
        context_cache_mib=integers["CONTEXT_CACHE_MIB"],
        mac_mdm_command=_optional(
            raw("MAC_MDM_COMMAND"), "MAC_MDM_COMMAND", require, lambda v: _file(v, "MAC_MDM_COMMAND")
        ),
        mac_operators=_user_ids(raw("MAC_OPERATORS"), "MAC_OPERATORS"),
        ignored=ignored,
        moved=moved,
        moved_operator_root=OPERATOR_ROOT_VALUES.get(raw("GUEST_OPERATOR_ROOT")),
        **_relay(raw, device_kind, test_mode),
        archive_url=_archive_url(raw("ARCHIVE_URL"), device_kind),
        **_archive_channel(raw, device_kind),
        central_builds=_central_builds(raw, device_kind),
        build_credentials_socket=_credentials_socket(raw, device_kind),
    )


def _container_image(raw: Callable[[str], str], sandbox: str) -> str | None:
    """`LOGIN_CONTAINER_IMAGE` (ADR-538 section 2): required with `LOGIN_SANDBOX=container`, refused without it, the
    form of `_CONTAINER_IMAGE_RE`. With the container sandbox every setting of `CONTAINER_HOST_REFUSED` is refused as
    well: that host runs no VM and holds no operator secret file."""
    value = raw("LOGIN_CONTAINER_IMAGE")
    if sandbox != CONTAINER_SANDBOX:
        if value:
            raise RunnerError("config_invalid", "LOGIN_CONTAINER_IMAGE")
        return None
    for name in CONTAINER_HOST_REFUSED:
        if raw(name):
            raise RunnerError("config_invalid", name)
    if not _CONTAINER_IMAGE_RE.fullmatch(value):
        raise RunnerError("config_invalid", "LOGIN_CONTAINER_IMAGE")
    return value


ARCHIVE_URL_CHARS = 2048
"""The longest `ARCHIVE_URL` the hub takes in the outbox item `central_channel` (03-api.md section 6.1)."""


def _archive_url(value: str, device_kind: str | None) -> str | None:
    """`ARCHIVE_URL` (ADR-538 section 4b point 3): empty, or an `https` URL of printable ASCII of at most
    `ARCHIVE_URL_CHARS` characters - the form the hub takes, so no loopback `http` even in test mode -, never on a
    device of an organization (the central executor is a platform device)."""
    if not value:
        return None
    if device_kind == "org" or len(value) > ARCHIVE_URL_CHARS or not all("!" <= char <= "~" for char in value):
        raise RunnerError("config_invalid", "ARCHIVE_URL")
    return _url(value, "ARCHIVE_URL", False)


class _ArchiveSettings(TypedDict):
    archive_listen: tuple[str, int] | None
    archive_tls: Path | None


def _archive_channel(raw: Callable[[str], str], device_kind: str | None) -> _ArchiveSettings:
    """`ARCHIVE_LISTEN` and `ARCHIVE_TLS` (D-538-6): both or neither, only next to `ARCHIVE_URL`, never on a device of
    an organization; the listen address `host:port`, the TLS directory an absolute path. Whether its files are there
    and load is checked when the channel is asked for (`agent_runner.central.archive.tls_ready`): until then the
    executor announces no `central.builds`."""
    listen, tls = raw("ARCHIVE_LISTEN"), raw("ARCHIVE_TLS")
    if not listen and not tls:
        return {"archive_listen": None, "archive_tls": None}
    if not listen or not tls or not raw("ARCHIVE_URL") or device_kind == "org":
        raise RunnerError("config_invalid", "ARCHIVE_LISTEN")
    host, _, port = listen.rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise RunnerError("config_invalid", "ARCHIVE_LISTEN")
    return {"archive_listen": (host, int(port)), "archive_tls": _absolute(tls, "ARCHIVE_TLS")}


def _central_builds(raw: Callable[[str], str], device_kind: str | None) -> bool:
    """`CENTRAL_BUILDS`: `on` or unset, never on a device of an organization (the central executor is a platform
    device, ADR-538 section 4c)."""
    value = raw("CENTRAL_BUILDS")
    if value not in ("", "on") or (value == "on" and device_kind == "org"):
        raise RunnerError("config_invalid", "CENTRAL_BUILDS")
    return value == "on"


def _credentials_socket(raw: Callable[[str], str], device_kind: str | None) -> Path | None:
    """`BUILD_CREDENTIALS_SOCKET`: unset, or the absolute path of the secrets socket of this device, never on a device
    of an organization. Whether a socket is there, and its owner and mode, are checked at each read
    (`agent_runner.central.credsocket.read`): until then an external image rule is refused, never served otherwise."""
    value = raw("BUILD_CREDENTIALS_SOCKET")
    if not value:
        return None
    if device_kind == "org":
        raise RunnerError("config_invalid", "BUILD_CREDENTIALS_SOCKET")
    return _absolute(value, "BUILD_CREDENTIALS_SOCKET")


class _RelaySettings(TypedDict):
    relay_url: str | None
    relay_listen: tuple[str, int] | None


def _relay(raw: Callable[[str], str], device_kind: str | None, test_mode: bool) -> _RelaySettings:
    """`RELAY_URL` and `RELAY_LISTEN` (ADR-538 section 3a): both or neither, never on a device of an organization (the
    central executor is a platform device; before enrollment the kind is not known yet), the URL a base URL of the
    form `_url` accepts, the listen address `host:port`."""
    url, listen = raw("RELAY_URL"), raw("RELAY_LISTEN")
    if not url and not listen:
        return {"relay_url": None, "relay_listen": None}
    if not url or device_kind == "org":
        raise RunnerError("config_invalid", "RELAY_URL")
    host, _, port = listen.rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise RunnerError("config_invalid", "RELAY_LISTEN")
    return {"relay_url": _url(url, "RELAY_URL", test_mode).rstrip("/"), "relay_listen": (host, int(port))}


def with_class(config: Config, vm_class: str) -> Config:
    """`config` on a device of `vm_class` (the class the hub last named, `vm.device_class.read`): the RAM and disk per
    core of every VM the runner creates. The size of the session-VM pool is the hub's (`vm_size` of the decisions,
    ADR-820), never translated from a setting of the device's own."""
    return replace(config, vm_class=vm_class)


class _WorkVmSettings(TypedDict):
    workvm_slots_self: bool
    workvm_ssh_port_base: int
    workvm_template: Path | None


def _workvm(
    raw: Callable[[str], str], require: frozenset[str], integers: Mapping[str, int], test_mode: bool
) -> _WorkVmSettings:
    """The work VM settings of the device itself (spec 11 sections 6 and 7; its sizes, times and pool are the hub's
    decisions, ADR-820). `WORKVM_SLOTS_SELF` (every slot is the runner's own account, no host filter) exists only in
    `TEST_MODE`; egress goes through the device's own Cloudflare client (section 6.3), so there is no egress setting."""
    slots_self = _flag(raw("WORKVM_SLOTS_SELF"), "WORKVM_SLOTS_SELF")
    if slots_self and not test_mode:
        raise RunnerError("config_invalid", "WORKVM_SLOTS_SELF")
    template = _optional(raw("WORKVM_TEMPLATE"), "WORKVM_TEMPLATE", require, lambda v: _file(v, "WORKVM_TEMPLATE"))
    return {
        "workvm_slots_self": slots_self,
        "workvm_ssh_port_base": integers["WORKVM_SSH_PORT_BASE"],
        "workvm_template": template,
    }


def environment(config: Config) -> dict[str, str]:
    """The `AGENT_RUNNER_*` variables that reproduce `config` (used for the LaunchDaemon environment).

    Only settings that differ from their default are written, plus `HOME`. None of them is a secret: URLs, the
    platform root public key, paths, numbers and switches.
    """
    out = {PREFIX + "HOME": str(config.home)}
    optional_text: dict[str, str | Path | None] = {
        "HUB_URL": config.hub_url,
        "PLATFORM_ROOT_KEY": config.platform_root_key,
        "TEXTFILE_DIR": config.textfile_dir,
        "MODEL_CATALOG": config.model_catalog,
        "OPENROUTER_KEY_FILE": config.openrouter_key_file,
        "OPENROUTER_MANAGEMENT_KEY_FILE": config.openrouter_management_key_file,
        "DFX_KEY_MAX_HEADROOM_USD": (
            None
            if config.dfx_key_max_headroom_micro_usd == DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD
            else usd_text(config.dfx_key_max_headroom_micro_usd)
        ),
        "GITHUB_CLIENT_ID": config.github_client_id,
        "GITHUB_OAUTH_CLIENT_ID": config.github_oauth_client_id,
        "GITHUB_APP_SLUG": config.github_app_slug,
        "GOLDEN_TEMPLATE": config.golden_template,
        "VM_PREFIX": config.vm_prefix or None,
        "OPERATOR_SUBSCRIPTION_DIR": config.operator_subscription_dir,
        "OPERATOR_SUBSCRIPTION_ORGS": ",".join(sorted(config.operator_subscription_orgs)) or None,
        "OPERATOR_GITHUB_TOKEN_FILE": config.operator_github_token_file,
        "OPERATOR_GITHUB_USERS": ",".join(sorted(config.operator_github_users)) or None,
        "OPERATOR_GITHUB_ORG": config.operator_github_org,
        "WORKVM_TEMPLATE": config.workvm_template,
        "MAC_MDM_COMMAND": config.mac_mdm_command,
        "MAC_OPERATORS": ",".join(sorted(config.mac_operators)) or None,
        "LOGIN_SANDBOX": None if config.login_sandbox == "vm" else config.login_sandbox,
        "LOGIN_CONTAINER_IMAGE": config.login_container_image,
        "RELAY_URL": config.relay_url,
        "RELAY_LISTEN": None if config.relay_listen is None else f"{config.relay_listen[0]}:{config.relay_listen[1]}",
        "ARCHIVE_URL": config.archive_url,
        "ARCHIVE_LISTEN": None
        if config.archive_listen is None
        else f"{config.archive_listen[0]}:{config.archive_listen[1]}",
        "ARCHIVE_TLS": None if config.archive_tls is None else str(config.archive_tls),
        "CENTRAL_BUILDS": "on" if config.central_builds else None,
        "BUILD_CREDENTIALS_SOCKET": None
        if config.build_credentials_socket is None
        else str(config.build_credentials_socket),
    }
    for name, value in optional_text.items():
        if value is not None:
            out[PREFIX + name] = str(value)
    defaults: dict[str, int | None] = {name: default for name, (default, _, _) in _INTEGERS.items()}
    for name, default in {**defaults, **dict.fromkeys(_OPTIONAL_INTEGERS)}.items():
        value_int = getattr(config, name.lower())
        if value_int is not None and value_int != default:
            out[PREFIX + name] = str(value_int)
    for name, default_url in _URL_DEFAULTS.items():
        url = getattr(config, name.lower())
        if url != default_url:
            out[PREFIX + name] = url
    if config.login_argv != DEFAULT_LOGIN_ARGV:
        out[PREFIX + "LOGIN_ARGV"] = json.dumps(list(config.login_argv))
    if config.subscription_login_argv != DEFAULT_SUBSCRIPTION_LOGIN_ARGV:
        out[PREFIX + "SUBSCRIPTION_LOGIN_ARGV"] = json.dumps(list(config.subscription_login_argv))
    if config.claude_oauth_client_id != DEFAULT_CLAUDE_OAUTH_CLIENT_ID:
        out[PREFIX + "CLAUDE_OAUTH_CLIENT_ID"] = config.claude_oauth_client_id
    if config.login_automation_set:
        out[PREFIX + "LOGIN_AUTOMATION"] = "on" if config.login_automation else "off"
    if config.approval_gate:
        out[PREFIX + "APPROVAL_GATE"] = "on"
    switches = {
        "TEST_MODE": config.test_mode,
        "WORKVM_SLOTS_SELF": config.workvm_slots_self,
    }
    out.update({PREFIX + name: "1" for name, on in switches.items() if on})
    return out


def _optional[T](value: str, name: str, require: frozenset[str], parse: Callable[[str], T]) -> T | None:
    if value == "":
        if name in require:
            raise RunnerError("config_invalid", name)
        return None
    return parse(value)


def _flag(value: str, name: str) -> bool:
    if value not in ("", "0", "1"):
        raise RunnerError("config_invalid", name)
    return value == "1"


def _integer(value: str, name: str, default: int, minimum: int, maximum: int) -> int:
    if value == "":
        return default
    if not _DIGITS_RE.fullmatch(value):
        raise RunnerError("config_invalid", name)
    number = int(value)
    if not minimum <= number <= maximum:
        raise RunnerError("config_invalid", name)
    return number


def _is_loopback(host: str) -> bool:
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url(value: str, name: str, test_mode: bool) -> str:
    """An `https://` URL without credentials, query or fragment; loopback `http://` only in test mode."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise RunnerError("config_invalid", name) from None
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise RunnerError("config_invalid", name)
    if any(ch.isspace() for ch in value) or port == 0:
        raise RunnerError("config_invalid", name)
    if parts.scheme == "https":
        return value.rstrip("/")
    if parts.scheme == "http" and test_mode and _is_loopback(host):
        return value.rstrip("/")
    raise RunnerError("config_invalid", name)


def _root_key(value: str) -> str:
    try:
        raw_key = b64u_decode(value)
    except ValueError:
        raise RunnerError("config_invalid", "PLATFORM_ROOT_KEY") from None
    if len(raw_key) != _ED25519_PUBLIC_LENGTH:
        raise RunnerError("config_invalid", "PLATFORM_ROOT_KEY")
    return value


def _home(value: str, expand_user: Callable[[str], str]) -> Path:
    """Absolute home; when it exists it must be a real directory with mode 0700 (no group or other bits)."""
    return check_home(Path(expand_user(value)))


def check_home(path: Path) -> Path:
    """Refuse a relative home and an existing home that is not a real 0700-style directory."""
    if not path.is_absolute():
        raise RunnerError("config_invalid", "HOME")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    except OSError:
        raise RunnerError("config_invalid", "HOME") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise RunnerError("config_invalid", "HOME")
    return path


def _absolute(value: str, name: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise RunnerError("config_invalid", name)
    return path


def _file(value: str, name: str) -> Path:
    path = _absolute(value, name)
    if not path.is_file():
        raise RunnerError("config_invalid", name)
    return path


def _key_file(value: str, name: str = "OPENROUTER_KEY_FILE") -> Path:
    """A regular file (not a symlink) readable only by its owner (0600 or stricter)."""
    path = _absolute(value, name)
    try:
        info = path.lstat()
    except OSError:
        raise RunnerError("config_invalid", name) from None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise RunnerError("config_invalid", name)
    return path


def _usd_micro(value: str, name: str) -> int:
    """A USD amount (at most six decimals, at most 10000) in micro-USD; empty is the default of 5 USD."""
    if value == "":
        return DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD
    if not _USD_RE.fullmatch(value):
        raise RunnerError("config_invalid", name)
    whole, _, fraction = value.partition(".")
    micro = int(whole) * _MICRO + int(fraction.ljust(6, "0"))
    if micro > _MAX_DFX_KEY_HEADROOM_MICRO_USD:
        raise RunnerError("config_invalid", name)
    return micro


def usd_text(micro: int) -> str:
    """The shortest decimal text of a micro-USD amount (`5`, `2.5`, `0.000001`); the inverse of `_usd_micro`."""
    whole, fraction = divmod(micro, _MICRO)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def _operator(
    raw: Callable[[str], str], require: frozenset[str], device_kind: DeviceKind | None
) -> tuple[Path | None, frozenset[str]]:
    """`OPERATOR_SUBSCRIPTION_DIR` and `OPERATOR_SUBSCRIPTION_ORGS` (KOR-23): platform devices only; the list needs the
    directory, the directory alone is valid (the organizations come from the platform log, ADR-079)."""
    directory = _optional(raw("OPERATOR_SUBSCRIPTION_DIR"), "OPERATOR_SUBSCRIPTION_DIR", require, _operator_dir)
    orgs = _org_ids(raw("OPERATOR_SUBSCRIPTION_ORGS"))
    if directory is not None and device_kind == "org":
        raise RunnerError("config_invalid", "OPERATOR_SUBSCRIPTION_DIR")
    if orgs and directory is None:
        raise RunnerError("config_invalid", "OPERATOR_SUBSCRIPTION_DIR")
    return directory, orgs


def _operator_dir(value: str) -> Path:
    """A directory (not a symlink) with no rights for group and others (0700); its owner is checked at each scan."""
    path = _absolute(value, "OPERATOR_SUBSCRIPTION_DIR")
    try:
        info = path.lstat()
    except OSError:
        raise RunnerError("config_invalid", "OPERATOR_SUBSCRIPTION_DIR") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise RunnerError("config_invalid", "OPERATOR_SUBSCRIPTION_DIR")
    return path


def _org_ids(value: str) -> frozenset[str]:
    """Comma-separated organization IDs (UUIDs, normalized to lower case); empty = nobody."""
    if not value.strip():
        return frozenset()
    found: set[str] = set()
    for part in value.split(","):
        try:
            parsed = uuid.UUID(part.strip())
        except ValueError:
            raise RunnerError("config_invalid", "OPERATOR_SUBSCRIPTION_ORGS") from None
        found.add(str(parsed))
    return frozenset(found)


def _operator_github(
    raw: Callable[[str], str], require: frozenset[str], device_kind: DeviceKind | None
) -> tuple[Path | None, frozenset[str], str | None]:
    """`OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS` (KOR-27) and `OPERATOR_GITHUB_ORG` (KOR-47), platform
    devices only: the file needs users or the organization (an organization ID, normalized to lower case), and users
    or the organization need the file. The token is the operator's own GitHub connection, so the user list names at
    most one user - the operator; more are `config_invalid` `OPERATOR_GITHUB_USERS:one_user_only` (a personal
    connection is never shared, HOT-14, ADR-053); the organization's members use it as a company account (ADR-078).

    Only the path is checked here: the file is replaced atomically while the daemon runs, so its type, owner, mode
    and content are checked at each read (`github.operator.read_token`)."""
    path = _optional(
        raw("OPERATOR_GITHUB_TOKEN_FILE"),
        "OPERATOR_GITHUB_TOKEN_FILE",
        require,
        lambda v: _absolute(v, "OPERATOR_GITHUB_TOKEN_FILE"),
    )
    users = _user_ids(raw("OPERATOR_GITHUB_USERS"))
    org = _org_id(raw("OPERATOR_GITHUB_ORG"))
    if path is not None and device_kind == "org":
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_TOKEN_FILE")
    if users and device_kind == "org":
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_USERS")
    if org is not None and device_kind == "org":
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_ORG")
    if path is not None and not users and org is None:
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_USERS")
    if (users or org is not None) and path is None:
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_TOKEN_FILE")
    if len(users) > 1:
        raise RunnerError("config_invalid", OPERATOR_GITHUB_ONE_USER)
    return path, users, org


def _org_id(value: str) -> str | None:
    """`OPERATOR_GITHUB_ORG`: one organization ID (a UUID, normalized to lower case); empty = none."""
    if not value.strip():
        return None
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError:
        raise RunnerError("config_invalid", "OPERATOR_GITHUB_ORG") from None


def _user_ids(value: str, name: str = "OPERATOR_GITHUB_USERS") -> frozenset[str]:
    """Comma-separated user IDs (UUIDs, normalized to lower case); empty = nobody."""
    if not value.strip():
        return frozenset()
    found: set[str] = set()
    for part in value.split(","):
        try:
            found.add(str(uuid.UUID(part.strip())))
        except ValueError:
            raise RunnerError("config_invalid", name) from None
    return frozenset(found)


def _client_id(value: str, name: str = "GITHUB_CLIENT_ID") -> str:
    if not _CLIENT_ID_RE.fullmatch(value):
        raise RunnerError("config_invalid", name)
    return value


def _app_slug(value: str) -> str:
    if not _APP_SLUG_RE.fullmatch(value):
        raise RunnerError("config_invalid", "GITHUB_APP_SLUG")
    return value


def _login_argv(value: str, name: str = "LOGIN_ARGV", default: tuple[str, ...] = DEFAULT_LOGIN_ARGV) -> tuple[str, ...]:
    if value == "":
        return default
    try:
        parsed = json.loads(value)
    except ValueError:
        raise RunnerError("config_invalid", name) from None
    if (
        not isinstance(parsed, list)
        or not parsed
        or not all(isinstance(item, str) and item and "\x00" not in item for item in parsed)
    ):
        raise RunnerError("config_invalid", name)
    return tuple(parsed)


def _vm_prefix(value: str) -> str:
    if not _VM_PREFIX_RE.fullmatch(value):
        raise RunnerError("config_invalid", "VM_PREFIX")
    return value
