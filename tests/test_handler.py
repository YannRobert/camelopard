"""The server's security checks, verified against a real local HTTP server and a fake Jira."""
import base64
import gzip
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from camelopard.constants import (
    BASE_DETAIL_FIELDS,
    DEFAULT_RECENT_MINUTES,
    IMAGE_MAX_AGE_S,
    ISSUE_FRESH_S,
    MAX_ACTIVITY_DAYS,
    MAX_TRANSITION_STEPS,
    MAX_WRITE_BODY_BYTES,
)
from camelopard.handler import make_handler, relay_allowed
from camelopard.jira import JiraError
from camelopard.meter import RequestMeter
from camelopard.mirror import IssueMirror
from tests.fakes import FakeJira, FakeUpstream, FakeWorkflow

TOKEN = "secret-token"
JIRA = "https://jira.example.com"


class HandlerCase(unittest.TestCase):
    """A server on a fake Jira: Server / Data Center, or Cloud when EMAIL is set."""

    EMAIL = None

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.upstream = FakeUpstream()
        settings = {
            "jira_host": JIRA,
            "jira_token": TOKEN,
            "jira_email": self.EMAIL,
            "quiet": True,
            "public": {"jiraWeb": JIRA, "boardId": 42, "fields": {"developer": "customfield_1"}, "views": []},
        }
        self.mirror = mirror = IssueMirror(
            self.directory.name,
            FakeJira([{"key": "ABC-1", "fields": {"assignee": {"name": "alice"}}}]),
            42,
            BASE_DETAIL_FIELDS,
            cloud=self.EMAIL is not None
        )
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(
                settings,
                self.upstream,
                mirror,
                RequestMeter()
            )
        )
        self.port = self.server.server_address[1]
        # A short poll: shutdown() waits for it at the end of every test, and the mutation tests run these
        # tests once per mutant.
        threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True
        ).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.directory.cleanup()

    def call(
            self,
            method,
            path,
            body=None,
            headers=None
    ):
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.port,
            timeout=5
        )
        try:
            connection.request(
                method,
                path,
                body=body,
                headers=headers or {}
            )
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def put(
            self,
            path,
            payload,
            origin=None
    ):
        return self.call(
            "PUT",
            path,
            json.dumps(payload).encode(),
            {"Origin": origin or f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        )

    def rank(
            self,
            payload,
            origin=None
    ):
        return self.put(
            "/rank",
            payload,
            origin
        )

    def assign(
            self,
            payload,
            origin=None
    ):
        return self.put(
            "/assignee",
            payload,
            origin
        )


class HandlerTest(HandlerCase):

    def test_page_has_injected_configuration_without_pat(self):
        status, body = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'"boardId": 42', body)
        self.assertIn(b'"customfield_1"', body)
        self.assertNotIn(TOKEN.encode(), body)

    def test_page_scripts_only_run_with_the_nonce_of_this_load(self):
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.port,
            timeout=5
        )
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            policy, body = response.getheader("Content-Security-Policy"), response.read()
        finally:
            connection.close()
        nonce = policy.split("'nonce-", 1)[1].split("'", 1)[0]
        self.assertIn("default-src 'none'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertNotIn("unsafe-inline' 'nonce", policy)
        # The theme script, the configuration and the page's module: none without the nonce.
        self.assertEqual(body.count(f'<script nonce="{nonce}"'.encode()), 3)
        self.assertEqual(body.count(b"<script"), 3)
        self.assertNotEqual(self.call("GET", "/")[1], body)

    def get_with_headers(
            self,
            path,
            headers=None
    ):
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.port,
            timeout=5
        )
        try:
            connection.request(
                "GET",
                path,
                headers=headers or {}
            )
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_page_files_are_served_and_revalidated_rather_than_kept_stale(self):
        status, headers, body = self.get_with_headers("/static/page.mjs")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertIn(b"import", body)
        status, _, body = self.get_with_headers(
            "/static/page.mjs",
            {"If-None-Match": headers["ETag"]}
        )
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        status, headers, _ = self.get_with_headers("/static/page.css")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/css; charset=utf-8"))

    def test_only_the_page_files_are_served(self):
        for path in ("/static/index.html", "/static/../handler.py", "/static/%2e%2e/handler.py", "/static/", "/static/page.mjs/x"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 404)

    def test_foreign_host_refused(self):
        # DNS rebinding: a third-party domain pointing to 127.0.0.1.
        status, _ = self.call(
            "GET",
            "/stats",
            headers={"Host": "attacker.example"}
        )
        self.assertEqual(status, 403)

    def exchange(self, request):
        """Everything the server sends back on one connection, until it closes it."""
        with socket.create_connection(
                ("127.0.0.1", self.port),
                timeout=5
        ) as connection:
            connection.sendall(request)
            received = b""
            while chunk := connection.recv(65536):
                received += chunk
        return received

    def test_foreign_host_refused_once_and_cut_off(self):
        # A refusal ends the exchange: nothing of the request is carried out after it, and the connection is
        # not kept for another request from the same page.
        received = self.exchange(b"GET /jira/rest/api/2/myself HTTP/1.1\r\nHost: attacker.example\r\n\r\n")
        self.assertTrue(received.startswith(b"HTTP/1.1 403 "))
        self.assertEqual(received.count(b"HTTP/1.1 "), 1)
        self.assertTrue(received.endswith(b'{"message": "host refused"}'))
        self.assertEqual(self.upstream.requests, [])

    def test_other_origin_refused_once_and_cut_off(self):
        body = json.dumps({"issue": "ABC-1", "before": "ABC-2"}).encode()
        received = self.exchange(
            f"PUT /rank HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nOrigin: https://attacker.example\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        )
        self.assertTrue(received.startswith(b"HTTP/1.1 403 "))
        self.assertEqual(received.count(b"HTTP/1.1 "), 1)
        self.assertTrue(received.endswith(b'{"message": "origin refused"}'))
        self.assertEqual(self.upstream.requests, [])

    def test_write_refuses_a_missing_or_neighbouring_origin(self):
        # The page's own origin only: neither none at all nor the same host on another port.
        for origin in (None, "http://127.0.0.1", f"http://127.0.0.1:{self.port - 1}"):
            with self.subTest(origin=origin):
                headers = {"Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = origin
                status, body = self.call(
                    "PUT",
                    "/rank",
                    json.dumps({"issue": "ABC-1", "before": "ABC-2"}).encode(),
                    headers
                )
                self.assertEqual((status, json.loads(body)), (403, {"message": "origin refused"}))
        self.assertEqual(self.upstream.requests, [])

    def test_relay_restricted_to_allow_list(self):
        for path in (
            "/jira/rest/api/2/issue/ABC-1",
            "/jira/rest/agile/1.0/board/../../api/2/myself",
            "/jira/rest/agile/1.0/board/%2e%2e/%2E%2E/api/2/search",
            "/jira/rest/agile/1.0/board/.%2e/.%2e/api/2/search",
            "/jira/rest/agile/1.0/board/%252e%252e/%252e%252e/api/2/search",
            "/jira/rest/agile/1.0/board/%25252e%25252e/api/2/search",
            # Decoded into a character sorting before "%", then into "..".
            "/jira/rest/agile/1.0/board/%20%252e%252e/api/2/search",
            # Still encoded after the last round: what it hides is never looked at.
            "/jira/rest/agile/1.0/board/%2525252e%2525252e/api/2/search",
        ):
            with self.subTest(path):
                status, _ = self.call("GET", path)
                self.assertEqual(status, 403)
        self.assertEqual(self.upstream.requests, [])

    def test_relay_keeps_encoded_names_and_queries(self):
        for path in (
            "secure/attachment/10/my%20file%2Bv2.png",
            "secure/attachment/10/100%25.png",
            "rest/api/2/user/assignable/search?username=a..b&issueKey=ABC-1",
        ):
            with self.subTest(path):
                self.assertTrue(relay_allowed(path))

    def test_relay_allows_the_backlog_reads(self):
        for path in (
            "rest/greenhopper/1.0/xboard/plan/backlog/data.json?rapidViewId=1",
            "rest/agile/1.0/board/1/backlog?fields=labels&jql=updatedDate%20%3E%3D%20-1d",
        ):
            with self.subTest(path):
                self.assertTrue(relay_allowed(path))
        self.assertFalse(relay_allowed("rest/greenhopper/1.0/xboard/plan/backlog/other.json"))

    def test_relayed_images_kept_by_the_browser(self):
        self.upstream.response = (200, b"png", {"Content-Type": "image/png"})
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.port,
            timeout=5
        )
        try:
            connection.request(
                "GET",
                "/jira/secure/useravatar?ownerId=alice&avatarId=10"
            )
            response = connection.getresponse()
            response.read()
        finally:
            connection.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(
            response.getheader("Cache-Control"),
            f"private, max-age={IMAGE_MAX_AGE_S}, immutable"
        )

    def test_only_found_images_kept_by_the_browser(self):
        cases = (
            # Data changes from one read to the next; a missing image may be added later.
            ("rest/api/2/myself", (200, b"{}", {"Content-Type": "application/json"})),
            ("secure/attachment/10/missing.png", (404, b"png", {"Content-Type": "image/png"})),
        )
        for path, response in cases:
            with self.subTest(path):
                self.upstream.response = response
                status, headers, _ = self.get_with_headers(f"/jira/{path}")
                self.assertEqual(status, response[0])
                self.assertEqual(headers["Content-Type"], response[2]["Content-Type"])
                self.assertEqual(headers["Cache-Control"], "no-store")

    def test_relayed_images_counted_apart_from_data(self):
        with mock.patch.object(
            self.upstream,
            "get",
            wraps=self.upstream.get
        ) as get:
            self.call("GET", "/jira/secure/useravatar?ownerId=alice&avatarId=10")
            self.call("GET", "/jira/rest/api/2/myself")
        self.assertEqual([call.args[2] for call in get.call_args_list], ["images", "page"])

    def test_allowed_relay_adds_pat_server_side(self):
        status, _ = self.call("GET", "/jira/rest/api/2/myself")
        self.assertEqual(status, 200)
        request, = self.upstream.requests
        self.assertEqual(
            request["url"],
            f"{JIRA}/rest/api/2/myself"
        )
        self.assertEqual(
            request["headers"]["Authorization"],
            f"Bearer {TOKEN}"
        )

    def test_rank_refuses_other_origin(self):
        status, _ = self.rank(
            {"issue": "ABC-1", "before": "ABC-2"},
            origin="https://attacker.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.upstream.requests, [])

    def test_rank_refuses_invalid_body(self):
        invalid = (
            {"issue": "ABC-1"},
            {"issue": "ABC-1", "before": "ABC-2", "after": "ABC-3"},
            {"issue": "abc-1", "before": "ABC-2"},
            {"issue": "ABC-1", "before": "ABC-2&x=1"},
            {"issue": "ABC-1\n", "before": "ABC-2"},
            {"issue": "ABC-1", "after": "ABC-2\n"},
        )
        for payload in invalid:
            with self.subTest(payload):
                status, _ = self.rank(payload)
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.requests, [])

    def test_rank_builds_body_sent_to_jira(self):
        self.upstream.response = (204, b"", {})
        status, body = self.rank({"issue": "ABC-1", "after": "ABC-2", "extra": "ignored"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ranked": "ABC-1"})
        request, = self.upstream.requests
        self.assertEqual(request["method"], "PUT")
        self.assertEqual(
            json.loads(request["body"]),
            {"issues": ["ABC-1"], "rankAfterIssue": "ABC-2"}
        )

    def test_rank_reports_jira_refusal(self):
        self.upstream.response = (400, b'{"errorMessages": ["Issue not on the board"]}', {})
        status, body = self.rank({"issue": "ABC-1", "before": "ABC-2"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["message"], "Issue not on the board")

    def test_unknown_write_route(self):
        self.assertEqual(self.put("/status", {"issue": "ABC-1"})[0], 404)
        self.assertEqual(self.upstream.requests, [])

    def test_assignee_refuses_other_origin(self):
        status, _ = self.assign(
            {"issue": "ABC-1", "assignee": "alice"},
            origin="https://attacker.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.upstream.requests, [])

    def test_assignee_refuses_invalid_body(self):
        invalid = (
            {"issue": "ABC-1"},
            {"issue": "abc-1", "assignee": "alice"},
            {"issue": "ABC-1/../2", "assignee": "alice"},
            {"issue": "ABC-1", "assignee": ""},
            {"issue": "ABC-1", "assignee": "alice\"bob"},
            {"issue": "ABC-1", "assignee": "alice bob"},
            {"issue": "ABC-1", "assignee": {"name": "alice"}},
            {"issue": "ABC-1", "assignee": "x" * 256},
            {"issue": "ABC-1\n", "assignee": "alice"},
            {"issue": "ABC-1", "assignee": "alice\n"},
            ["ABC-1", "alice"],
        )
        for payload in invalid:
            with self.subTest(payload):
                status, _ = self.assign(payload)
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.requests, [])

    def test_assignee_builds_body_sent_to_jira(self):
        self.upstream.response = (204, b"", {})
        for login in ("jean.dupont", "élodie.martin", None):
            with self.subTest(login):
                self.upstream.requests.clear()
                status, body = self.assign({"issue": "ABC-1", "assignee": login, "extra": "ignored"})
                self.assertEqual(status, 200)
                answer = json.loads(body)
                self.assertEqual(answer["assigned"], "ABC-1")
                # The local copy, resynced after the write, comes back with the answer.
                self.assertEqual(answer["issue"]["key"], "ABC-1")
                request, = self.upstream.requests
                self.assertEqual(request["method"], "PUT")
                self.assertEqual(
                    request["url"],
                    f"{JIRA}/rest/api/2/issue/ABC-1/assignee"
                )
                self.assertEqual(
                    json.loads(request["body"]),
                    {"name": login}
                )

    def test_assignee_reports_jira_refusal(self):
        self.upstream.response = (400, b'{"errorMessages": [], "errors": {"assignee": "User cannot be assigned"}}', {})
        status, body = self.assign({"issue": "ABC-1", "assignee": "alice"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["message"], "User cannot be assigned")

    def plan(
            self,
            payload,
            origin=None
    ):
        return self.put(
            "/sprint",
            payload,
            origin
        )

    def test_sprint_refuses_other_origin(self):
        status, _ = self.plan(
            {"issue": "ABC-1", "sprint": 7},
            origin="https://attacker.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.upstream.requests, [])

    def test_sprint_refuses_invalid_body(self):
        invalid = (
            {"issue": "ABC-1"},
            {"issue": "abc-1", "sprint": 7},
            {"issue": "ABC-1", "sprint": "7"},
            {"issue": "ABC-1", "sprint": -7},
            {"issue": "ABC-1", "sprint": 7.5},
            {"issue": "ABC-1", "sprint": True},
            {"issue": "ABC-1", "sprint": 10 ** 12},
            {"issue": "ABC-1", "sprint": "7/../../api/2/issue"},
            {"issue": "ABC-1", "sprint": 7, "before": "ABC-2", "after": "ABC-3"},
            {"issue": "ABC-1", "sprint": 7, "before": "ABC-2\n"},
            {"issue": "ABC-1", "sprint": None, "after": ["ABC-2"]},
        )
        for payload in invalid:
            with self.subTest(payload):
                status, _ = self.plan(payload)
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.requests, [])

    def test_sprint_builds_bodies_sent_to_jira(self):
        self.upstream.response = (204, b"", {})
        cases = (
            ({"sprint": 7}, f"{JIRA}/rest/agile/1.0/sprint/7/issue", None),
            ({"sprint": None, "before": "ABC-2"}, f"{JIRA}/rest/agile/1.0/backlog/issue", {"issues": ["ABC-1"], "rankBeforeIssue": "ABC-2"}),
            ({"sprint": 7, "after": "ABC-3"}, f"{JIRA}/rest/agile/1.0/sprint/7/issue", {"issues": ["ABC-1"], "rankAfterIssue": "ABC-3"}),
        )
        for target, url, rank in cases:
            with self.subTest(target):
                self.upstream.requests.clear()
                status, body = self.plan({"issue": "ABC-1", "extra": "ignored", **target})
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {"moved": "ABC-1"} if rank is None else {"moved": "ABC-1", "rankError": None})
                moved, *ranked = self.upstream.requests
                self.assertEqual((moved["method"], moved["url"]), ("POST", url))
                self.assertEqual(json.loads(moved["body"]), {"issues": ["ABC-1"]})
                self.assertEqual([json.loads(r["body"]) for r in ranked], [] if rank is None else [rank])

    def test_sprint_reports_jira_refusal_without_ranking(self):
        self.upstream.response = (400, b'{"errorMessages": ["Sprint is closed"]}', {})
        status, body = self.plan({"issue": "ABC-1", "sprint": 7, "before": "ABC-2"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["message"], "Sprint is closed")
        self.assertEqual(len(self.upstream.requests), 1)

    def test_sprint_reports_a_refused_rank_apart_from_the_move(self):
        self.upstream.responder = lambda method, url, body: (204, b"", {}) if method == "POST" else (400, b'{"errorMessages": ["Rank refused"]}', {})
        status, body = self.plan({"issue": "ABC-1", "sprint": 7, "before": "ABC-2"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"moved": "ABC-1", "rankError": "Rank refused"})

    def move(
            self,
            payload,
            origin=None
    ):
        return self.put(
            "/transition",
            payload,
            origin
        )

    def workflow(self):
        """1 → 2 → 3 → 4, 2 → 1 back; the path out of 2 is already known, as the board's issues teach it."""
        workflow = FakeWorkflow(
            {"1": {"2": "12"}, "2": {"3": "23", "1": "21"}, "3": {"4": "34"}, "4": {}},
            "1"
        )
        self.upstream.responder = workflow
        for status in ("2", "3"):
            self.mirror.workflows.learn(
                "ABC/10",
                {"id": status},
                [{"name": f"to S{to}", "to": {"id": to, "name": f"S{to}"}} for to in workflow.edges[status]]
            )
        return workflow

    def posted(self):
        return [json.loads(r["body"])["transition"]["id"] for r in self.upstream.requests if r["method"] == "POST"]

    def test_transitions_read_for_one_valid_key(self):
        for path in ("/transitions/abc-1", "/transitions/ABC-1/../../myself", "/transitions/ABC-1?x=1"):
            with self.subTest(path):
                self.assertEqual(self.call("GET", path)[0], 400)
        self.assertEqual(self.upstream.requests, [])
        self.workflow()
        status, body = self.call("GET", "/transitions/ABC-1")
        self.assertEqual(status, 200)
        request, = self.upstream.requests
        self.assertEqual(
            request["url"],
            f"{JIRA}/rest/api/2/issue/ABC-1?fields=status,issuetype&expand=transitions"
        )
        answer = json.loads(body)
        self.assertEqual(answer["status"], "1")
        self.assertEqual(
            {target: [step["id"] for step in path] for target, path in answer["paths"].items()},
            {"2": ["2"], "3": ["2", "3"], "4": ["2", "3", "4"]}
        )
        self.assertEqual(
            [step["name"] for step in answer["paths"]["4"]],
            ["S2", "S3", "S4"]
        )

    def test_transition_refuses_other_origin(self):
        status, _ = self.move(
            {"issue": "ABC-1", "status": "4"},
            origin="https://attacker.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.upstream.requests, [])

    def test_transition_refuses_invalid_body(self):
        invalid = (
            {"issue": "ABC-1"},
            {"issue": "abc-1", "status": "4"},
            {"issue": "ABC-1", "status": 4},
            {"issue": "ABC-1", "status": "4&x=1"},
            {"issue": "ABC-1", "status": {"id": "4"}},
            {"issue": "ABC-1", "status": "1" * 11},
            {"issue": "ABC-1\n", "status": "4"},
            {"issue": "ABC-1", "status": "4\n"},
        )
        for payload in invalid:
            with self.subTest(payload):
                self.assertEqual(self.move(payload)[0], 400)
        self.assertEqual(self.upstream.requests, [])

    def test_transition_goes_through_the_statuses_in_between(self):
        workflow = self.workflow()
        status, body = self.move({"issue": "ABC-1", "status": "4", "transition": "99", "fields": {"x": 1}})
        self.assertEqual(status, 200)
        answer = json.loads(body)
        self.assertEqual(answer["through"], ["S2", "S3", "S4"])
        self.assertEqual(answer["issue"]["key"], "ABC-1")
        self.assertEqual(workflow.status, "4")
        # Nothing but the transition ids of the path reaches Jira: what else the page sends is ignored.
        self.assertEqual(self.posted(), ["12", "23", "34"])
        for request in self.upstream.requests:
            if request["method"] == "POST":
                self.assertEqual(request["url"], f"{JIRA}/rest/api/2/issue/ABC-1/transitions")

    def test_transition_goes_back_when_a_step_is_refused(self):
        workflow = self.workflow()
        workflow.refused.add("23")
        status, body = self.move({"issue": "ABC-1", "status": "4"})
        self.assertEqual(status, 409)
        self.assertEqual(
            json.loads(body)["message"],
            "to S3 refused: Resolution is required (back to S1)"
        )
        self.assertEqual(workflow.status, "1")
        self.assertEqual(self.posted(), ["12", "23", "21"])

    def test_transition_stays_where_it_cannot_go_back_from(self):
        workflow = self.workflow()
        workflow.refused.update({"23", "21"})
        status, body = self.move({"issue": "ABC-1", "status": "4"})
        self.assertEqual(status, 409)
        self.assertIn("left in S2", json.loads(body)["message"])
        self.assertEqual(workflow.status, "2")

    def test_transition_stopped_halfway_says_the_last_status_reached(self):
        workflow = self.workflow()
        workflow.refused.add("34")
        status, body = self.move({"issue": "ABC-1", "status": "4"})
        self.assertEqual(status, 409)
        self.assertEqual(
            json.loads(body)["message"],
            "to S4 refused: Resolution is required (left in S3, it could not go back to S1: no known path from S3)"
        )
        self.assertEqual(workflow.status, "3")

    def test_transition_takes_the_one_leading_to_the_next_status_whatever_jira_lists_first(self):
        # Ids of several characters, as Jira's are: each read gives a string of its own, never the
        # one the page sent.
        workflow = FakeWorkflow(
            {"10001": {"10002": "11"}, "10002": {"10001": "21", "10003": "23"}, "10003": {}},
            "10001"
        )
        self.upstream.responder = workflow
        self.mirror.workflows.learn(
            "ABC/10",
            {"id": "10002"},
            [{"to": {"id": to, "name": f"S{to}"}} for to in workflow.edges["10002"]]
        )
        status, body = self.move({"issue": "ABC-1", "status": "".join(("1000", "3"))})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["through"], ["S10002", "S10003"])
        self.assertEqual(self.posted(), ["11", "23"])
        self.assertEqual(workflow.status, "10003")

    def test_transition_without_known_path(self):
        self.workflow()
        status, body = self.move({"issue": "ABC-1", "status": "7"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["message"], "no known path from S1")
        self.assertEqual(self.posted(), [])

    def test_issue(self):
        self.assertEqual(self.call("GET", "/issue/not-a-key")[0], 400)
        self.assertEqual(self.call("GET", "/issue/ABC-404")[0], 404)

    def test_stats_without_calling_jira(self):
        status, body = self.call("GET", "/stats")
        self.assertEqual(status, 200)
        self.assertEqual(
            set(json.loads(body)),
            {"windows", "sinceStart", "startedAt"}
        )
        self.assertIn("byOrigin", json.loads(body)["windows"]["1m"])
        self.assertEqual(self.upstream.requests, [])

    def test_issue_checked_by_the_last_pass_without_calling_jira(self):
        jira = self.mirror._jira
        jira.issues[0]["changelog"] = {"histories": []}
        # Copied ten minutes ago, then found unchanged by the pass that just ran.
        with mock.patch("camelopard.mirror.time.time", return_value=time.time() - 600):
            self.mirror.sync_board()
        self.mirror.sync_board()
        jira.paths.clear()
        status, body = self.call("GET", "/issue/ABC-1?sync=1")
        self.assertEqual(status, 200)
        self.assertIn("checkedAt", json.loads(body))
        self.assertEqual(jira.paths, [])
        status, _ = self.call("GET", "/issue/ABC-1?sync=1&force=1")
        self.assertEqual(jira.paths, ["rest/api/2/issue/ABC-1?fields=" + BASE_DETAIL_FIELDS + "&expand=renderedFields,changelog,transitions"])

    def test_the_last_pass_vouches_for_a_copy_until_the_next_one_is_due(self):
        jira = self.mirror._jira
        jira.issues[0]["changelog"] = {"histories": []}
        # Whole seconds: the age of the copy then falls exactly on the limit.
        now = int(time.time())
        with mock.patch("camelopard.mirror.time.time", return_value=now - 600):
            self.mirror.sync_board()
        with mock.patch("camelopard.mirror.time.time", return_value=now):
            self.mirror.sync_board()
        checked = self.mirror.checked_at("ABC-1")
        jira.paths.clear()
        with mock.patch("camelopard.handler.time.time", return_value=checked + self.mirror.checked_fresh_s - 1):
            self.call("GET", "/issue/ABC-1?sync=1")
        self.assertEqual(jira.paths, [])
        # The second read comes once the copy the first one made is no longer fresh either.
        for late_s in (0, ISSUE_FRESH_S):
            with mock.patch("camelopard.handler.time.time", return_value=checked + self.mirror.checked_fresh_s + late_s):
                self.call("GET", "/issue/ABC-1?sync=1")
        self.assertEqual(len(jira.paths), 2)

    def test_issue_copied_moments_ago_served_without_calling_jira(self):
        jira = self.mirror._jira
        jira.issues[0]["changelog"] = {"histories": []}
        # Opened from the detail panel, not copied by a pass: no pass vouches for it.
        now = int(time.time())
        with mock.patch("camelopard.mirror.time.time", return_value=now):
            self.mirror.sync_issue("ABC-1")
        jira.paths.clear()
        with mock.patch("camelopard.handler.time.time", return_value=now + ISSUE_FRESH_S - 1):
            status, body = self.call("GET", "/issue/ABC-1?sync=1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.mirror.read("ABC-1"))
        self.assertEqual(jira.paths, [])
        with mock.patch("camelopard.handler.time.time", return_value=now + ISSUE_FRESH_S):
            status, body = self.call("GET", "/issue/ABC-1?sync=1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["key"], "ABC-1")
        self.assertEqual(len(jira.paths), 1)

    def test_labels_from_the_local_copy_without_calling_jira(self):
        self.mirror.sync_board()
        status, body = self.call("GET", "/labels")
        self.assertEqual(status, 200)
        self.assertIn("ABC-1", json.loads(body)["labels"])
        self.assertIn("ABC-1", json.loads(body)["reporters"])
        self.assertEqual(self.upstream.requests, [])

    def test_stats_summary_without_the_breakdown(self):
        status, body = self.call("GET", "/stats?summary=1")
        self.assertEqual(status, 200)
        self.assertEqual(
            set(json.loads(body)),
            {"windows"}
        )
        self.assertNotIn("byOrigin", json.loads(body)["windows"]["1m"])
        self.assertEqual(self.upstream.requests, [])

    def test_changes_marks_the_mirror_watched(self):
        self.assertFalse(self.mirror.watched())
        status, body = self.call("GET", "/changes")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"changedAt": None, "recent": {}})
        self.assertTrue(self.mirror.watched())
        self.mirror.changed_at = 1_700_000_000.5
        status, body = self.call("GET", "/changes")
        self.assertEqual(json.loads(body)["changedAt"], 1_700_000_000_500)

    def test_changes_without_watching(self):
        status, body = self.call("GET", "/changes?watch=0")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"changedAt": None, "recent": {}})
        self.assertFalse(self.mirror.watched())
        self.assertEqual(self.upstream.requests, [])

    def test_activity_validates_since(self):
        for since in ("", "abc", "-1", "1.5", "1%0A", "1" * 16):
            with self.subTest(since=since):
                self.assertEqual(self.call("GET", f"/activity?since={since}")[0], 400)
        self.assertEqual(self.call("GET", "/activity")[0], 400)

    def test_activity_reads_the_first_since_given(self):
        with mock.patch.object(
            self.mirror,
            "activity",
            return_value=[]
        ):
            status, body = self.call("GET", "/activity?since=0&since=x")
        self.assertEqual((status, json.loads(body)), (200, {"issues": []}))

    def test_activity_from_the_local_copy_within_a_month(self):
        with mock.patch.object(
            self.mirror,
            "activity",
            return_value=[{"key": "ABC-1", "changes": []}]
        ) as activity:
            status, body = self.call("GET", "/activity?since=0")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"issues": [{"key": "ABC-1", "changes": []}]})
        (oldest,), _ = activity.call_args
        self.assertAlmostEqual(oldest / 1000, time.time() - MAX_ACTIVITY_DAYS * 24 * 3600, delta=60)
        self.assertEqual(self.upstream.requests, [])

    def test_changes_lists_the_recently_updated_issues(self):
        with mock.patch.object(
            self.mirror,
            "recently_updated",
            return_value={"ABC-1": 1_700_000_000_000}
        ) as recent:
            status, body = self.call("GET", "/changes")
        self.assertEqual(json.loads(body)["recent"], {"ABC-1": 1_700_000_000_000})
        recent.assert_called_once_with(DEFAULT_RECENT_MINUTES)
        self.assertEqual(self.upstream.requests, [])

    def unreachable(self):
        """Makes every request to Jira fail as a network error would."""
        def refuse(
                method,
                url,
                body
        ):
            raise OSError("connection refused")
        self.upstream.responder = refuse

    def test_server_follows_no_redirection(self):
        # Only Jira Cloud keeps attachments on another host: on Server / Data Center the relay answers as Jira did.
        self.upstream.response = (303, b"", {"Location": "https://api.media.atlassian.com/file/0000/binary"})
        status, _ = self.call("GET", "/jira/rest/api/2/attachment/content/10000")
        self.assertEqual(status, 303)
        self.assertEqual(len(self.upstream.requests), 1)

    def test_unknown_read_route(self):
        for path in ("/nothing", "/activities"):
            with self.subTest(path):
                status, body = self.call("GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(json.loads(body), {"message": "not found"})
        self.assertEqual(self.upstream.requests, [])

    def test_mirror_status_from_the_local_copy(self):
        self.mirror.sync_board()
        status, body = self.call("GET", "/mirror/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.mirror.status())
        self.assertEqual(json.loads(body)["issues"], 1)
        self.assertEqual(self.upstream.requests, [])

    def test_relay_reports_jira_unreachable(self):
        self.unreachable()
        status, body = self.call("GET", "/jira/rest/api/2/myself")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "relay failed: connection refused"})

    def test_write_refuses_a_missing_or_oversized_body_and_closes_the_connection(self):
        # None: no Content-Length at all, which says nothing of a body to wait for.
        for length in (None, "0", "-1", str(MAX_WRITE_BODY_BYTES + 1)):
            with self.subTest(length=length):
                connection = http.client.HTTPConnection(
                    "127.0.0.1",
                    self.port,
                    timeout=5
                )
                try:
                    # Announced but never sent: the server must answer without waiting for it.
                    connection.putrequest("PUT", "/rank")
                    connection.putheader("Origin", f"http://127.0.0.1:{self.port}")
                    connection.putheader("Content-Type", "application/json")
                    if length is not None:
                        connection.putheader("Content-Length", length)
                    connection.endheaders()
                    response = connection.getresponse()
                    self.assertEqual(response.status, 400)
                    self.assertEqual(json.loads(response.read()), {"message": "missing or oversized body"})
                    # The body announced may still come: the connection is not reused for a next request.
                    with self.assertRaises(ConnectionError):
                        connection.request("GET", "/stats")
                        connection.getresponse()
                finally:
                    connection.close()
        self.assertEqual(self.upstream.requests, [])

    def test_write_refuses_a_body_that_is_not_json(self):
        status, body = self.call(
            "PUT",
            "/rank",
            b"{not json",
            {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"message": "expected a JSON object"})
        self.assertEqual(self.upstream.requests, [])

    def test_write_reads_a_body_of_one_byte_up_to_the_limit(self):
        origin = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        # One byte is read, then judged as JSON: no object there, but no missing body either.
        status, body = self.call(
            "PUT",
            "/rank",
            b"1",
            origin
        )
        self.assertEqual((status, json.loads(body)), (400, {"message": "expected a JSON object"}))
        self.upstream.response = (204, b"", {})
        payload = {"issue": "ABC-1", "before": "ABC-2", "padding": ""}
        payload["padding"] = "x" * (MAX_WRITE_BODY_BYTES - len(json.dumps(payload).encode()))
        request = json.dumps(payload).encode()
        self.assertEqual(len(request), MAX_WRITE_BODY_BYTES)
        status, body = self.call(
            "PUT",
            "/rank",
            request,
            origin
        )
        self.assertEqual((status, json.loads(body)), (200, {"ranked": "ABC-1"}))

    def test_rank_reports_jira_unreachable(self):
        self.unreachable()
        status, body = self.rank({"issue": "ABC-1", "before": "ABC-2"})
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "Jira unreachable: connection refused"})

    def test_rank_reports_the_issues_refused_in_a_partial_answer(self):
        # 207: one entry per issue, the refused ones with their errors, or none at all.
        entries = [
            {"issueId": 1, "issueKey": "ABC-3", "status": 200},
            {"issueId": 2, "issueKey": "ABC-1", "status": 400, "errors": ["Rank refused"]},
            {"issueId": 3, "issueKey": "ABC-4", "status": 500},
        ]
        self.upstream.response = (207, json.dumps({"entries": entries}).encode(), {})
        status, body = self.rank({"issue": "ABC-1", "before": "ABC-2"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"message": "Rank refused, refused"})

    def test_rank_accepted_in_a_partial_answer_without_refusal(self):
        for body in (b"", b'{"entries": [{"issueKey": "ABC-1", "status": 200}, {"issueKey": "ABC-2"}]}'):
            with self.subTest(body=body):
                self.upstream.response = (207, body, {})
                status, answer = self.rank({"issue": "ABC-1", "before": "ABC-2"})
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(answer), {"ranked": "ABC-1"})

    def test_rank_accepted_whatever_the_body_of_a_full_success(self):
        # Only a 207 carries one answer per issue: the body of any other success, a proxy's page for
        # instance, is not read.
        self.upstream.response = (200, b"<html>OK</html>", {"Content-Type": "text/html"})
        status, answer = self.rank({"issue": "ABC-1", "before": "ABC-2"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(answer), {"ranked": "ABC-1"})

    def test_writes_report_a_client_error_as_conflict_and_a_server_error_as_bad_gateway(self):
        writes = (
            ("/rank", {"issue": "ABC-1", "before": "ABC-2"}),
            ("/sprint", {"issue": "ABC-1", "sprint": 7}),
            ("/assignee", {"issue": "ABC-1", "assignee": "alice"}),
        )
        for path, payload in writes:
            for jira_status, expected in ((499, 409), (500, 502), (503, 502)):
                with self.subTest(path=path, jira_status=jira_status):
                    self.upstream.response = (jira_status, b"", {})
                    status, body = self.put(
                        path,
                        payload
                    )
                    self.assertEqual(status, expected)
                    self.assertEqual(json.loads(body), {"message": f"Jira {jira_status}"})

    def test_write_accepted_on_any_success_and_refused_from_a_redirection(self):
        # An unknown status counts as the first of its class (RFC 9110): 299 as 200, 300 is no success.
        for jira_status, expected, answer in (
            (299, 200, {"assigned": "ABC-1", "issue": None}),
            (300, 409, {"message": "Jira 300"}),
        ):
            with self.subTest(jira_status=jira_status):
                self.upstream.response = (jira_status, b"", {})
                with mock.patch.object(
                    self.mirror,
                    "sync_issue",
                    side_effect=OSError("connection refused")
                ):
                    status, body = self.assign({"issue": "ABC-1", "assignee": "alice"})
                self.assertEqual((status, json.loads(body)), (expected, answer))

    def test_rank_reports_a_jira_failure_without_json_as_bad_gateway(self):
        self.upstream.response = (503, b"<html>Service Unavailable</html>", {"Content-Type": "text/html"})
        status, body = self.rank({"issue": "ABC-1", "before": "ABC-2"})
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "Jira 503"})

    def test_sprint_reports_jira_unreachable_without_ranking(self):
        self.unreachable()
        status, body = self.plan({"issue": "ABC-1", "sprint": 7, "before": "ABC-2"})
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "Jira unreachable: connection refused"})
        request, = self.upstream.requests
        self.assertEqual(request["url"], f"{JIRA}/rest/agile/1.0/sprint/7/issue")

    def test_assignee_reports_jira_unreachable(self):
        self.unreachable()
        with mock.patch.object(self.mirror, "sync_issue") as sync:
            status, body = self.assign({"issue": "ABC-1", "assignee": "alice"})
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "Jira unreachable: connection refused"})
        sync.assert_not_called()

    def test_assignee_reads_a_gzipped_refusal(self):
        # The header's value is built at run time, as one parsed from a real response: not the very string
        # written in the server's code.
        self.upstream.response = (
            400,
            gzip.compress(b'{"errorMessages": ["User cannot be assigned"]}'),
            {"Content-Encoding": "".join(("gz", "ip"))},
        )
        status, body = self.assign({"issue": "ABC-1", "assignee": "alice"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"message": "User cannot be assigned"})

    def test_assignee_done_even_when_the_local_copy_cannot_be_refreshed(self):
        self.upstream.response = (204, b"", {})
        with mock.patch.object(
            self.mirror,
            "sync_issue",
            side_effect=JiraError("Jira 503 on rest/api/2/issue/ABC-1")
        ):
            status, body = self.assign({"issue": "ABC-1", "assignee": "alice"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"assigned": "ABC-1", "issue": None})

    def test_transition_reports_jira_unreachable(self):
        self.unreachable()
        status, body = self.move({"issue": "ABC-1", "status": "4"})
        self.assertEqual(status, 409)
        answer = json.loads(body)
        self.assertEqual(answer["message"], "Jira unreachable: connection refused")
        # The local copy is still refreshed and returned: the page shows where the issue really is.
        self.assertEqual(answer["issue"]["key"], "ABC-1")
        self.assertEqual(self.posted(), [])

    def test_transition_done_even_when_the_local_copy_cannot_be_refreshed(self):
        workflow = self.workflow()
        with mock.patch.object(
            self.mirror,
            "sync_issue",
            side_effect=OSError("connection reset")
        ):
            status, body = self.move({"issue": "ABC-1", "status": "2"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"transitioned": "ABC-1", "through": ["S2"], "issue": None})
        self.assertEqual(workflow.status, "2")

    def test_transition_gives_up_after_too_many_steps(self):
        workflow = self.workflow()
        # Jira accepts every transition, yet the issue never leaves its status: the walk must stop.
        self.upstream.responder = lambda method, url, body: (204, b"", {}) if method == "POST" else workflow(
            method,
            url,
            body
        )
        status, body = self.move({"issue": "ABC-1", "status": "4"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["message"], "too many transitions (back to S1)")
        self.assertEqual(self.posted(), ["12"] * (MAX_TRANSITION_STEPS + 1))

    def test_transitions_read_reports_jira_unreachable_or_refusing(self):
        self.unreachable()
        status, body = self.call("GET", "/transitions/ABC-1")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "transitions unavailable: connection refused"})
        self.upstream.responder = None
        self.upstream.response = (404, b'{"errorMessages": ["Issue does not exist"]}', {})
        status, body = self.call("GET", "/transitions/ABC-1")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "transitions unavailable: Jira 404 on rest/api/2/issue/ABC-1"})

    def test_issue_sync_failure_falls_back_on_the_local_copy(self):
        self.mirror.sync_board()
        with mock.patch.object(
            self.mirror,
            "sync_issue",
            side_effect=JiraError("Jira 503 on rest/api/2/issue/ABC-1")
        ):
            status, body = self.call("GET", "/issue/ABC-1?sync=1&force=1")
        self.assertEqual(status, 200)
        answer = json.loads(body)
        self.assertEqual(answer["key"], "ABC-1")
        self.assertEqual(answer["syncError"], "Jira 503 on rest/api/2/issue/ABC-1")

    def test_issue_sync_failure_without_a_local_copy(self):
        with mock.patch.object(
            self.mirror,
            "sync_issue",
            side_effect=OSError("connection refused")
        ):
            status, body = self.call("GET", "/issue/ABC-9?sync=1")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body), {"message": "sync failed: connection refused"})

    def test_requests_logged_unless_quiet(self):
        for quiet in (False, True):
            with self.subTest(quiet=quiet):
                handler = make_handler(
                    {"jira_host": JIRA, "jira_token": TOKEN, "quiet": quiet, "public": {}},
                    self.upstream,
                    self.mirror,
                    RequestMeter()
                )
                with mock.patch.object(BaseHTTPRequestHandler, "log_message") as log:
                    handler.log_message(
                        handler.__new__(handler),
                        "%s %s",
                        "GET",
                        "/stats"
                    )
                if quiet:
                    log.assert_not_called()
                else:
                    log.assert_called_once_with("%s %s", "GET", "/stats")


class CloudHandlerTest(HandlerCase):
    """Jira Cloud: an e-mail and an API token rather than a PAT, people named by account id."""

    EMAIL = "someone@example.com"
    ACCOUNT = "557058:00000000-0000-4000-8000-000000000001"

    def test_relay_authenticates_with_email_and_api_token(self):
        status, _ = self.call("GET", "/jira/rest/api/2/myself")
        self.assertEqual(status, 200)
        request, = self.upstream.requests
        self.assertEqual(
            request["headers"]["Authorization"],
            "Basic " + base64.b64encode(f"{self.EMAIL}:{TOKEN}".encode()).decode()
        )

    def test_page_has_neither_the_token_nor_the_email(self):
        status, body = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertNotIn(TOKEN.encode(), body)
        self.assertNotIn(self.EMAIL.encode(), body)

    def test_relay_allows_clouds_icons_and_attachments(self):
        for path in (
            "rest/api/2/universal_avatar/view/type/issuetype/avatar/10315?size=medium",
            "rest/api/2/attachment/content/10000",
            "rest/api/2/attachment/thumbnail/10000",
        ):
            with self.subTest(path):
                self.assertTrue(relay_allowed(path))
        self.assertFalse(relay_allowed("rest/api/2/attachment/10000"))

    MEDIA = "https://api.media.atlassian.com/file/0000/binary?token=signed&client=x"
    ATTACHMENT = "/jira/rest/api/2/attachment/content/10000"

    def media_behind(
            self,
            status,
            location
    ):
        """Jira answers an attachment with a redirection to location, which serves an image."""
        def respond(
                method,
                url,
                body
        ):
            if url.startswith(JIRA):
                return status, b"", {"Location": location} if location else {}
            return 200, b"\x89PNG image", {"Content-Type": "image/png"}
        self.upstream.responder = respond

    def test_attachment_fetched_from_atlassian_media_without_the_credentials(self):
        self.media_behind(
            303,
            self.MEDIA
        )
        status, body = self.call("GET", self.ATTACHMENT)
        self.assertEqual((status, body), (200, b"\x89PNG image"))
        to_jira, to_media = self.upstream.requests
        self.assertEqual(to_jira["url"], f"{JIRA}/rest/api/2/attachment/content/10000")
        # The link is signed: the e-mail and API token stay with Jira.
        self.assertEqual(
            (to_media["url"], to_media["headers"]),
            (self.MEDIA, {"Accept-Encoding": "gzip"})
        )

    def test_no_other_redirection_followed(self):
        for status, location in (
            (303, "http://api.media.atlassian.com/file/0000/binary"),
            (303, "https://example.com/file/0000/binary"),
            # Before and after the media host, and its scheme, in alphabetical order: only the very ones pass.
            (303, "https://api.example.com/file/0000/binary"),
            (303, "wss://api.media.atlassian.com/file/0000/binary"),
            (303, "https://api.media.atlassian.com.example.com/file/0000/binary"),
            (303, None),
            (302, self.MEDIA),
            (307, self.MEDIA),
        ):
            with self.subTest(status=status, location=location):
                self.upstream.requests.clear()
                self.media_behind(
                    status,
                    location
                )
                answer, body = self.call("GET", self.ATTACHMENT)
                self.assertEqual((answer, body), (status, b""))
                self.assertEqual(len(self.upstream.requests), 1)

    def test_assignee_names_the_account_id(self):
        self.upstream.response = (204, b"", {})
        for account in (self.ACCOUNT, "0123456789abcdef01234567", None):
            with self.subTest(account):
                self.upstream.requests.clear()
                status, _ = self.assign({"issue": "ABC-1", "assignee": account})
                self.assertEqual(status, 200)
                request, = self.upstream.requests
                self.assertEqual(
                    json.loads(request["body"]),
                    {"accountId": account}
                )

    def test_assignee_refuses_what_is_no_account_id(self):
        for account in ("alice bob", "élodie", "a/b", "x" * 129):
            with self.subTest(account):
                status, _ = self.assign({"issue": "ABC-1", "assignee": account})
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.requests, [])
