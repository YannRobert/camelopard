import gzip
import json
import unittest

from camelopard.jira import JiraClient, JiraError


class RecordingUpstream:

    def __init__(
            self,
            status,
            body,
            headers
    ):
        self.answer = (status, body, headers)
        self.calls = []

    def get(
            self,
            url,
            headers,
            origin
    ):
        self.calls.append((url, headers, origin))
        return self.answer


class JiraClientTest(unittest.TestCase):

    def client(
            self,
            status,
            body,
            headers=None
    ):
        self.upstream = RecordingUpstream(
            status,
            body,
            headers or {}
        )
        return JiraClient(
            "https://jira.invalid",
            "secret",
            self.upstream
        )

    def test_sends_the_token_and_decodes_json(self):
        result = self.client(
            200,
            b'{"key": "ABC-1"}'
        ).get_json(
            "rest/api/2/issue/ABC-1",
            "sync"
        )
        self.assertEqual(
            result,
            {"key": "ABC-1"}
        )
        self.assertEqual(
            self.upstream.calls,
            [(
                "https://jira.invalid/rest/api/2/issue/ABC-1",
                {"Authorization": "Bearer secret", "Accept-Encoding": "gzip", "Accept": "application/json"},
                "sync"
            )]
        )

    def test_decompresses_a_gzip_body(self):
        result = self.client(
            200,
            gzip.compress(json.dumps({"issues": []}).encode()),
            {"Content-Encoding": "gzip"}
        ).get_json(
            "rest/agile/1.0/board/1/issue",
            "sync"
        )
        self.assertEqual(
            result,
            {"issues": []}
        )

    def test_an_error_status_names_the_path_without_its_query(self):
        client = self.client(
            404,
            gzip.compress(b"<html>Not found</html>"),
            {"Content-Encoding": "gzip"}
        )
        with self.assertRaises(JiraError) as raised:
            client.get_json(
                "rest/api/2/search?jql=secret",
                "sync"
            )
        self.assertEqual(
            str(raised.exception),
            "Jira 404 on rest/api/2/search"
        )
