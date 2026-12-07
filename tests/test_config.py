import json
import tempfile
import unittest
from pathlib import Path

from camelopard.config import ConfigError, load_config
from camelopard.constants import MAX_AUTOMATION_ACCOUNTS, MAX_RECENT_MINUTES, MAX_VIEWS


class LoadConfigTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "camelopard.json"

    def tearDown(self):
        self.directory.cleanup()

    def write(self, content):
        self.path.write_text(
            content,
            encoding="utf-8"
        )

    def test_missing_default_file_gives_empty_configuration(self):
        self.assertEqual(
            load_config(
                self.path,
                required=False
            ),
            {}
        )

    def test_missing_explicit_file_is_an_error(self):
        with self.assertRaises(ConfigError):
            load_config(
                self.path,
                required=True
            )

    def test_valid_configuration(self):
        self.write('{"jiraHost": "https://jira.example.com", "boardId": 42, "fields": {"developer": "customfield_1"}, "recentMinutes": 60, "automation": ["automation"]}')
        config = load_config(
            self.path,
            required=True
        )
        self.assertEqual(
            config["fields"],
            {"developer": "customfield_1"}
        )

    def test_views(self):
        self.write('{"views": [{"label": "Dev", "from": "À faire"}, {"label": "QA", "from": "Ready for QA"}]}')
        config = load_config(
            self.path,
            required=True
        )
        self.assertEqual(
            [view["label"] for view in config["views"]],
            ["Dev", "QA"]
        )

    def test_limits_are_accepted(self):
        valid = {
            "first board": {"boardId": 1},
            "recentMinutes of 0, no highlight": {"recentMinutes": 0},
            "recentMinutes of a week": {"recentMinutes": MAX_RECENT_MINUTES},
            "most automation accounts": {"automation": ["bot%d" % i for i in range(MAX_AUTOMATION_ACCOUNTS)]},
            "most views": {"views": [{"label": "V", "from": "C%d" % i} for i in range(MAX_VIEWS)]},
        }
        for case, content in valid.items():
            with self.subTest(case):
                self.write(json.dumps(content))
                self.assertEqual(
                    load_config(
                        self.path,
                        required=True
                    ),
                    content
                )

    def test_rejections(self):
        invalid = {
            "broken JSON": "{",
            "not an object": '[{"jiraHost": "https://jira.example.com"}]',
            "fields not an object": '{"fields": ["customfield_1"]}',
            "unknown key": '{"jiraHot": "https://jira.example.com"}',
            "host without scheme": '{"jiraHost": "jira.example.com"}',
            "non-integer board": '{"boardId": "42"}',
            "boolean board": '{"boardId": true}',
            "board 0": '{"boardId": 0}',
            "negative board": '{"boardId": -3}',
            "unknown role": '{"fields": {"author": "customfield_1"}}',
            # The field name ends up in the URL of Jira requests.
            "field injecting a parameter": '{"fields": {"developer": "customfield_1&expand=x"}}',
            "field ending with a line break": '{"fields": {"developer": "customfield_1\\n"}}',
            "views not a list": '{"views": {"label": "Dev", "from": "À faire"}}',
            "view without column": '{"views": [{"label": "Dev"}]}',
            "view with blank label": '{"views": [{"label": " ", "from": "À faire"}]}',
            "view with unknown key": '{"views": [{"label": "Dev", "from": "À faire", "to": "Done"}]}',
            "two views on the same column": '{"views": [{"label": "A", "from": "In Progress"}, {"label": "B", "from": "in progress"}]}',
            "recentMinutes not an integer": '{"recentMinutes": "120"}',
            "negative recentMinutes": '{"recentMinutes": -1}',
            "recentMinutes over a week": '{"recentMinutes": 100000}',
            "automation not a list": '{"automation": "automation"}',
            "blank automation login": '{"automation": [" "]}',
            "too many automation accounts": '{"automation": [%s]}' % ", ".join('"bot%d"' % i for i in range(21)),
            "too many views": '{"views": [%s]}' % ", ".join('{"label": "V", "from": "C%d"}' % i for i in range(9)),
        }
        for case, content in invalid.items():
            with self.subTest(case):
                self.write(content)
                with self.assertRaises(ConfigError):
                    load_config(
                        self.path,
                        required=True
                    )

    def test_cloud_is_true_or_false(self):
        self.write('{"cloud": true}')
        self.assertEqual(
            load_config(
                self.path,
                required=True
            ),
            {"cloud": True}
        )
        self.write('{"cloud": "yes"}')
        with self.assertRaises(ConfigError):
            load_config(
                self.path,
                required=True
            )
