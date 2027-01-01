"""The running Git mirror: its parts put together, started and stopped in order."""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import ssl
import stat
from pathlib import Path

from agent_gitmirror.apptoken import AppTokens
from agent_gitmirror.git import Git
from agent_gitmirror.metrics import Metrics
from agent_gitmirror.schedule import Scheduler
from agent_gitmirror.server import MainHandler, MetricsHandler, Server, Site
from agent_gitmirror.settings import PREFIX, Settings, SettingsError
from agent_gitmirror.store import Store

LOG = logging.getLogger("agent_gitmirror")
RUN = ".run"
"""The directory of the service's own files in the data directory; no owner's name starts with a dot."""


def check_key(path: Path) -> None:
    """`SettingsError` unless the TLS key at `path` is a plain file of the service's own user or of root that nobody
    else can read or write: whoever holds the key can pose as the mirror and receives the runners' tickets."""
    found = path.lstat()
    wrong = None
    if not stat.S_ISREG(found.st_mode):
        wrong = "a symlink or no plain file"
    elif found.st_uid not in (0, os.geteuid()):
        wrong = "owned by neither the service's own user nor root"
    elif found.st_mode & 0o077:
        wrong = "open to its group or to others (mode 0600 is needed)"
    if wrong is not None:
        raise SettingsError(f"{PREFIX}TLS_DIR holds a key.pem that is {wrong}")


class Certificate:
    """The TLS context of `cert.pem` and `key.pem` in a directory; `refresh` takes over a renewed pair. A key
    `check_key` refuses is never loaded."""

    def __init__(self, directory: Path) -> None:
        self._files = (directory / "cert.pem", directory / "key.pem")
        try:
            self._stamp = self._stamped()
            self.context = self._loaded()
        except (OSError, ValueError):
            raise SettingsError(f"{PREFIX}TLS_DIR holds no usable cert.pem and key.pem") from None

    def _stamped(self) -> tuple[int, ...]:
        return tuple(path.stat().st_mtime_ns for path in self._files)

    def _loaded(self) -> ssl.SSLContext:
        check_key(self._files[1])
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(*self._files, password=lambda: "")
        return context

    def refresh(self) -> None:
        """Load the pair again when a file changed; a pair that does not load yet leaves the old one in use."""
        try:
            stamp = self._stamped()
            if stamp != self._stamp:
                self.context = self._loaded()
                self._stamp = stamp
                LOG.info("the certificate was renewed")
        except SettingsError as error:
            LOG.warning("the renewed certificate is not taken: %s", error)
        except (OSError, ValueError) as error:
            LOG.warning("the certificate cannot be read: %s", type(error).__name__)


class Service:
    """The Git mirror of `settings`; one process per data directory."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        run = settings.root / RUN
        with contextlib.ExitStack() as undo:
            try:
                run.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._lock = undo.enter_context((run / "lock").open("w"))
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.git = Git(run, settings.transport)
            except OSError:
                raise SettingsError(f"{PREFIX}ROOT cannot be written, or another process uses it") from None
            certificate = None if settings.tls_dir is None else Certificate(settings.tls_dir)
            self.metrics = Metrics()
            tokens = None if settings.app is None else AppTokens(settings.app, settings.configured)
            self.store = Store(settings, self.git, self.metrics, tokens)
            refresh = (lambda: None) if certificate is None else certificate.refresh
            self.scheduler = Scheduler(self.store, refresh)
            site = Site(settings, self.git, self.store, self.scheduler, self.metrics)
            try:
                self.main = Server(
                    settings.listen,
                    MainHandler,
                    site,
                    lambda: None if certificate is None else certificate.context,
                )
                undo.callback(self.main.server_close)
                self.figures = Server(settings.metrics_listen, MetricsHandler, site)
            except OSError:
                raise SettingsError(f"{PREFIX}LISTEN or {PREFIX}METRICS_LISTEN cannot be bound") from None
            undo.pop_all()

    def start(self) -> None:
        self.scheduler.start()
        self.main.start()
        self.figures.start()
        LOG.info("started repos=%d", len(self.settings.repos))

    def stop(self) -> None:
        """End the children first, so nothing waits for them, then the listeners and the threads."""
        self.git.stop()
        self.main.stop()
        self.figures.stop()
        self.scheduler.stop()
        self._lock.close()
        LOG.info("stopped")
