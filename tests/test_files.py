import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from camelopard import files
from camelopard.constants import REPLACE_ATTEMPTS, REPLACE_RETRY_DELAY_S
from camelopard.files import write_json


class WriteJsonTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "issues.json"
        self.path.write_text(
            '"old"',
            encoding="utf-8"
        )

    @contextlib.contextmanager
    def patched_replace(self, side_effect):
        # Windows refuses to replace a file another process holds open: simulated, since Linux never does.
        with mock.patch.object(
                files.os,
                "replace",
                side_effect=side_effect
        ) as replace:
            with mock.patch.object(
                    files.time,
                    "sleep"
            ) as sleep:
                yield replace, sleep

    def leftovers(self):
        return sorted(path.name for path in Path(self.directory.name).iterdir())

    def test_replaces_the_file_as_utf8_without_leaving_a_temporary_file(self):
        write_json(
            self.path,
            {"summary": "Été → déployé"}
        )
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8")),
            {"summary": "Été → déployé"}
        )
        self.assertIn(
            "Été",
            self.path.read_text(encoding="utf-8")
        )
        self.assertEqual(
            self.leftovers(),
            ["issues.json"]
        )

    def test_retries_while_windows_holds_the_file(self):
        replace = os.replace
        attempts = [PermissionError("locked")] * (REPLACE_ATTEMPTS - 1)

        def locked_then_free(
                source,
                destination
        ):
            if attempts:
                raise attempts.pop()
            replace(
                source,
                destination
            )

        with self.patched_replace(locked_then_free) as (_, sleep):
            write_json(
                self.path,
                ["new"]
            )
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8")),
            ["new"]
        )
        self.assertEqual(
            sleep.call_args_list,
            [mock.call(REPLACE_RETRY_DELAY_S)] * (REPLACE_ATTEMPTS - 1)
        )
        self.assertEqual(
            self.leftovers(),
            ["issues.json"]
        )

    def test_gives_up_after_the_last_attempt_and_keeps_the_old_file(self):
        with self.patched_replace(PermissionError("locked")) as (replace, sleep):
            with self.assertRaises(PermissionError):
                write_json(
                    self.path,
                    ["new"]
                )
        self.assertEqual(
            replace.call_count,
            REPLACE_ATTEMPTS
        )
        self.assertEqual(
            sleep.call_count,
            REPLACE_ATTEMPTS - 1
        )
        self.assertEqual(
            self.path.read_text(encoding="utf-8"),
            '"old"'
        )
        self.assertEqual(
            self.leftovers(),
            ["issues.json"]
        )

    def test_gives_up_with_windows_refusal_when_the_temporary_file_is_gone(self):
        # The local copy is a cache the system or the user may clear at any time, the temporary file with it:
        # the caller still learns that Windows refused the replace, not that a file it never named is missing.
        def cleared_then_locked(
                source,
                destination
        ):
            Path(source).unlink(missing_ok=True)
            raise PermissionError("locked")

        with self.patched_replace(cleared_then_locked):
            with self.assertRaises(PermissionError):
                write_json(
                    self.path,
                    ["new"]
                )
        self.assertEqual(
            self.path.read_text(encoding="utf-8"),
            '"old"'
        )
