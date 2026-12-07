import contextlib
import http.client
import io
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from camelopard.constants import (
    ACTIVITY_COMMENT_LENGTH,
    BASE_DETAIL_FIELDS,
    CHECKED_MARGIN_S,
    FULL_SYNC_INTERVAL_S,
    MAX_RETRY_AFTER_S,
    SEARCH_PAGE_SIZE,
    WATCH_TTL_S,
)
from camelopard.jira import JiraError
from camelopard.mirror import (
    IssueMirror,
    detail_fields,
    issue_changes,
    name_people,
    run_background_sync,
    slim_history,
)
from tests.fakes import FakeJira


class Count(int):
    """A number as read from Jira's answer: equal to the one the loop counted, never the same object. Python
    keeps a single copy of its small numbers, and how far that goes changes between versions: a test relying
    on it would pass on one and fail on the next."""


class PagedJira(FakeJira):
    """Answers each search a page at a time, as Jira does: from startAt, at most maxResults issues."""

    def get_json(
            self,
            path,
            origin
    ):
        answer = super().get_json(
            path,
            origin
        )
        if path.startswith("rest/api/2/search"):
            query = parse_qs(urlsplit(path).query)
            start = int(query["startAt"][0])
            answer["issues"] = answer["issues"][start:start + int(query["maxResults"][0])]
            answer["total"] = Count(answer["total"])
        return answer


def numbered_issues(
        count,
        updated="2026-01-02T10:00:00.000+0100"
):
    return [{"key": f"ABC-{number}", "fields": {"updated": updated}} for number in range(1, count + 1)]

HISTORY = {
    "author": {
        "name": "alice",
        "displayName": "Alice",
        "emailAddress": "alice@example.com",
        "avatarUrls": {"16x16": "a16", "48x48": "a48"},
    },
    "created": "2026-01-02T10:00:00.000+0100",
    "items": [{"field": "status", "fromString": "À faire", "toString": "In Progress", "from": "1", "to": "3"}],
}


class SlimHistoryTest(unittest.TestCase):

    def test_keeps_only_what_the_detail_shows(self):
        self.assertEqual(
            slim_history(HISTORY),
            {
                "author": {"name": "alice", "displayName": "Alice", "avatarUrls": {"48x48": "a48"}},
                "created": "2026-01-02T10:00:00.000+0100",
                "items": [{"field": "status", "from": "À faire", "to": "In Progress"}],
            }
        )

    def test_missing_author(self):
        self.assertIsNone(slim_history({"items": []})["author"]["name"])


class DetailFieldsTest(unittest.TestCase):

    def test_without_custom_field(self):
        self.assertEqual(
            detail_fields({}),
            BASE_DETAIL_FIELDS
        )

    def test_custom_fields_deduplicated_and_sorted(self):
        self.assertEqual(
            detail_fields({"deliveredAt": "customfield_2", "developer": "customfield_1", "tester": "customfield_1"}),
            BASE_DETAIL_FIELDS + ",customfield_1,customfield_2"
        )


class IssueMirrorTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.jira = FakeJira([{"key": "ABC-1", "fields": {"summary": "An issue"}, "changelog": {"histories": [HISTORY]}}])

    def tearDown(self):
        self.directory.cleanup()

    def mirror(self, fields=BASE_DETAIL_FIELDS):
        return IssueMirror(
            self.directory.name,
            self.jira,
            42,
            fields
        )

    def searches(self):
        return [path for path in self.jira.paths if path.startswith("rest/api/2/search")]

    def jqls(self):
        return [parse_qs(urlsplit(path).query)["jql"][0] for path in self.searches()]

    def test_sync_writes_slimmed_copy(self):
        mirror = self.mirror()
        self.assertEqual(mirror.sync_board(), 1)
        entry = mirror.read("ABC-1")
        self.assertEqual(
            entry["data"]["fields"]["summary"],
            "An issue"
        )
        self.assertNotIn(
            "emailAddress",
            entry["data"]["changelog"]["histories"][0]["author"]
        )
        self.assertEqual(mirror.status()["issues"], 1)

    def test_missing_issue(self):
        self.assertIsNone(self.mirror().read("ABC-404"))

    def test_transitions_teach_the_workflow_without_being_copied(self):
        self.jira.issues[0]["fields"].update({"status": {"id": "1"}, "issuetype": {"id": "10"}})
        self.jira.issues[0]["transitions"] = [{"id": "12", "name": "Start", "to": {"id": "2"}}]
        self.jira.issues[0]["changelog"]["histories"].append(
            {"items": [{"field": "status", "from": "2", "fromString": "S2", "to": "5", "toString": "S5"}]}
        )
        mirror = self.mirror()
        mirror.sync_board()
        self.assertNotIn("transitions", mirror.read("ABC-1")["data"])
        self.assertEqual(
            mirror.workflows.route(
                "ABC/10",
                "0",
                "5",
                [{"to": {"id": "1"}}]
            ),
            ["1", "2", "5"]
        )

    def test_first_pass_full_then_incremental(self):
        mirror = self.mirror()
        mirror.sync_board()
        mirror.sync_board()
        first, second = self.jqls()
        self.assertNotIn("updated", first)
        self.assertIn("updated", second)

    def test_full_pass_once_a_day(self):
        mirror = self.mirror()
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_000):
            mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_000 + 25 * 3600):
            mirror.sync_board()
        self.assertNotIn("updated", self.jqls()[1])

    def test_changing_fields_forces_full_pass(self):
        self.mirror().sync_board()
        self.mirror(BASE_DETAIL_FIELDS + ",customfield_1").sync_board()
        self.assertNotIn("updated", self.jqls()[1])
        self.assertIn("customfield_1", self.searches()[1])

    def test_any_change_of_fields_forces_full_pass(self):
        self.mirror(BASE_DETAIL_FIELDS + ",customfield_2").sync_board()
        self.mirror(BASE_DETAIL_FIELDS + ",customfield_1").sync_board()
        self.assertNotIn("updated", self.jqls()[1])

    def test_a_day_exactly_after_the_full_pass_is_still_incremental(self):
        mirror = self.mirror()
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_000):
            mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_000 + FULL_SYNC_INTERVAL_S):
            mirror.sync_board()
        self.assertIn("updated", self.jqls()[1])

    def test_incremental_pass_looks_back_to_the_last_pass_with_an_overlap(self):
        # 61 minutes between the passes, plus the overlap that covers Jira's clock drift.
        mirror = self.mirror()
        with mock.patch("camelopard.mirror.time.time", return_value=3660):
            mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=7320):
            mirror.sync_board()
        self.assertEqual(
            self.jqls()[1],
            "sprint in (7) AND updated >= -64m"
        )

    def test_status_tells_when_the_copy_was_last_synced(self):
        mirror = self.mirror()
        self.assertEqual(
            (mirror.status()["syncedAt"], mirror.status()["fullSyncedAt"]),
            (None, None)
        )
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_000):
            mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=1_000_060):
            mirror.sync_board()
        self.assertEqual(
            (mirror.status()["syncedAt"], mirror.status()["fullSyncedAt"]),
            ("1970-01-12T13:47:40+00:00", "1970-01-12T13:46:40+00:00")
        )

    def test_full_pass_finding_nothing_new_does_not_reload_the_page(self):
        self.jira.issues[0]["fields"]["updated"] = "2026-01-02T10:00:00.000+0100"
        mirror = self.mirror()
        mirror.sync_board()
        changed_at = mirror.changed_at
        with mock.patch("camelopard.mirror.time.time", return_value=time.time() + 25 * 3600):
            self.assertEqual(mirror.sync_board(), 1)
        self.assertEqual(mirror.changed_at, changed_at)

    def test_board_read_a_page_at_a_time(self):
        self.jira = PagedJira(numbered_issues(6 * SEARCH_PAGE_SIZE))
        self.assertEqual(self.mirror().sync_board(), 6 * SEARCH_PAGE_SIZE)
        # Not one request more than the pages: the last one says the board is complete.
        self.assertEqual(
            [parse_qs(urlsplit(path).query)["startAt"] for path in self.searches()],
            [[str(page * SEARCH_PAGE_SIZE)] for page in range(6)]
        )

    def test_no_active_sprint(self):
        self.jira.sprints = []
        self.assertEqual(self.mirror().sync_board(), 0)
        self.assertEqual(self.searches(), [])

    def test_issue_sync(self):
        mirror = self.mirror(BASE_DETAIL_FIELDS + ",customfield_1")
        self.assertEqual(
            mirror.sync_issue("ABC-1")["key"],
            "ABC-1"
        )
        self.assertIn("customfield_1", self.jira.paths[-1])


class IncrementalPassTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.jira = FakeJira([
            {"key": "ABC-1", "fields": {"updated": "2026-01-02T10:00:00.000+0100"}},
            {"key": "ABC-2", "fields": {"updated": "2026-01-02T10:00:00.000+0100"}},
        ])
        self.mirror = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS
        )
        self.mirror.sync_board()
        self.jira.paths.clear()

    def tearDown(self):
        self.directory.cleanup()

    def queries(self):
        return [parse_qs(urlsplit(path).query) for path in self.jira.paths if path.startswith("rest/api/2/search")]

    def test_nothing_changed_costs_one_light_search(self):
        changed_at = self.mirror.changed_at
        self.assertEqual(self.mirror.sync_board(), 0)
        (light,) = self.queries()
        self.assertEqual(light["fields"], ["updated"])
        self.assertNotIn("expand", light)
        self.assertEqual(self.mirror.changed_at, changed_at)

    def test_only_changed_issues_are_fetched_whole(self):
        self.jira.issues[1] = {"key": "ABC-2", "fields": {"updated": "2026-01-02T11:00:00.000+0100", "summary": "New"}}
        # A minute later: still an incremental pass.
        later = time.time() + 60
        with mock.patch("camelopard.mirror.time.time", return_value=later):
            self.assertEqual(self.mirror.sync_board(), 1)
        light, whole = self.queries()
        self.assertEqual(whole["jql"], ["key in (ABC-2)"])
        self.assertIn("expand", whole)
        self.assertEqual(self.mirror.read("ABC-2")["data"]["fields"]["summary"], "New")
        self.assertEqual(self.mirror.changed_at, later)

    def test_recently_updated_issues(self):
        # 10:00 +0100 on 2026-01-02, then ABC-2 changes an hour later.
        ten = 1_767_344_400_000
        self.jira.issues[1] = {"key": "ABC-2", "fields": {"updated": "2026-01-02T11:00:00.000+0100"}}
        with mock.patch("camelopard.mirror.time.time", return_value=ten / 1000 + 60):
            self.assertEqual(self.mirror.recently_updated(15), {"ABC-1": ten, "ABC-2": ten})
        self.mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=ten / 1000 + 3600 + 60):
            self.assertEqual(self.mirror.recently_updated(15), {"ABC-2": ten + 3_600_000})

    def test_issues_checked_by_the_last_pass(self):
        with mock.patch("camelopard.mirror.time.time", return_value=1_800_000_000):
            self.mirror.sync_board()
        self.assertEqual(self.mirror.checked_at("ABC-1"), 1_800_000_000)
        self.assertIsNone(self.mirror.checked_at("ABC-404"))

    def test_labels_of_the_local_copy(self):
        self.assertEqual(self.mirror.labels(), {"ABC-1": [], "ABC-2": []})
        self.jira.issues[0] = {"key": "ABC-1", "fields": {"labels": ["front"], "updated": "2026-01-02T11:00:00.000+0100"}}
        self.mirror.sync_board()
        self.assertEqual(self.mirror.labels(), {"ABC-1": ["front"], "ABC-2": []})
        restarted = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS
        )
        self.assertEqual(restarted.labels()["ABC-1"], ["front"])

    def test_unreadable_copy_left_out_of_the_index(self):
        # A copy cut short (disk full, process killed) is skipped rather than failing every board refresh.
        (self.mirror._issues / "ABC-3.json").write_text(
            "{",
            encoding="utf-8"
        )
        restarted = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS
        )
        self.assertEqual(restarted.labels(), {"ABC-1": [], "ABC-2": []})
        self.assertEqual(set(restarted.reporters()), {"ABC-1", "ABC-2"})

    def test_reporters_of_the_local_copy(self):
        self.assertEqual(self.mirror.reporters(), {"ABC-1": None, "ABC-2": None})
        self.jira.issues[0] = {
            "key": "ABC-1",
            "fields": {
                "reporter": {
                    "name": "ada",
                    "displayName": "Ada Lovelace",
                    "avatarUrls": {"48x48": "https://jira/ada.png"},
                },
                "updated": "2026-01-02T11:00:00.000+0100",
            },
        }
        self.mirror.sync_board()
        self.assertEqual(self.mirror.reporters()["ABC-1"], {"login": "ada", "name": "Ada Lovelace", "avatar": "https://jira/ada.png"})

    def test_recently_updated_read_from_the_files_after_a_restart(self):
        ten = 1_767_344_400_000
        restarted = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS
        )
        with mock.patch("camelopard.mirror.time.time", return_value=ten / 1000 + 90):
            self.assertEqual(restarted.recently_updated(2), {"ABC-1": ten, "ABC-2": ten})
            self.assertEqual(restarted.recently_updated(1), {})
        self.assertEqual(self.jira.paths, [])

    def test_frequent_pass_reuses_the_active_sprints(self):
        self.mirror.sync_board(refresh_sprints=False)
        self.assertFalse([path for path in self.jira.paths if "/sprint?" in path])
        self.mirror.sync_board()
        self.assertTrue([path for path in self.jira.paths if "/sprint?" in path])

    def test_a_longer_watch_interval_vouches_longer_for_the_copies(self):
        mirror = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS,
            120
        )
        self.assertEqual(mirror.watch_interval_s, 120)
        self.assertEqual(mirror.checked_fresh_s, 120 + CHECKED_MARGIN_S)

    def test_watched_until_the_page_stops_asking(self):
        self.assertFalse(self.mirror.watched())
        with mock.patch("camelopard.mirror.time.monotonic", return_value=1000):
            self.mirror.watch()
            self.assertTrue(self.mirror.watched())
        with mock.patch("camelopard.mirror.time.monotonic", return_value=1030):
            self.assertTrue(self.mirror.watched())
        with mock.patch("camelopard.mirror.time.monotonic", return_value=1000 + WATCH_TTL_S):
            self.assertFalse(self.mirror.watched())
        with mock.patch("camelopard.mirror.time.monotonic", return_value=3000):
            self.assertFalse(self.mirror.watched())

    def test_issues_stay_checked_until_the_next_full_pass(self):
        # An incremental pass vouches for what it rewrote and keeps what the full pass found; the next full
        # pass drops an issue that left the sprints.
        self.jira.issues[1] = {"key": "ABC-2", "fields": {"updated": "2026-01-02T11:00:00.000+0100"}}
        later = time.time() + 60
        with mock.patch("camelopard.mirror.time.time", return_value=later):
            self.mirror.sync_board()
        self.assertEqual(
            (self.mirror.checked_at("ABC-1"), self.mirror.checked_at("ABC-2")),
            (later, later)
        )
        del self.jira.issues[0]
        with mock.patch("camelopard.mirror.time.time", return_value=later + 25 * 3600):
            self.mirror.sync_board()
        self.assertEqual(
            (self.mirror.checked_at("ABC-1"), self.mirror.checked_at("ABC-2")),
            (None, later + 25 * 3600)
        )

    def test_full_pass_reads_the_active_sprints_even_when_frequent(self):
        self.jira.sprints = [{"id": 8}]
        with mock.patch("camelopard.mirror.time.time", return_value=time.time() + 25 * 3600):
            self.mirror.sync_board(refresh_sprints=False)
        (jql,) = [query["jql"][0] for query in self.queries()]
        self.assertEqual(jql, "sprint in (8)")

    def test_more_changed_issues_than_a_page_are_fetched_in_pages(self):
        self.jira = PagedJira(numbered_issues(SEARCH_PAGE_SIZE + 1))
        self.mirror = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS
        )
        self.mirror.sync_board()
        self.jira.paths.clear()
        self.jira.issues = numbered_issues(
            SEARCH_PAGE_SIZE + 1,
            "2026-01-02T11:00:00.000+0100"
        )
        with mock.patch("camelopard.mirror.time.time", return_value=time.time() + 60):
            self.assertEqual(self.mirror.sync_board(), SEARCH_PAGE_SIZE + 1)
        whole = [query["jql"][0] for query in self.queries() if query["jql"][0].startswith("key in (")]
        self.assertEqual(
            [len(jql.split(",")) for jql in whole],
            [SEARCH_PAGE_SIZE, 1]
        )

    def test_recently_updated_counts_whole_minutes(self):
        ten = 1_767_344_400_000
        with mock.patch("camelopard.mirror.time.time", return_value=ten / 1000 + 15 * 60):
            self.assertEqual(self.mirror.recently_updated(15), {"ABC-1": ten, "ABC-2": ten})
        with mock.patch("camelopard.mirror.time.time", return_value=ten / 1000 + 15 * 60 + 1):
            self.assertEqual(self.mirror.recently_updated(15), {})


class ActivityTest(unittest.TestCase):
    # 2026-01-02 10:00 +0100.
    TEN = 1_767_344_400_000

    ISSUE = {
        "key": "ABC-1",
        "fields": {
            "summary": "Login",
            "updated": "2026-01-02T11:00:00.000+0100",
            "assignee": {"name": "bob", "displayName": "Bob", "emailAddress": "bob@example.com"},
            "comment": {"comments": [
                {"author": {"name": "carol", "displayName": "Carol"}, "created": "2026-01-02T09:00:00.000+0100", "body": "Old"},
                {"author": {"name": "carol", "displayName": "Carol"}, "created": "2026-01-02T11:00:00.000+0100", "body": "Fixed\n  on   test"},
            ]},
        },
        "changelog": {"histories": [
            HISTORY,
            {
                "author": {"name": "alice", "displayName": "Alice"},
                "created": "2026-01-02T10:30:00.000+0100",
                "items": [
                    {"field": "status", "fromString": "In Progress", "toString": "Review"},
                    {"field": "assignee", "fromString": "Alice", "toString": "Bob"},
                    {"field": "description", "fromString": "a", "toString": "b"},
                ],
            },
        ]},
    }

    def test_changes_since(self):
        changes = issue_changes(
            slimmed(self.ISSUE),
            self.TEN + 1
        )
        self.assertEqual(
            [(change["kind"], change.get("from"), change.get("to"), change.get("text")) for change in changes],
            [
                ("status", "In Progress", "Review", None),
                ("assignee", "Alice", "Bob", None),
                ("comment", None, None, "Fixed on test"),
            ]
        )
        self.assertEqual(changes[0]["author"], {"name": "alice", "displayName": "Alice"})
        self.assertEqual(changes[0]["at"], self.TEN + 1_800_000)

    def test_long_comment_shortened(self):
        issue = slimmed(self.ISSUE)
        issue["fields"]["comment"]["comments"][1]["body"] = "x" * 1000
        (*_, comment) = issue_changes(
            issue,
            self.TEN
        )
        self.assertEqual(len(comment["text"]), ACTIVITY_COMMENT_LENGTH)
        self.assertTrue(comment["text"].endswith("…"))

    def test_comment_of_the_longest_length_kept_whole(self):
        issue = slimmed(self.ISSUE)
        issue["fields"]["comment"]["comments"][1]["body"] = "x" * ACTIVITY_COMMENT_LENGTH
        (*_, comment) = issue_changes(
            issue,
            self.TEN
        )
        self.assertEqual(comment["text"], "x" * ACTIVITY_COMMENT_LENGTH)

    def test_comment_made_at_the_very_start_included(self):
        changes = issue_changes(
            slimmed(self.ISSUE),
            self.TEN + 3_600_000
        )
        self.assertEqual(
            [(change["kind"], change["at"]) for change in changes],
            [("comment", self.TEN + 3_600_000)]
        )

    def test_changes_without_a_readable_date_left_out(self):
        issue = {
            "fields": {"comment": {"comments": [
                {"created": "yesterday", "body": "Unreadable"},
                {"created": "2026-01-02T11:00:00.000+0100", "body": "Kept"},
            ]}},
            "changelog": {"histories": [
                {"items": [{"field": "status", "from": "A", "to": "B"}]},
                {"created": "2026-01-02", "items": [{"field": "status", "from": "B", "to": "C"}]},
            ]},
        }
        self.assertEqual(
            [change.get("text") for change in issue_changes(
                issue,
                self.TEN
            )],
            ["Kept"]
        )

    def test_most_recently_active_issue_first(self):
        # ABC-1 started first and was active last: only its last change counts.
        def moved(
                key,
                minutes
        ):
            return {
                "key": key,
                "fields": {"updated": "2026-01-02T10:06:00.000+0100"},
                "changelog": {"histories": [
                    {
                        "author": {"name": "alice"},
                        "created": f"2026-01-02T10:0{minute}:00.000+0100",
                        "items": [{"field": "status", "fromString": "A", "toString": "B"}],
                    }
                    for minute in minutes
                ]},
            }

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        mirror = IssueMirror(
            directory.name,
            FakeJira([
                moved(
                    "ABC-1",
                    [1, 2, 6]
                ),
                moved(
                    "ABC-2",
                    [3, 4, 5]
                ),
            ]),
            42,
            BASE_DETAIL_FIELDS
        )
        mirror.sync_board()
        self.assertEqual(
            [issue["key"] for issue in mirror.activity(self.TEN)],
            ["ABC-1", "ABC-2"]
        )

    def test_activity_of_the_local_copy(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        quiet = {"key": "ABC-2", "fields": {"updated": "2026-01-02T08:00:00.000+0100"}}
        jira = FakeJira([self.ISSUE, quiet])
        mirror = IssueMirror(
            directory.name,
            jira,
            42,
            BASE_DETAIL_FIELDS
        )
        mirror.sync_board()
        jira.paths.clear()
        (issue,) = mirror.activity(self.TEN)
        self.assertEqual(issue["key"], "ABC-1")
        self.assertEqual(issue["assignee"], {"name": "bob", "displayName": "Bob"})
        self.assertEqual(len(issue["changes"]), 4)
        self.assertEqual(mirror.activity(self.TEN + 7_200_000), [])
        self.assertEqual(jira.paths, [])

    def test_issue_updated_without_a_shown_change_is_left_out(self):
        # Only a description edit: the issue counts as updated, yet has nothing the activity shows.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        edited = {
            "key": "ABC-3",
            "fields": {"updated": "2026-01-02T11:00:00.000+0100"},
            "changelog": {"histories": [{
                "author": {"name": "alice"},
                "created": "2026-01-02T11:00:00.000+0100",
                "items": [{"field": "description", "fromString": "a", "toString": "b"}],
            }]},
        }
        mirror = IssueMirror(
            directory.name,
            FakeJira([edited, self.ISSUE]),
            42,
            BASE_DETAIL_FIELDS
        )
        mirror.sync_board()
        self.assertEqual(mirror.recently_updated(10 ** 9).keys(), {"ABC-1", "ABC-3"})
        self.assertEqual([issue["key"] for issue in mirror.activity(self.TEN)], ["ABC-1"])


class StopLoop(Exception):
    pass


class LoopMirror:
    """Stands in for IssueMirror in the background loop: each pass takes pass_s on the fake clock and returns
    the next of results (a count, or an exception to raise)."""

    def __init__(
            self,
            clock,
            results,
            watched,
            watch_interval_s=30
    ):
        self.clock = clock
        self.results = list(results)
        self.watched_answers = list(watched)
        self.watch_interval_s = watch_interval_s
        self.passes = []
        self.pass_s = 1.5

    def watched(self):
        return self.watched_answers.pop(0)

    def sync_board(self, refresh_sprints=True):
        self.passes.append(refresh_sprints)
        self.clock.now += self.pass_s
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class Clock:
    """time.monotonic and time.sleep of the loop: sleeping moves the clock, and the sleeps-th sleep ends the
    loop."""

    def __init__(self, sleeps):
        self.now = 1000.0
        self.sleeps = sleeps
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if len(self.slept) == self.sleeps:
            raise StopLoop


class BackgroundSyncTest(unittest.TestCase):

    def run_loop(
            self,
            mirror,
            clock,
            interval_s,
            quiet=False
    ):
        output = io.StringIO()
        with mock.patch("camelopard.mirror.time.monotonic", lambda: clock.now), mock.patch(
                "camelopard.mirror.time.sleep",
                clock.sleep
        ), contextlib.redirect_stdout(output), self.assertRaises(StopLoop):
            run_background_sync(
                mirror,
                interval_s,
                quiet
            )
        return output.getvalue().splitlines()

    def test_regular_passes_refresh_the_sprints_and_are_logged(self):
        clock = Clock(sleeps=2)
        mirror = LoopMirror(
            clock,
            results=[3, 0],
            watched=[]
        )
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=10
        )
        self.assertEqual(mirror.passes, [True, True])
        self.assertEqual(lines, ["[mirror] 3 issue(s) synced in 1.5 s", "[mirror] 0 issue(s) synced in 1.5 s"])
        self.assertEqual(clock.slept, [10, 10])

    def test_between_regular_passes_only_a_watched_board_is_synced(self):
        # interval 100 s, watch every 30 s, 1.5 s a pass: wakes at 0 (regular), 31.5 (unwatched: skipped),
        # 61.5 (watched), 93 (watched), then 124.5 (regular: the interval elapsed).
        clock = Clock(sleeps=5)
        mirror = LoopMirror(
            clock,
            results=[1, 0, 2, 4],
            watched=[False, True, True]
        )
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=100
        )
        self.assertEqual(mirror.passes, [True, False, False, True])
        self.assertEqual(clock.slept, [30, 30, 30, 30, 30])
        # A frequent pass that found nothing stays silent.
        self.assertEqual(
            lines,
            [
                "[mirror] 1 issue(s) synced in 1.5 s",
                "[mirror] 2 issue(s) synced in 1.5 s",
                "[mirror] 4 issue(s) synced in 1.5 s",
            ]
        )
        self.assertEqual(mirror.watched_answers, [])

    def test_the_regular_interval_counts_from_the_last_regular_pass(self):
        # interval 60 s, watch every 30 s: the frequent pass at 30 s must not push back the regular one at 60 s.
        clock = Clock(sleeps=3)
        mirror = LoopMirror(
            clock,
            results=[0, 0, 0],
            watched=[True]
        )
        mirror.pass_s = 0
        self.run_loop(
            mirror,
            clock,
            interval_s=60
        )
        self.assertEqual(mirror.passes, [True, False, True])

    def test_a_loop_started_just_after_boot_keeps_its_rhythm(self):
        # The monotonic clock counts from the boot: a launch at startup sees it near zero.
        clock = Clock(sleeps=3)
        clock.now = 1.0
        mirror = LoopMirror(
            clock,
            results=[2, 0, 1],
            watched=[True]
        )
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=60
        )
        self.assertEqual(mirror.passes, [True, False, True])
        self.assertEqual(lines, ["[mirror] 2 issue(s) synced in 1.5 s", "[mirror] 1 issue(s) synced in 1.5 s"])

    def test_quiet_logs_no_pass(self):
        clock = Clock(sleeps=2)
        mirror = LoopMirror(
            clock,
            results=[3, 5],
            watched=[True]
        )
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=60,
            quiet=True
        )
        self.assertEqual(mirror.passes, [True, False])
        self.assertEqual(lines, [])

    def test_failed_pass_is_logged_and_the_loop_goes_on(self):
        failures = [
            OSError("network down"),
            http.client.RemoteDisconnected("closed"),
            JiraError("HTTP 503"),
            ValueError("bad JSON"),
            KeyError("issues"),
        ]
        clock = Clock(sleeps=len(failures) + 1)
        mirror = LoopMirror(
            clock,
            results=[*failures, 2],
            watched=[]
        )
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=1,
            quiet=True
        )
        # Even quiet, a failure is reported: the board would otherwise go stale without a word.
        self.assertEqual(
            lines,
            [
                "[mirror] sync failed: network down",
                "[mirror] sync failed: closed",
                "[mirror] sync failed: HTTP 503",
                "[mirror] sync failed: bad JSON",
                "[mirror] sync failed: 'issues'",
            ]
        )
        self.assertEqual(len(mirror.passes), len(failures) + 1)
        self.assertEqual(clock.slept, [1] * (len(failures) + 1))

    def test_a_refused_pass_waits_as_long_as_jira_asks(self):
        # A pass every 10 s: Jira's wait outlasts the pause, is shorter than it, is missing, or is longer than
        # the server accepts.
        failures = [
            JiraError("Jira 429 on rest/api/2/search/jql", 120),
            JiraError("Jira 429 on rest/api/2/search/jql", 2),
            JiraError("Jira 429 on rest/api/2/search/jql"),
            JiraError("Jira 429 on rest/api/2/search/jql", 10 ** 6),
        ]
        clock = Clock(sleeps=len(failures) + 1)
        mirror = LoopMirror(
            clock,
            results=[*failures, 1],
            watched=[]
        )
        mirror.watch_interval_s = 10
        lines = self.run_loop(
            mirror,
            clock,
            interval_s=10,
            quiet=True
        )
        self.assertEqual(clock.slept, [120, 10, 10, MAX_RETRY_AFTER_S, 10])
        self.assertEqual(lines, ["[mirror] sync failed: Jira 429 on rest/api/2/search/jql"] * len(failures))

    def test_other_errors_end_the_loop(self):
        clock = Clock(sleeps=10)
        mirror = LoopMirror(
            clock,
            results=[RuntimeError("bug")],
            watched=[]
        )
        with mock.patch("camelopard.mirror.time.monotonic", lambda: clock.now), self.assertRaises(RuntimeError):
            run_background_sync(
                mirror,
                60,
                False
            )
        self.assertEqual(clock.slept, [])


def slimmed(issue):
    return {**issue, "changelog": {"histories": [slim_history(history) for history in issue["changelog"]["histories"]]}}


class CloudJira(FakeJira):
    """Jira Cloud's search: rest/api/2/search is gone, rest/api/2/search/jql pages with a token."""

    PAGE = 2
    # Pages to answer, in order, instead of paging through the issues.
    pages = None

    def get_json(
            self,
            path,
            origin
    ):
        if path.startswith("rest/api/2/search?"):
            raise AssertionError("Cloud has no rest/api/2/search")
        if path.startswith("rest/api/2/search/jql?"):
            self.paths.append(path)
            if self.pages is not None:
                # A page given by the test; asking for one more fails it.
                return self.pages.pop(0)
            token = parse_qs(urlsplit(path).query).get("nextPageToken", ["0"])[0]
            start = int(token)
            end = start + self.PAGE
            page = {"issues": [dict(issue) for issue in self.issues[start:end]], "isLast": end >= len(self.issues)}
            if not page["isLast"]:
                page["nextPageToken"] = str(end)
            return page
        return super().get_json(
            path,
            origin
        )


class CloudMirrorTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        user = {"accountId": "557058:abc", "displayName": "Alice", "avatarUrls": {"48x48": "a48"}}
        self.jira = CloudJira([
            {
                "key": f"ABC-{n}",
                "fields": {"summary": "An issue", "updated": "2026-01-02T10:00:00.000+0100", "assignee": dict(user), "reporter": dict(user)},
                "changelog": {"histories": [{**HISTORY, "author": dict(user)}]},
            }
            for n in range(1, 6)
        ])
        self.mirror = IssueMirror(
            self.directory.name,
            self.jira,
            42,
            BASE_DETAIL_FIELDS,
            cloud=True
        )

    def test_full_sync_follows_the_page_tokens(self):
        self.assertEqual(self.mirror.sync_board(), 5)
        searches = [path for path in self.jira.paths if path.startswith("rest/api/2/search/jql?")]
        self.assertEqual(len(searches), 3)
        self.assertNotIn("nextPageToken", searches[0])
        self.assertIn("nextPageToken=2", searches[1])
        self.assertIn("nextPageToken=4", searches[2])
        self.assertIn(f"&fields={BASE_DETAIL_FIELDS}&", searches[0])

    def test_search_stops_at_the_last_page_whatever_else_it_says(self):
        issue = self.jira.issues[0]
        for page in (
            # No isLast: taken as the last page, a token or not, rather than asking for pages forever.
            {"issues": [issue], "nextPageToken": "t"},
            # Nothing found: there is nothing after, whatever isLast says.
            {"issues": [], "isLast": False, "nextPageToken": "t"},
            # The last page, though it carries a token.
            {"issues": [issue], "isLast": True, "nextPageToken": "t"},
        ):
            with self.subTest(page=page):
                self.jira.pages = [page]
                self.jira.paths.clear()
                self.mirror.sync_board()
                self.assertEqual(
                    len([path for path in self.jira.paths if path.startswith("rest/api/2/search/jql?")]),
                    1
                )

    def test_people_are_named_by_their_account_id(self):
        self.mirror.sync_board()
        entry = self.mirror.read("ABC-1")
        self.assertEqual(entry["data"]["fields"]["assignee"]["name"], "557058:abc")
        self.assertEqual(entry["data"]["changelog"]["histories"][0]["author"]["name"], "557058:abc")
        self.assertEqual(self.mirror.reporters()["ABC-1"]["login"], "557058:abc")

    def test_a_server_login_is_left_alone(self):
        self.assertEqual(
            name_people({"assignee": {"name": "alice", "accountId": "x"}}),
            {"assignee": {"name": "alice", "accountId": "x"}}
        )
