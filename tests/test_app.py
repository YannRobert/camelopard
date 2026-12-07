"""main(): from the command line and the configuration to a listening server and its background sync. Run
in-process: the server is stopped by a KeyboardInterrupt from serve_forever, the sync thread is never started,
and no browser opens."""
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from camelopard import app
from camelopard.app import credentials, is_cloud_host
from camelopard.constants import DEFAULT_RECENT_MINUTES, DEFAULT_SYNC_INTERVAL_S, DEFAULT_WATCH_INTERVAL_S
from camelopard.handler import make_handler
from camelopard.mirror import IssueMirror, run_background_sync


def console():
    # main() reconfigures stdout and stderr, which io.StringIO cannot do: a text wrapper over bytes can.
    return io.TextIOWrapper(
        io.BytesIO(),
        encoding="ascii"
    )


def text_of(stream):
    stream.flush()
    return stream.buffer.getvalue().decode("utf-8")


class MainTest(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config_file = self.root / "camelopard.json"
        self.default_config = self.root / "default" / "camelopard.json"
        self.mirror_dir = self.root / "mirror"
        self.stdout = console()
        self.stderr = console()
        self.servers = []
        self.handlers = []
        self.thread = mock.MagicMock()
        self.browser = mock.MagicMock()
        for target, value in [
            ("camelopard.app.default_config_file", lambda: self.default_config),
            ("camelopard.app.cache_dir", lambda: self.root / "default-cache"),
            ("camelopard.app.webbrowser.open", self.browser),
            ("camelopard.app.threading.Thread", self.thread),
            ("camelopard.app.make_handler", self.make_handler),
            # A function, not a bound method: patched on the class, it receives the server as self.
            ("camelopard.app.CamelopardServer.serve_forever", lambda server: self.serve_forever(server)),
            ("sys.stdout", self.stdout),
            ("sys.stderr", self.stderr),
        ]:
            patcher = mock.patch(
                target,
                value
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_handler(
            self,
            settings,
            upstream,
            mirror,
            meter
    ):
        handler = make_handler(
            settings,
            upstream,
            mirror,
            meter
        )
        self.handlers.append({"settings": settings, "mirror": mirror, "class": handler})
        return handler

    def serve_forever(self, server):
        # The server is closed by the test: main() leaves it to the process exit.
        self.servers.append(server)
        self.addCleanup(server.server_close)
        raise KeyboardInterrupt

    def write_config(self, config):
        self.config_file.write_text(
            json.dumps(config),
            encoding="utf-8"
        )

    def run_main(
            self,
            *arguments,
            environ=None
    ):
        argv = ["camelopard", "--port", "0", "--mirror-dir", str(self.mirror_dir), *arguments]
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(
                "os.environ",
                {"JIRA_PAT": "secret-pat"} if environ is None else environ,
                clear=True
        ):
            return app.main()

    def exit_message(
            self,
            *arguments,
            environ=None
    ):
        with self.assertRaises(SystemExit) as raised:
            self.run_main(
                *arguments,
                environ=environ
            )
        return raised.exception.code

    def test_starts_the_server_and_the_background_sync(self):
        self.write_config({"jiraHost": "https://jira.example.com/", "boardId": 42, "fields": {"developer": "customfield_1"}})
        self.assertIsNone(self.run_main("--config", str(self.config_file)))
        (server,) = self.servers
        self.assertEqual(server.server_address[0], "127.0.0.1")
        (handler,) = self.handlers
        self.assertIs(server.RequestHandlerClass, handler["class"])
        mirror = handler["mirror"]
        self.assertIsInstance(mirror, IssueMirror)
        self.assertEqual(mirror.status()["directory"], str(self.mirror_dir / "42" / "issues"))
        self.assertEqual(mirror.watch_interval_s, DEFAULT_WATCH_INTERVAL_S)
        self.thread.assert_called_once_with(
            target=run_background_sync,
            args=(mirror, DEFAULT_SYNC_INTERVAL_S, False),
            daemon=True
        )
        self.thread.return_value.start.assert_called_once_with()
        self.assertEqual(
            text_of(self.stdout).splitlines(),
            [
                "Camelopard, the sprint board: http://localhost:0",
                f"Local copy of issues: {self.mirror_dir / '42' / 'issues'}",
            ]
        )
        self.browser.assert_not_called()

    def test_settings_given_to_the_page_keep_the_token_out_of_the_public_part(self):
        self.write_config({
            "jiraHost": "https://jira.example.com/",
            "boardId": 42,
            "fields": {"developer": "customfield_1"},
            "views": [{"label": "Dev", "from": "To do"}],
            "automation": ["robot"],
            "recentMinutes": 30,
        })
        self.run_main(
            "--config",
            str(self.config_file),
            "--quiet"
        )
        settings = self.handlers[0]["settings"]
        self.assertEqual(
            settings,
            {
                "jira_host": "https://jira.example.com",
                "jira_token": "secret-pat",
                "jira_email": None,
                "quiet": True,
                "recent_minutes": 30,
                "public": {
                    "jiraWeb": "https://jira.example.com",
                    "boardId": 42,
                    "fields": {"developer": "customfield_1"},
                    "views": [{"label": "Dev", "from": "To do"}],
                    "automation": ["robot"],
                    "cloud": False,
                },
            }
        )
        self.assertEqual(self.thread.call_args.kwargs["args"][2], True)

    def test_command_line_overrides_the_configuration(self):
        self.write_config({"jiraHost": "https://jira.example.com", "boardId": 42})
        self.run_main(
            "--config",
            str(self.config_file),
            "--jira-host",
            "https://other.example.com/",
            "--board",
            "7",
            "--sync-interval",
            "600",
            "--watch-interval",
            "1"
        )
        settings = self.handlers[0]["settings"]
        self.assertEqual(settings["jira_host"], "https://other.example.com")
        self.assertEqual(settings["public"]["boardId"], 7)
        mirror, interval, quiet = self.thread.call_args.kwargs["args"]
        self.assertEqual((interval, quiet), (600, False))
        self.assertEqual(mirror.watch_interval_s, 1)
        self.assertTrue((self.mirror_dir / "7" / "issues").is_dir())

    def test_defaults_without_a_configuration_file(self):
        # The default file is optional: host and board then come from the command line alone.
        self.run_main(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3"
        )
        settings = self.handlers[0]["settings"]
        self.assertEqual(settings["recent_minutes"], DEFAULT_RECENT_MINUTES)
        self.assertEqual(
            settings["public"],
            {"jiraWeb": "https://jira.example.com", "boardId": 3, "fields": {}, "views": [], "automation": [], "cloud": False}
        )

    def test_default_configuration_file_is_read(self):
        self.default_config.parent.mkdir()
        self.default_config.write_text(
            json.dumps({"jiraHost": "https://jira.example.com", "boardId": 5}),
            encoding="utf-8"
        )
        self.run_main()
        self.assertEqual(self.handlers[0]["settings"]["public"]["boardId"], 5)

    def test_open_opens_the_board_once_listening(self):
        self.run_main(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3",
            "--open"
        )
        self.browser.assert_called_once_with("http://localhost:0")
        self.assertEqual(len(self.servers), 1)

    def test_watch_interval_below_one_second(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_main(
                "--jira-host",
                "https://jira.example.com",
                "--board",
                "3",
                "--watch-interval",
                "0"
            )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--watch-interval must be at least 1 second", text_of(self.stderr))
        self.assertEqual(self.servers, [])

    def test_missing_configuration_file_named_on_the_command_line(self):
        message = self.exit_message(
            "--config",
            str(self.root / "absent.json")
        )
        self.assertEqual(message, f"Invalid configuration: configuration file not found: {self.root / 'absent.json'}")

    def test_invalid_configuration(self):
        self.config_file.write_text(
            "[1]",
            encoding="utf-8"
        )
        message = self.exit_message(
            "--config",
            str(self.config_file)
        )
        self.assertTrue(message.startswith("Invalid configuration: "))
        self.assertIn("a JSON object is expected", message)

    def test_missing_host(self):
        self.write_config({"boardId": 42})
        message = self.exit_message(
            "--config",
            str(self.config_file)
        )
        self.assertEqual(
            message,
            f"Jira instance and board to specify: in {self.config_file} "
            "(template: camelopard.example.json) or with --jira-host and --board."
        )
        self.assertEqual(self.servers, [])

    def test_missing_board_names_the_default_file(self):
        message = self.exit_message(
            "--jira-host",
            "https://jira.example.com"
        )
        self.assertTrue(message.startswith(f"Jira instance and board to specify: in {self.default_config} "))

    def test_slash_alone_is_no_host(self):
        message = self.exit_message(
            "--jira-host",
            "/",
            "--board",
            "3"
        )
        self.assertTrue(message.startswith("Jira instance and board to specify"))

    def test_missing_token(self):
        for environ in ({}, {"JIRA_PAT": ""}):
            with self.subTest(environ=environ):
                message = self.exit_message(
                    "--jira-host",
                    "https://jira.example.com",
                    "--board",
                    "3",
                    environ=environ
                )
                self.assertEqual(message, "JIRA_PAT is not set in the environment: cannot query Jira.")
        self.assertEqual(self.servers, [])

    def taken_port(self):
        # Listening, not only bound: SO_REUSEADDR lets a bind succeed on a port merely bound elsewhere.
        taken = socket.socket()
        self.addCleanup(taken.close)
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        return taken.getsockname()[1]

    def test_port_taken(self):
        port = self.taken_port()
        message = self.exit_message(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3",
            "--port",
            str(port)
        )
        self.assertEqual(message, 1)
        output = text_of(self.stdout)
        self.assertTrue(output.startswith(f"Port {port} unavailable ("))
        self.assertIn("): Camelopard is probably already running.", output)
        self.browser.assert_not_called()
        self.thread.assert_not_called()

    def recently_stopped_port(self):
        # A server that closed a connection first leaves it in TIME_WAIT on its port for a minute or so: without
        # SO_REUSEADDR on both the old and the new socket, the port cannot be listened on again until then.
        previous = app.CamelopardServer(
            ("127.0.0.1", 0),
            BaseHTTPRequestHandler
        )
        port = previous.server_address[1]
        client = socket.create_connection(("127.0.0.1", port))
        accepted, _ = previous.socket.accept()
        accepted.close()
        client.close()
        previous.server_close()
        return port

    @unittest.skipIf(os.name == "nt", "Windows keeps SO_REUSEADDR off, so that a taken port is refused: test_port_taken")
    def test_restart_listens_again_at_once_on_the_port_just_released(self):
        port = self.recently_stopped_port()
        self.run_main(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3",
            "--port",
            str(port)
        )
        self.assertEqual(
            [server.server_address[1] for server in self.servers],
            [port]
        )

    def test_port_taken_with_open_shows_the_running_board(self):
        port = self.taken_port()
        self.assertIsNone(self.run_main(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3",
            "--port",
            str(port),
            "--open"
        ))
        self.browser.assert_called_once_with(f"http://localhost:{port}")
        self.assertIn(f"Port {port} unavailable", text_of(self.stdout))
        self.thread.assert_not_called()
        self.assertEqual(self.servers, [])

    def test_console_accepts_any_character(self):
        # An ASCII console (like cp1252, which lacks "→") must not crash the server on an unencodable path.
        self.run_main(
            "--jira-host",
            "https://jira.example.com",
            "--board",
            "3",
            "--mirror-dir",
            str(self.root / "copie→")
        )
        self.assertEqual(self.stdout.encoding, "utf-8")
        self.assertEqual(self.stderr.encoding, "utf-8")
        self.assertEqual((self.stdout.errors, self.stderr.errors), ("replace", "replace"))
        self.assertIn("copie→", text_of(self.stdout))


if __name__ == "__main__":
    unittest.main()


class DeploymentTest(unittest.TestCase):

    def test_atlassian_sites_are_cloud(self):
        self.assertTrue(is_cloud_host("https://example.atlassian.net"))
        self.assertTrue(is_cloud_host("https://example.atlassian.net/"))

    def test_any_other_host_is_server(self):
        for host in ("https://jira.example.com", "http://127.0.0.1:8768", "https://atlassian.net.example.com"):
            with self.subTest(host):
                self.assertFalse(is_cloud_host(host))


class CredentialsTest(unittest.TestCase):

    ALL = {"JIRA_PAT": "pat", "JIRA_EMAIL": "someone@example.com", "JIRA_API_TOKEN": "api-token"}

    def test_server_takes_the_pat_even_with_cloud_credentials_set(self):
        with mock.patch.dict(os.environ, self.ALL, clear=True):
            self.assertEqual(credentials(cloud=False), (None, "pat"))

    def test_cloud_takes_the_email_and_api_token_even_with_a_pat_set(self):
        with mock.patch.dict(os.environ, self.ALL, clear=True):
            self.assertEqual(credentials(cloud=True), ("someone@example.com", "api-token"))

    def test_missing_credentials_stop_the_server(self):
        for cloud, environment in (
            (False, {"JIRA_EMAIL": "someone@example.com", "JIRA_API_TOKEN": "api-token"}),
            (True, {"JIRA_PAT": "pat"}),
            (True, {"JIRA_API_TOKEN": "api-token"}),
        ):
            with self.subTest(cloud=cloud, environment=sorted(environment)):
                with mock.patch.dict(os.environ, environment, clear=True), self.assertRaises(SystemExit):
                    credentials(cloud)
