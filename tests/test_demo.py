"""The demo's fake Jira, read by Camelopard's own client and local copy: when Camelopard reads something new from Jira,
these tests say whether the demo still serves it."""
import json
import random
import re
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from camelopard.jira import JiraClient, JiraError
from camelopard.meter import RequestMeter
from camelopard.mirror import IssueMirror, detail_fields
from camelopard.upstream import UpstreamPool
from camelopard.workflow import workflow_of

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "demo")
)
import run  # noqa: E402
from fakejira import cloud as cloud_dialect  # noqa: E402
from fakejira import server as fakejira  # noqa: E402
from fakejira.board import Board  # noqa: E402

dataset = run.load(run.DEFAULT_SCENARIO)

DAY_MS = 24 * 3600 * 1000


class DemoJiraTest(unittest.TestCase):

    def setUp(self):
        self.jira = fakejira.FakeJiraServer(
            0,
            dataset
        )
        self.jira.quiet = True
        # A short poll: shutdown() waits for it, at the end of every test.
        threading.Thread(
            target=self.jira.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True
        ).start()
        self.addCleanup(self.jira.server_close)
        self.addCleanup(self.jira.shutdown)
        self.upstream = UpstreamPool(RequestMeter())
        self.client = JiraClient(
            self.jira.base_url,
            "demo",
            self.upstream
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mirror = IssueMirror(
            directory.name,
            self.client,
            dataset.BOARD_ID,
            detail_fields(dataset.FIELDS)
        )

    def get(self, path):
        return self.client.get_json(
            path,
            "test"
        )

    def write(
            self,
            method,
            path,
            payload
    ):
        status, body, _ = self.upstream.request(
            method,
            f"{self.jira.base_url}/{path}",
            {"Authorization": "Bearer demo", "Content-Type": "application/json"},
            "test",
            json.dumps(payload).encode()
        )
        return status, json.loads(body) if body else None

    def board_keys(self):
        board = self.get(f"rest/greenhopper/1.0/xboard/work/allData.json?rapidViewId={dataset.BOARD_ID}")
        return [issue["key"] for issue in board["issuesData"]["issues"]]

    def test_full_sync_copies_every_issue_with_its_history(self):
        self.assertEqual(self.mirror.sync_board(), len(dataset.ISSUES))
        entry = self.mirror.read("FOL-101")
        self.assertIn("changelog", entry["data"])
        self.assertIn("description", entry["data"]["renderedFields"])

    def test_history_feeds_the_activity_and_the_stand_up(self):
        self.mirror.sync_board()
        # A week back: it holds working days whenever the tests run, where three days back from a Monday
        # evening only reach the weekend, when nobody comments.
        activity = self.mirror.activity(int(time.time() * 1000) - 7 * DAY_MS)
        kinds = {change["kind"] for issue in activity for change in issue["changes"]}
        self.assertEqual(kinds, {"status", "assignee", "comment"})

    def test_workflow_learned_from_the_issues_leads_from_to_do_to_done(self):
        self.mirror.sync_board()
        issue = self.get("rest/api/2/issue/FOL-101?fields=status,issuetype&expand=transitions")
        self.assertEqual(
            self.mirror.workflows.route(
                workflow_of(issue),
                "1",
                dataset.DONE_STATUS,
                issue["transitions"]
            ),
            list(dataset.MAIN_LINE[1:])
        )

    def test_incremental_sync_fetches_only_what_changed(self):
        self.mirror.sync_board()
        self.jira.board.comment(
            "FOL-103",
            "bruno",
            "Looking into it."
        )
        self.assertEqual(self.mirror.sync_board(refresh_sprints=False), 1)

    def test_board_quick_filter_asked_to_jira(self):
        board = self.get("rest/greenhopper/1.0/xboard/work/allData.json?rapidViewId=1&activeQuickFilters=3")
        types = {issue["typeName"] for issue in board["issuesData"]["issues"]}
        self.assertEqual(types, {"Bug"})
        bruno = next(f["id"] for f in dataset.QUICK_FILTERS if f["name"] == "Bruno")
        board = self.get(f"rest/greenhopper/1.0/xboard/work/allData.json?rapidViewId=1&activeQuickFilters={bruno}")
        self.assertEqual({issue["assignee"] for issue in board["issuesData"]["issues"]}, {"bruno"})

    def test_planned_sprints_are_off_the_board_but_in_the_agile_api(self):
        planned = self.get(f"rest/agile/1.0/board/{dataset.BOARD_ID}/sprint?state=future")["values"]
        self.assertEqual([sprint["id"] for sprint in planned], [sprint for sprint, _ in dataset.FUTURE_SPRINTS])
        self.assertNotIn("startDate", planned[1])
        board = set(self.board_keys())
        page = self.get(f"rest/agile/1.0/board/1/sprint/{planned[0]['id']}/issue?fields=epic,status&maxResults=50&startAt=0")
        keys = {issue["key"] for issue in page["issues"]}
        self.assertTrue(keys)
        self.assertFalse(keys & board)
        self.assertTrue(any(issue["fields"]["epic"] for issue in page["issues"]))
        bugs = self.get(f"rest/agile/1.0/board/1/sprint/{planned[0]['id']}/issue?fields=issuetype&jql=issuetype%20%3D%20Bug")
        self.assertEqual({issue["fields"]["issuetype"]["name"] for issue in bugs["issues"]}, {"Bug"})

    def test_labels_page_and_people(self):
        page = self.get(f"rest/agile/1.0/board/1/sprint/{dataset.SPRINT_ID}/issue?fields=labels&maxResults=50&startAt=0")
        self.assertEqual(page["total"], len(dataset.ISSUES))
        self.assertEqual(set(page["issues"][0]["fields"]), {"labels"})
        self.assertEqual(self.get("rest/api/2/myself")["name"], dataset.ME)
        found = self.get("rest/api/2/user/assignable/search?issueKey=FOL-101&username=okaf")
        self.assertEqual([user["name"] for user in found], ["grace"])

    def test_transition_applies_only_from_the_current_status(self):
        self.assertEqual(self.write("POST", "rest/api/2/issue/FOL-101/transitions", {"transition": {"id": "71"}})[0], 400)
        self.assertEqual(self.write("POST", "rest/api/2/issue/FOL-101/transitions", {"transition": {"id": "11"}})[0], 204)
        issue = self.get("rest/api/2/issue/FOL-101?expand=changelog")
        self.assertEqual(issue["fields"]["status"]["name"], "In Progress")
        self.assertEqual(issue["changelog"]["histories"][-1]["author"]["name"], dataset.ME)

    def test_rank_and_assignee(self):
        keys = self.board_keys()
        self.assertEqual(self.write("PUT", "rest/agile/1.0/issue/rank", {"issues": [keys[2]], "rankBeforeIssue": keys[0]})[0], 204)
        self.assertEqual(self.board_keys()[:3], [keys[2], keys[0], keys[1]])
        status, body = self.write("PUT", "rest/api/2/issue/FOL-101/assignee", {"name": "nobody"})
        self.assertEqual(status, 400)
        self.assertIn("assignee", body["errors"])
        self.assertEqual(self.write("PUT", "rest/api/2/issue/FOL-101/assignee", {"name": "emma"})[0], 204)
        self.assertEqual(self.get("rest/api/2/issue/FOL-101?fields=assignee")["fields"]["assignee"]["name"], "emma")

    def backlog_sections(self):
        """Keys per section of Jira's backlog page, in rank order: the sprints not closed, then None, the backlog."""
        page = self.get(f"rest/greenhopper/1.0/xboard/plan/backlog/data.json?rapidViewId={dataset.BOARD_ID}")
        sprint_of = {issue: sprint["id"] for sprint in page["sprints"] for issue in sprint["issuesIds"]}
        sections = {sprint["id"]: [] for sprint in page["sprints"]}
        sections[None] = []
        for issue in page["issues"]:
            sections[sprint_of.get(issue["id"])].append(issue["key"])
        return sections

    def test_backlog_page_lists_the_sprints_not_closed_then_the_backlog(self):
        page = self.get(f"rest/greenhopper/1.0/xboard/plan/backlog/data.json?rapidViewId={dataset.BOARD_ID}")
        self.assertEqual(
            [(sprint["id"], sprint["state"]) for sprint in page["sprints"]],
            [(dataset.SPRINT_ID, "ACTIVE")] + [(sprint, "FUTURE") for sprint, _ in dataset.FUTURE_SPRINTS]
        )
        # Only the next sprint has its dates set.
        self.assertIn("startDate", page["sprints"][1])
        self.assertNotIn("startDate", page["sprints"][2])
        self.assertIn(str(page["issues"][0]["epicId"]), page["entityData"]["epics"])
        sections = self.backlog_sections()
        self.assertEqual(sections[dataset.SPRINT_ID], self.board_keys())
        self.assertEqual(len(sections[None]), len(dataset.BACKLOG_ISSUES))
        labels = self.get(f"rest/agile/1.0/board/{dataset.BOARD_ID}/backlog?fields=labels&maxResults=50&startAt=0")
        self.assertEqual([issue["key"] for issue in labels["issues"]], sections[None])
        self.assertEqual(set(labels["issues"][0]["fields"]), {"labels"})
        bugs = self.get(f"rest/agile/1.0/board/{dataset.BOARD_ID}/backlog?fields=issuetype&jql=issuetype%20%3D%20Bug")
        self.assertEqual({issue["fields"]["issuetype"]["name"] for issue in bugs["issues"]}, {"Bug"})
        self.assertLess(bugs["total"], labels["total"])

    def test_an_issue_moves_to_a_sprint_and_back_to_the_backlog(self):
        planned = dataset.FUTURE_SPRINTS[0][0]
        before = self.backlog_sections()
        # Carried over: the closed sprint it went through stays in its field.
        carried = next(
            issue["key"] for issue in self.jira.board.issues
            if issue["sprints"] == [dataset.PREVIOUS_SPRINT_ID, dataset.SPRINT_ID]
        )
        self.assertEqual(self.write("POST", f"rest/agile/1.0/sprint/{planned}/issue", {"issues": [carried]})[0], 204)
        self.assertNotIn(carried, self.board_keys())
        self.assertIn(carried, self.backlog_sections()[planned])
        issue = self.get(f"rest/api/2/issue/{carried}?expand=changelog")
        sprints = issue["fields"][dataset.FIELDS["sprints"]]
        self.assertEqual([re.search(r"\bid=(\d+)", sprint).group(1) for sprint in sprints], [str(dataset.PREVIOUS_SPRINT_ID), str(planned)])
        moved = issue["changelog"]["histories"][-1]
        self.assertEqual(moved["author"]["name"], dataset.ME)
        self.assertEqual(
            (moved["items"][0]["field"], moved["items"][0]["toString"]),
            ("Sprint", f"{dataset.PREVIOUS_SPRINT_NAME}, {dataset.FUTURE_SPRINTS[0][1]}")
        )
        self.assertEqual(self.write("POST", "rest/agile/1.0/backlog/issue", {"issues": [carried]})[0], 204)
        self.assertIn(carried, self.backlog_sections()[None])
        # Out of the backlog into the active sprint, ranked next to a neighbour: it shows on the board there.
        waiting = before[None][0]
        first = self.board_keys()[0]
        self.assertEqual(self.write("POST", f"rest/agile/1.0/sprint/{dataset.SPRINT_ID}/issue", {"issues": [waiting]})[0], 204)
        self.assertEqual(self.write("PUT", "rest/agile/1.0/issue/rank", {"issues": [waiting], "rankBeforeIssue": first})[0], 204)
        self.assertEqual(self.board_keys()[:2], [waiting, first])
        status, body = self.write("POST", f"rest/agile/1.0/sprint/{dataset.PREVIOUS_SPRINT_ID}/issue", {"issues": [waiting]})
        self.assertEqual((status, body["errorMessages"]), (400, ["Sprint does not exist."]))

    def test_simulated_colleagues_never_act_as_the_viewer(self):
        rng = random.Random(1)
        for _ in range(40):
            self.jira.board.simulate(rng)
        authors = {
            history["author"]
            for issue in self.jira.board.issues
            for history in issue["histories"]
            if history["created"].timestamp() > time.time() - 60
        }
        self.assertTrue(authors)
        self.assertNotIn(dataset.ME, authors)


class DemoScenariosTest(unittest.TestCase):
    """What every scenario must give Camelopard, whatever its board:
    the tests above only know the default one."""

    def serve(self, scenario):
        jira = fakejira.FakeJiraServer(
            0,
            scenario
        )
        jira.quiet = True
        threading.Thread(
            target=jira.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True
        ).start()
        self.addCleanup(jira.server_close)
        self.addCleanup(jira.shutdown)
        client = JiraClient(
            jira.base_url,
            "demo",
            UpstreamPool(RequestMeter())
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        mirror = IssueMirror(
            directory.name,
            client,
            scenario.BOARD_ID,
            detail_fields(scenario.FIELDS)
        )
        return jira, client, mirror

    def test_every_scenario_syncs_and_walks_its_workflow(self):
        for name in run.scenarios():
            with self.subTest(name):
                scenario = run.load(name)
                jira, client, mirror = self.serve(scenario)
                self.assertEqual(mirror.sync_board(), len(scenario.ISSUES))
                first = next(issue["key"] for issue in jira.board.issues if issue["status"] == scenario.MAIN_LINE[0])
                issue = client.get_json(
                    f"rest/api/2/issue/{first}?fields=status,issuetype&expand=transitions",
                    "test"
                )
                self.assertEqual(
                    mirror.workflows.route(
                        workflow_of(issue),
                        scenario.MAIN_LINE[0],
                        scenario.DONE_STATUS,
                        issue["transitions"]
                    ),
                    list(scenario.MAIN_LINE[1:])
                )

    def test_every_scenario_has_a_backlog_out_of_its_sprints(self):
        for name in run.scenarios():
            with self.subTest(name):
                scenario = run.load(name)
                board = Board(
                    "http://jira.test",
                    scenario
                )
                page = board.backlog_data()
                planned = {issue for sprint in page["sprints"] for issue in sprint["issuesIds"]}
                waiting = [issue for issue in page["issues"] if issue["id"] not in planned]
                self.assertEqual(len(waiting), len(scenario.BACKLOG_ISSUES))
                self.assertTrue(waiting)
                self.assertEqual({issue["statusId"] for issue in waiting}, {scenario.MAIN_LINE[0]})
                # The agile API gives the same issues, by pages.
                listed = board.sprint_issues(
                    None,
                    {"labels"},
                    "",
                    0,
                    len(waiting) + 1
                )
                self.assertEqual([issue["key"] for issue in listed["issues"]], [issue["key"] for issue in waiting])

    def test_every_quick_filter_is_understood(self):
        for name in run.scenarios():
            scenario = run.load(name)
            board = Board(
                "http://jira.test",
                scenario
            )
            for quick_filter in scenario.QUICK_FILTERS:
                with self.subTest(name, filter=quick_filter["name"]):
                    shown = board.all_data(str(quick_filter["id"]))["issuesData"]["issues"]
                    # A query the fake Jira does not understand lets every issue through.
                    self.assertLess(len(shown), len(scenario.ISSUES))

    def test_colleagues_never_act_as_the_viewer(self):
        for name in run.scenarios():
            with self.subTest(name):
                scenario = run.load(name)
                board = Board(
                    "http://jira.test",
                    scenario
                )
                rng = random.Random(1)
                for _ in range(60):
                    board.simulate(rng)
                authors = {
                    history["author"]
                    for issue in board.issues
                    for history in issue["histories"]
                    if history["created"].timestamp() > time.time() - 60
                }
                self.assertTrue(authors)
                self.assertNotIn(scenario.ME, authors)


class DemoContentTest(unittest.TestCase):

    def test_same_content_whatever_the_start_time(self):
        """Screenshots taken on different days show the same issues, people and comments: only the dates
        move with the start of the demo."""

        def content(now):
            return [
                (
                    issue["key"],
                    issue["status"],
                    issue["assignee"],
                    issue["reporter"],
                    [(comment["author"], comment["body"]) for comment in issue["comments"]],
                    sorted((history["author"], history["items"][0]["toString"] or "") for history in issue["histories"]),
                )
                for issue in Board(
                    "http://jira.test",
                    dataset,
                    now
                ).issues
            ]

        morning = datetime.now().astimezone().replace(hour=9, minute=30)
        for later in (timedelta(hours=10), timedelta(days=1, hours=5), timedelta(days=4)):
            self.assertEqual(content(morning), content(morning + later))


class CloudDemoJiraTest(unittest.TestCase):
    """The fake Jira speaking as Jira Cloud, read by Camelopard's client and local copy in Cloud mode."""

    def setUp(self):
        self.jira = fakejira.FakeJiraServer(
            0,
            dataset,
            cloud=True
        )
        self.jira.quiet = True
        threading.Thread(
            target=self.jira.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True
        ).start()
        self.addCleanup(self.jira.server_close)
        self.addCleanup(self.jira.shutdown)
        self.upstream = UpstreamPool(RequestMeter())
        self.client = JiraClient(
            self.jira.base_url,
            run.DEMO_TOKEN,
            self.upstream,
            run.DEMO_EMAIL
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mirror = IssueMirror(
            directory.name,
            self.client,
            dataset.BOARD_ID,
            detail_fields(dataset.FIELDS),
            cloud=True
        )

    def get(self, path):
        return self.client.get_json(
            path,
            "test"
        )

    def test_a_bearer_token_is_refused(self):
        status, _, _ = self.upstream.get(
            f"{self.jira.base_url}/rest/api/2/myself",
            {"Authorization": "Bearer demo"},
            "test"
        )
        self.assertEqual(status, 401)

    def test_the_old_search_is_gone(self):
        with self.assertRaises(JiraError):
            self.get("rest/api/2/search?jql=key%20in%20(FOL-101)")

    def test_full_sync_pages_by_token_and_names_people_by_account_id(self):
        self.assertEqual(self.mirror.sync_board(), len(dataset.ISSUES))
        entry = self.mirror.read("FOL-101")
        self.assertTrue(entry["data"]["fields"]["reporter"]["name"].startswith(cloud_dialect.ACCOUNT_PREFIX))
        activity = self.mirror.activity(int(time.time() * 1000) - 7 * DAY_MS)
        authors = {change["author"]["name"] for issue in activity for change in issue["changes"]}
        self.assertTrue(authors)
        self.assertTrue(all(author.startswith(cloud_dialect.ACCOUNT_PREFIX) for author in authors))

    def test_board_repeats_its_entities_on_each_issue(self):
        board = self.get(f"rest/greenhopper/1.0/xboard/work/allData.json?rapidViewId={dataset.BOARD_ID}")
        self.assertNotIn("entityData", board)
        issues = board["issuesData"]["issues"]
        assigned = next(issue for issue in issues if issue.get("assigneeAccountId"))
        self.assertNotEqual(assigned["assignee"], assigned["assigneeAccountId"])
        self.assertTrue(all(issue["status"]["statusCategory"] for issue in issues))
        self.assertTrue(any(issue.get("epicField", {}).get("summary") for issue in issues))
        self.assertFalse(any("epicId" in issue for issue in issues))

    def test_backlog_gives_epics_and_none_for_dates_not_set(self):
        page = self.get(f"rest/greenhopper/1.0/xboard/plan/backlog/data.json?rapidViewId={dataset.BOARD_ID}")
        self.assertTrue(page["epicData"]["epics"])
        self.assertIn("None", [sprint["startDate"] for sprint in page["sprints"]])

    def test_people_and_quick_filters_by_account_id(self):
        me = self.get("rest/api/2/myself")
        self.assertNotIn("name", me)
        self.assertEqual(me["accountId"], cloud_dialect.account_id(dataset.ME))
        found = self.get("rest/api/2/user/assignable/search?issueKey=FOL-101&query=okaf")
        self.assertEqual([user["accountId"] for user in found], [cloud_dialect.account_id("grace")])
        filters = self.get(f"rest/greenhopper/1.0/rapidviewconfig/editmodel.json?rapidViewId={dataset.BOARD_ID}")
        queries = [f["query"] for f in filters["quickFilterConfig"]["quickFilters"]]
        self.assertIn(f"assignee = {cloud_dialect.account_id('bruno')}", queries)
        self.assertIn("assignee = currentUser()", queries)

    def test_agile_epic_has_its_title_as_summary(self):
        sprint, _ = dataset.FUTURE_SPRINTS[0]
        page = self.get(f"rest/agile/1.0/board/{dataset.BOARD_ID}/sprint/{sprint}/issue?fields=epic&maxResults=50")
        epic = next(issue["fields"]["epic"] for issue in page["issues"] if issue["fields"]["epic"])
        self.assertEqual(epic["name"], "")
        self.assertTrue(epic["summary"])

    def test_assignee_written_by_account_id(self):
        def assign(payload):
            status, body, _ = self.upstream.request(
                "PUT",
                f"{self.jira.base_url}/rest/api/2/issue/FOL-101/assignee",
                {"Authorization": self.client.authorization, "Content-Type": "application/json"},
                "test",
                json.dumps(payload).encode()
            )
            return status
        self.assertEqual(assign({"accountId": "557058:nobody"}), 400)
        self.assertEqual(assign({"accountId": cloud_dialect.account_id("emma")}), 204)
        assignee = self.get("rest/api/2/issue/FOL-101?fields=assignee")["fields"]["assignee"]
        self.assertEqual(assignee["accountId"], cloud_dialect.account_id("emma"))
        self.assertEqual(assign({"accountId": None}), 204)
        self.assertIsNone(self.get("rest/api/2/issue/FOL-101?fields=assignee")["fields"]["assignee"])
