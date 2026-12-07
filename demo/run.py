"""Camelopard on a fictional board, without a Jira: starts a fake Jira, then Camelopard pointed at it.

    python3 demo/run.py                       # opens the demo board in the browser
    python3 demo/run.py --scenario <name>     # another board, from demo/scenarios
    python3 demo/run.py --jira-only           # only the fake Jira, for a Camelopard started by hand
    python3 demo/run.py --cloud               # the fake Jira answers as Jira Cloud

The board, its team and its history are invented (the scenario's dataset.py) and placed relative to the moment the demo
starts. Colleagues keep changing issues while it runs (--activity), so that the live refresh, the
notifications and "since your last visit" have something to show. Nothing is kept: every start begins
afresh, and the local copy of issues goes to a temporary directory, away from a real Camelopard's.
"""
import argparse
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fakejira import cloud as cloud_dialect
from fakejira import server as fakejira

DEMO_DIR = Path(__file__).resolve().parent
SRC_DIR = DEMO_DIR.parent / "src"
SCENARIOS_DIR = DEMO_DIR / "scenarios"
DEFAULT_SCENARIO = "bookshop"
# Another port than Camelopard's default (8766): the page keeps its data per origin, so a real board saved in
# the browser never shows up in a screenshot of the demo, and both can run side by side.
DEFAULT_PORT = 8767
DEFAULT_JIRA_PORT = 8768
DEFAULT_ACTIVITY_S = 90
# The fake Jira accepts any token; Camelopard only refuses to start without one.
DEMO_TOKEN = "demo"
DEMO_EMAIL = "demo@example.org"


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(
            encoding="utf-8",
            errors="replace"
        )
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=scenarios(), default=DEFAULT_SCENARIO, help="board to serve (default: %(default)s)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Camelopard's port (default: %(default)s)")
    parser.add_argument("--jira-port", type=int, default=DEFAULT_JIRA_PORT, help="fake Jira's port (default: %(default)s)")
    parser.add_argument("--activity", type=int, default=DEFAULT_ACTIVITY_S, help="average seconds between two changes by colleagues, 0 for none (default: %(default)s)")
    parser.add_argument("--jira-only", action="store_true", help="only start the fake Jira")
    parser.add_argument("--cloud", action="store_true", help="the fake Jira answers as Jira Cloud")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    parser.add_argument("--quiet", action="store_true", help="do not log every request")
    args = parser.parse_args()

    try:
        jira = fakejira.start(
            args.jira_port,
            load(args.scenario),
            args.activity,
            args.quiet,
            args.cloud
        )
    except OSError as error:
        sys.exit(f"Port {args.jira_port} unavailable for the fake Jira ({error.strerror}): try --jira-port.")
    print(f"Demo Jira: {jira.base_url}", flush=True)
    mirror_dir = tempfile.mkdtemp(prefix="camelopard-demo-")
    config_file = config_of(
        args.scenario,
        mirror_dir,
        args.cloud
    )
    if args.jira_only:
        secrets = " ".join(f"{name}={value}" for name, value in credentials(args.cloud).items())
        print(f"Camelopard: {secrets} python3 -m camelopard --config {config_file} --jira-host {jira.base_url}")
        try:
            wait_forever()
        finally:
            shutil.rmtree(
                mirror_dir,
                ignore_errors=True
            )
        return
    camelopard = start_camelopard(
        config_file,
        jira.base_url,
        args.port,
        mirror_dir,
        ([] if args.no_open else ["--open"]) + (["--quiet"] if args.quiet else []),
        args.cloud
    )
    # Stopped by kill rather than Ctrl+C: Camelopard would otherwise outlive the fake Jira it reads.
    signal.signal(
        signal.SIGTERM,
        lambda *_: sys.exit(0)
    )
    try:
        camelopard.wait()
    except KeyboardInterrupt:
        # Ctrl+C reaches Camelopard too, from the same console: it only has to be waited for.
        camelopard.wait()
    finally:
        if camelopard.poll() is None:
            camelopard.terminate()
            camelopard.wait()
        shutil.rmtree(
            mirror_dir,
            ignore_errors=True
        )


def config_of(
        scenario,
        directory,
        cloud=False
):
    """The scenario's configuration file; for Cloud, a copy in `directory` that says so, the fake Jira's
    address not being Atlassian's."""
    config_file = SCENARIOS_DIR / scenario / "config.json"
    if not cloud:
        return config_file
    config = json.loads(config_file.read_text(encoding="utf-8"))
    # Cloud names the automation accounts by account id too.
    config["automation"] = [cloud_dialect.account_id(login) for login in config.get("automation", [])]
    cloud_file = Path(directory) / "config-cloud.json"
    cloud_file.write_text(
        json.dumps({**config, "cloud": True}),
        encoding="utf-8"
    )
    return cloud_file


def credentials(cloud=False):
    """The environment Camelopard needs to start: what the fake Jira takes is never checked."""
    return {"JIRA_EMAIL": DEMO_EMAIL, "JIRA_API_TOKEN": DEMO_TOKEN} if cloud else {"JIRA_PAT": DEMO_TOKEN}


def start_camelopard(
        config_file,
        jira_url,
        port,
        mirror_dir,
        options=(),
        cloud=False
):
    """Camelopard as a process of its own, on a scenario's configuration and pointed at its fake Jira."""
    return subprocess.Popen(
        [
            sys.executable, "-m", "camelopard",
            "--config", str(config_file),
            "--jira-host", jira_url,
            "--port", str(port),
            "--mirror-dir", mirror_dir,
            *options,
        ],
        cwd=str(SRC_DIR),
        env={**os.environ, **credentials(cloud)}
    )


def scenarios():
    """Scenario names: the packages of demo/scenarios with a dataset."""
    return sorted(path.parent.name for path in SCENARIOS_DIR.glob("*/dataset.py"))


def load(name):
    """A scenario's dataset module, which the fake Jira's board reads."""
    return importlib.import_module(f"scenarios.{name}.dataset")


def wait_forever():
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
