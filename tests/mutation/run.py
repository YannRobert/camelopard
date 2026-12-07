"""Mutation testing of the server: whether its tests notice when its code is changed.

    python3 tests/mutation/run.py              # every module
    python3 tests/mutation/run.py handler      # some of them
    python3 tests/mutation/run.py --jobs 4     # at most 4 modules at a time

cosmic-ray (requirements-dev.txt) makes small changes to a module, one at a time — a == turned into !=, a
number off by one, a condition negated — and runs the module's own tests against each. A change no test
fails on, a surviving mutant, is code whose behaviour no test checks.

Some mutants cannot be told apart from the original: they change nothing anyone can observe. Each is listed,
with why, in equivalent.json. The run fails on any other survivor, and on any listed mutant that no longer
survives or no longer exists, so that the list stays true.

cosmic-ray writes its changes into the files themselves: every module is mutated in a copy of the
repository of its own, never in the working tree, and several copies can run at once.
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EQUIVALENT_FILE = Path(__file__).resolve().parent / "equivalent.json"
COPIED = ("src", "tests", "demo")
# A mutant that makes its tests run this long is taken as killed: it looped.
TIMEOUT_S = 60
# Each module is mutated against its own tests only: a mutant only another module's tests would notice
# counts as surviving, which is what is wanted, since a module's tests should check its behaviour.
# constants.py is left out: its values are settings (a timeout, a page size), and a test pinning each of them
# would only repeat it.
MODULES = {
    "__main__": ("tests.test_main",),
    "app": ("tests.test_app",),
    "config": ("tests.test_config",),
    "files": ("tests.test_files",),
    "handler": ("tests.test_handler",),
    "jira": ("tests.test_jira",),
    "meter": ("tests.test_meter",),
    "mirror": ("tests.test_mirror",),
    "paths": ("tests.test_paths",),
    "upstream": ("tests.test_upstream",),
    "workflow": ("tests.test_workflow",),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("modules", nargs="*", metavar="module", help=f"modules to mutate, among {', '.join(MODULES)} (default: all)")
    parser.add_argument("--jobs", type=int, default=4, help="modules mutated at the same time (default: %(default)s)")
    args = parser.parse_args()
    unknown = set(args.modules) - set(MODULES)
    if unknown:
        parser.error(f"unknown module(s): {', '.join(sorted(unknown))}")
    modules = args.modules or list(MODULES)
    with tempfile.TemporaryDirectory(prefix="camelopard-mutation-") as directory:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = dict(zip(
                modules,
                pool.map(
                    lambda module: mutate(
                        module,
                        Path(directory) / module
                    ),
                    modules
                )
            ))
    equivalent = json.loads(EQUIVALENT_FILE.read_text(encoding="utf-8"))
    sys.exit(report(
        results,
        [entry for entry in equivalent if entry["module"] in modules]
    ))


def mutate(
        module,
        copy
):
    """Every mutant of the module: (key, survived) for each, the key telling a mutant apart in equivalent.json."""
    for name in COPIED:
        shutil.copytree(
            ROOT / name,
            copy / name,
            ignore=shutil.ignore_patterns("__pycache__")
        )
    config = copy / "cosmic-ray.toml"
    config.write_text(
        "[cosmic-ray]\n"
        f'module-path = "src/camelopard/{module}.py"\n'
        f"timeout = {TIMEOUT_S}.0\n"
        "excluded-modules = []\n"
        f'test-command = "{Path(sys.executable).as_posix()} -m unittest {" ".join(MODULES[module])}"\n'
        "[cosmic-ray.distributor]\n"
        'name = "local"\n',
        encoding="utf-8"
    )
    session = copy / "session.sqlite"
    for command in ("init", "exec"):
        subprocess.run(
            [sys.executable, "-m", "cosmic_ray.cli", command, str(config), str(session)],
            cwd=copy,
            check=True,
            capture_output=True
        )
    dump = subprocess.run(
        [sys.executable, "-m", "cosmic_ray.cli", "dump", str(session)],
        cwd=copy,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8"
    ).stdout
    mutants = []
    for line in dump.splitlines():
        item, result = json.loads(line)
        mutation, = item["mutations"]
        mutants.append((
            key_of(
                module,
                mutation["operator_name"],
                result.get("diff") or ""
            ),
            result.get("test_outcome") == "survived"
        ))
    print(f"{module}: {len(mutants)} mutants, {sum(survived for _, survived in mutants)} surviving", flush=True)
    return mutants


def key_of(
        module,
        operator,
        diff
):
    """What tells a mutant apart, whatever the lines around it: its module, its operator, the line before and
    after the change. Line numbers would make every edit above it look like a new mutant."""
    removed = [line[1:].strip() for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")]
    added = [line[1:].strip() for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    return {
        "module": module,
        "operator": operator,
        "line": " / ".join(removed),
        "mutant": " / ".join(added),
    }


def report(
        results,
        equivalent
):
    """Prints what fails the run; 1 when anything does."""
    listed = [{name: entry[name] for name in ("module", "operator", "line", "mutant")} for entry in equivalent]
    surviving = [key for mutants in results.values() for key, survived in mutants if survived]
    unexpected = [key for key in surviving if key not in listed]
    stale = [entry for entry, key in zip(equivalent, listed) if key not in surviving]
    for key in unexpected:
        print(f"\nSURVIVING in {key['module']} ({key['operator']}):\n  - {key['line']}\n  + {key['mutant']}")
    for entry in stale:
        print(f"\nLISTED AS EQUIVALENT, BUT NO LONGER SURVIVING (remove it from equivalent.json): {json.dumps(entry, ensure_ascii=False)}")
    total = sum(len(mutants) for mutants in results.values())
    print(f"\n{total} mutants, {len(surviving)} surviving, {len(surviving) - len(unexpected)} of them equivalent.")
    return 1 if unexpected or stale else 0


if __name__ == "__main__":
    main()
