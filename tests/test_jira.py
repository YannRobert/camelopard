import gzip
import http.client
import io
import json
import unittest

from camelopard.jira import JiraClient, JiraError


def response_headers(raw):
    # Parsed from the bytes of a response, as http.client does: a literal "gzip" in the test would be the very
    # object of the code's own literal, and hide a comparison by identity.
    return http.client.parse_headers(io.BytesIO(raw))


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

    def test_cloud_sends_the_email_and_api_token_as_basic(self):
        upstream = RecordingUpstream(
            200,
            b"{}",
            {}
        )
        client = JiraClient(
            "https://example.atlassian.net",
            "secret",
            upstream,
            "someone@example.com"
        )
        client.get_json(
            "rest/api/2/myself",
            "page"
        )
        # base64 of "someone@example.com:secret", written out: what Jira Cloud decodes.
        self.assertEqual(
            upstream.calls[0][1]["Authorization"],
            "Basic c29tZW9uZUBleGFtcGxlLmNvbTpzZWNyZXQ="
        )
        self.assertIs(client.cloud, True)

    def test_server_is_no_cloud(self):
        self.assertIs(
            self.client(
                200,
                b"{}"
            ).cloud,
            False
        )

    def test_decompresses_a_gzip_body(self):
        result = self.client(
            200,
            gzip.compress(json.dumps({"issues": []}).encode()),
            response_headers(b"Content-Encoding: gzip\r\n\r\n")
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

    def test_an_error_says_how_long_jira_asks_to_wait(self):
        for raw, expected in (
            (b"Retry-After: 30\r\n\r\n", 30),
            (b"Retry-After:  7 \r\n\r\n", 7),
            (b"Retry-After: 0\r\n\r\n", 0),
            # A date, which Jira does not send: no number of seconds to wait.
            (b"Retry-After: Wed, 21 Oct 2026 07:28:00 GMT\r\n\r\n", None),
            (b"Retry-After: -5\r\n\r\n", None),
            (b"\r\n", None),
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(JiraError) as raised:
                    self.client(
                        429,
                        b"{}",
                        response_headers(raw)
                    ).get_json(
                        "rest/api/2/search/jql?jql=x",
                        "sync"
                    )
                self.assertEqual(
                    (str(raised.exception), raised.exception.retry_after_s),
                    ("Jira 429 on rest/api/2/search/jql", expected)
                )

    def test_an_error_raised_without_a_wait_asks_for_none(self):
        self.assertIsNone(JiraError("Jira 503 on rest/api/2/search").retry_after_s)

    def test_any_status_but_200_is_an_error(self):
        # 103 Early Hints included: http.client only skips a 100 Continue, and hands any other 1xx over as the
        # answer, without the body that follows.
        for status in (103, 204, 302, 500):
            with self.subTest(status):
                with self.assertRaises(JiraError) as raised:
                    self.client(
                        status,
                        b"{}"
                    ).get_json(
                        "rest/api/2/issue/ABC-1",
                        "sync"
                    )
                self.assertEqual(
                    str(raised.exception),
                    f"Jira {status} on rest/api/2/issue/ABC-1"
                )
