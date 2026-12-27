"""Diagnosis, never merged: which setting of the hosted runner keeps a COMMIT under 100 ms beside the test setup's work.

Beside 50 commits a second: two workers that make and drop databases as tests/platform/hub/conftest.py does, and
20 MiB/s written without a flush. No arm changes a setting of PostgreSQL. The arms run in turn, each round in another
order; every arm starts from the runner's own settings and a written-out page cache.
"""

import collections
import json
import multiprocessing as mp
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

sys.path.insert(0, os.getcwd())
from tests.platform.hub.conftest import make_template  # noqa: E402

PARAMS = conninfo_to_dict(os.environ["AGENT_HUB_TEST_POSTGRES"])
DISK = subprocess.run("lsblk -no PKNAME $(findmnt -no SOURCE /) | head -1", shell=True, capture_output=True, text=True,
                      check=True).stdout.strip()  # fmt: skip
QUEUE = Path("/sys/block") / DISK / "queue"
SECONDS, ROUNDS = float(sys.argv[1]), int(sys.argv[2])
ARMS = {  # arm: settings, whether the test setup still makes the empty database first
    "today": ([], True),
    "wbt": (["wbt"], True),
    "depth": (["depth"], True),
    "dirty": (["dirty"], True),
    "nodiscard": (["nodiscard"], True),
    "one_database": ([], False),
    "all": (["wbt", "nodiscard"], False),
}


def root(command):
    done = subprocess.run(["sudo", "sh", "-c", command], capture_output=True, text=True, check=False)
    if done.returncode:
        print("   FAILED:", command, done.stderr.strip(), flush=True)


def shown(path):
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        return f"({error.strerror})"


OWN = {name: shown(QUEUE / name) for name in ("wbt_lat_usec", "nr_requests", "scheduler", "max_sectors_kb")}


def reset():
    root("mount -o remount,discard /; sysctl -qw vm.dirty_background_ratio=10 vm.dirty_ratio=20")
    root(f"echo {OWN['nr_requests']} > {QUEUE}/nr_requests")
    if OWN["wbt_lat_usec"].lstrip("-").isdigit():
        root(f"echo {OWN['wbt_lat_usec']} > {QUEUE}/wbt_lat_usec")


SETTINGS = {
    "wbt": f"echo 2000 > {QUEUE}/wbt_lat_usec",
    "depth": f"echo 16 > {QUEUE}/nr_requests",
    "dirty": "sysctl -qw vm.dirty_background_bytes=4194304",
    "nodiscard": "mount -o remount,nodiscard /",
}


def commits(stop, out):
    values = []
    with psycopg.connect(**{**PARAMS, "dbname": "diag_probe"}, autocommit=True) as connection:
        while not stop.is_set():
            connection.execute("BEGIN")
            connection.execute("INSERT INTO t (v) VALUES (repeat('x', 200))")
            began = time.perf_counter()
            connection.execute("COMMIT")
            values.append((time.time(), (time.perf_counter() - began) * 1000))
            time.sleep(0.02)
    out.put(values)


def churn(stop, empty, template, out):
    count = 0
    with psycopg.connect(**PARAMS, autocommit=True) as admin:
        while not stop.is_set():
            name = f"diag_{os.getpid()}_{count}"
            if empty:
                admin.execute(f"CREATE DATABASE {name}")
                admin.execute(f"DROP DATABASE {name}")
            admin.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
            time.sleep(0.3)
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
            count += 1
    out.put(count)


def writer(stop):
    path = Path("/mnt/diag-load") if os.access("/mnt", os.W_OK) else Path.home() / "diag-load"
    block = os.urandom(1024**2)
    try:
        with path.open("wb", buffering=0) as file:
            written = 0
            while not stop.is_set():
                file.write(block)
                written += 1
                if written % 1024 == 0:
                    file.seek(0)
                time.sleep(0.05)
    finally:
        path.unlink(missing_ok=True)


def figures(values):
    times = sorted(value for _, value in values)
    return {
        "count": len(times), "p50": round(times[len(times) // 2], 2), "p99": round(times[len(times) * 99 // 100], 1),
        "max": round(times[-1], 1), "over_50": sum(t > 50 for t in times), "over_100": sum(t > 100 for t in times),
    }  # fmt: skip


print("disk", DISK, OWN, "dirty", [shown(f"/proc/sys/vm/{n}") for n in ("dirty_background_ratio", "dirty_ratio")])
templates = []
for _ in range(2):  # one per worker, as each test process has its own
    templates.append(make_template(PARAMS)[1].name)
with psycopg.connect(**PARAMS, autocommit=True) as admin:
    admin.execute("CREATE DATABASE diag_probe")
with psycopg.connect(**{**PARAMS, "dbname": "diag_probe"}, autocommit=True) as connection:
    connection.execute("CREATE TABLE t (id bigserial PRIMARY KEY, v text)")

total, databases, lines = collections.defaultdict(list), collections.Counter(), []
for turn in range(ROUNDS):
    order = list(ARMS)
    random.shuffle(order)
    for arm in order:
        settings, empty = ARMS[arm]
        reset()
        for setting in settings:
            root(SETTINGS[setting])
        root("sync")
        time.sleep(3)
        stop, values, counts = mp.Event(), mp.Queue(), mp.Queue()
        workers = [mp.Process(target=commits, args=(stop, values)), mp.Process(target=writer, args=(stop,))]
        workers += [mp.Process(target=churn, args=(stop, empty, name, counts)) for name in templates]
        for worker in workers:
            worker.start()
        time.sleep(SECONDS)
        stop.set()
        found = values.get()
        made = sum(counts.get() for _ in templates)
        for worker in workers:
            worker.join()
        total[arm] += found
        databases[arm] += made
        state = {name: shown(QUEUE / name) for name in ("wbt_lat_usec", "nr_requests")}
        lines.append(f"{turn} {arm} {figures(found)} databases {made} {state}")
        print(lines[-1], flush=True)
reset()
for arm in ARMS:
    print("TOTAL", arm, json.dumps(figures(total[arm])), "databases", databases[arm], flush=True)
sys.exit(1 if any(value > 100 for values in total.values() for _, value in values) else 0)
