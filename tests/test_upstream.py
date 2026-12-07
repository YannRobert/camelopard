import base64
import http.client
import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlsplit

from camelopard import upstream
from camelopard.constants import UPSTREAM_IDLE_S
from camelopard.upstream import UpstreamPool


def environment(**proxies):
    # The machine's own proxy settings must not leak into the test; "no_proxy" alone makes urllib read the
    # environment rather than the Windows registry or the macOS system settings.
    variables = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    variables.setdefault(
        "no_proxy",
        "*"
    )
    variables.update(proxies)
    return mock.patch.dict(
        os.environ,
        variables,
        clear=True
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.answer(b"")

    def do_PUT(self):
        self.answer(self.rfile.read(int(self.headers["Content-Length"])))

    def answer(self, received):
        self.server.seen.append((self.client_address[1], self.command, self.path, self.headers.get("Host"), received))
        body = f"{self.command} {self.path}".encode() + received
        self.send_response(200)
        self.send_header(
            "Content-Length",
            str(len(body))
        )
        self.send_header(
            "X-Answered",
            "yes"
        )
        self.end_headers()
        self.wfile.write(body)
        # Closed without announcing it: the client keeps the connection as if it were still open, like a
        # Jira or a proxy dropping an idle connection.
        self.close_connection = self.server.close_silently

    def log_message(self, *args):
        pass


class OldHandler(Handler):
    # HTTP/1.0 closes the connection after each response, and says so.
    protocol_version = "HTTP/1.0"


class TunnellingProxy:
    """A proxy accepting one CONNECT and relaying it to `target`, whatever host the CONNECT names."""

    def __init__(self, target):
        self.target = target
        self.request_head = None
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        threading.Thread(
            target=self.serve,
            daemon=True
        ).start()

    def serve(self):
        client, _ = self.listener.accept()
        head = b""
        while b"\r\n\r\n" not in head:
            head += client.recv(4096)
        self.request_head = head.decode()
        server = socket.create_connection(self.target)
        client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        threading.Thread(
            target=self.pipe,
            args=(server, client),
            daemon=True
        ).start()
        self.pipe(
            client,
            server
        )

    @staticmethod
    def pipe(
            source,
            destination
    ):
        try:
            while True:
                data = source.recv(4096)
                if not data:
                    break
                destination.sendall(data)
        except OSError:
            pass
        finally:
            destination.close()

    def close(self):
        self.listener.close()


class UpstreamPoolTest(unittest.TestCase):

    def setUp(self):
        self.meter = mock.Mock()
        self.pool = UpstreamPool(self.meter)
        self.start(Handler)

    def start(self, handler):
        if hasattr(self, "server"):
            self.stop()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler
        )
        self.server.seen = []
        self.server.close_silently = False
        # A short poll: shutdown() waits for it, in every test.
        threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True
        ).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def tearDown(self):
        self.stop()
        for connections in self.pool._idle.values():
            for connection, _ in connections:
                connection.close()

    def get(self, path):
        with environment():
            return self.pool.get(
                self.base + path,
                {"X-Test": "1"},
                "page"
            )

    def client_ports(self):
        return [port for port, *_ in self.server.seen]

    def test_returns_status_body_and_headers_and_counts_the_request(self):
        status, body, headers = self.get("/rest/a?b=c")
        self.assertEqual(
            (status, body, headers["X-Answered"]),
            (200, b"GET /rest/a?b=c", "yes")
        )
        self.meter.record.assert_called_once_with("page")

    def test_sends_method_and_body(self):
        with environment():
            status, body, _ = self.pool.request(
                "PUT",
                self.base + "/rank",
                {"Content-Type": "application/json"},
                "rank",
                body=b'{"a": 1}'
            )
        self.assertEqual(
            (status, body),
            (200, b'PUT /rank{"a": 1}')
        )
        self.assertEqual(
            self.server.seen[0][1:],
            ("PUT", "/rank", f"127.0.0.1:{self.server.server_address[1]}", b'{"a": 1}')
        )

    def test_reuses_the_connection(self):
        self.get("/one")
        self.get("/two")
        ports = self.client_ports()
        self.assertEqual(
            ports[0],
            ports[1]
        )

    def test_replaces_once_a_reused_connection_the_server_closed(self):
        self.server.close_silently = True
        self.get("/one")
        status, body, _ = self.get("/two")
        self.assertEqual(
            (status, body),
            (200, b"GET /two")
        )
        ports = self.client_ports()
        self.assertEqual(
            len(ports),
            2
        )
        self.assertNotEqual(
            ports[0],
            ports[1]
        )
        # The failed attempt counts too: it reached the server.
        self.assertEqual(
            self.meter.record.call_count,
            3
        )

    def test_a_new_connection_that_fails_is_not_retried(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        with environment():
            with self.assertRaises(ConnectionError):
                self.pool.get(
                    f"http://127.0.0.1:{port}/x",
                    {},
                    "page"
                )
        self.meter.record.assert_called_once_with("page")
        self.assertEqual(
            self.pool._idle,
            {}
        )

    def test_a_connection_the_server_announces_closed_is_not_kept(self):
        self.start(OldHandler)
        self.get("/one")
        self.get("/two")
        ports = self.client_ports()
        self.assertNotEqual(
            ports[0],
            ports[1]
        )
        self.assertEqual(
            self.pool._idle,
            {}
        )

    def test_an_idle_connection_past_its_delay_is_replaced(self):
        # On a clock still close to its origin: monotonic() starts from an undefined point, which can be the
        # machine's boot a few seconds earlier. Replaced exactly at the delay, and long after it.
        clock = 10
        for idle in (0, UPSTREAM_IDLE_S, 10 * UPSTREAM_IDLE_S):
            clock += idle
            with mock.patch.object(
                    upstream.time,
                    "monotonic",
                    return_value=clock
            ):
                self.get("/")
        self.assertEqual(
            len(set(self.client_ports())),
            3
        )
        self.assertEqual(
            len(self.pool._idle[urlsplit(self.base).netloc]),
            1
        )

    def test_an_idle_connection_within_its_delay_is_reused(self):
        self.get("/one")
        now = upstream.time.monotonic()
        with mock.patch.object(
                upstream.time,
                "monotonic",
                return_value=now + UPSTREAM_IDLE_S - 1
        ):
            self.get("/two")
        ports = self.client_ports()
        self.assertEqual(
            ports[0],
            ports[1]
        )

    def test_connections_beyond_the_cap_are_closed(self):
        with mock.patch.object(
                upstream,
                "UPSTREAM_MAX_IDLE_PER_HOST",
                1
        ):
            self.get("/one")
            first = self.pool._idle[urlsplit(self.base).netloc][0][0]
            extra = self.pool._connect(urlsplit(self.base))
            extra.connect()
            self.pool._release(
                urlsplit(self.base),
                extra
            )
        self.assertEqual(
            [connection for connection, _ in self.pool._idle[urlsplit(self.base).netloc]],
            [first]
        )
        self.assertIsNone(extra.sock)

    def test_goes_through_the_proxy_with_its_credentials(self):
        proxy = TunnellingProxy(self.server.server_address)
        self.addCleanup(proxy.close)
        with environment(http_proxy=f"http://us%40er:p%3Ass@127.0.0.1:{proxy.port}", no_proxy="other.invalid"):
            status, body, _ = self.pool.get(
                "http://jira.invalid:8080/rest/x",
                {},
                "page"
            )
        self.assertEqual(
            (status, body),
            (200, b"GET /rest/x")
        )
        lines = proxy.request_head.split("\r\n")
        self.assertTrue(
            lines[0].startswith("CONNECT jira.invalid:8080 "),
            lines[0]
        )
        self.assertIn(
            "Proxy-Authorization: Basic " + base64.b64encode(b"us@er:p:ss").decode(),
            lines
        )
        self.assertEqual(
            self.server.seen[0][3],
            "jira.invalid:8080"
        )


class ConnectTest(unittest.TestCase):
    """Which connection is opened, checked without opening it."""

    def connect(
            self,
            url,
            **proxies
    ):
        with environment(**proxies):
            return UpstreamPool._connect(urlsplit(url))

    def test_direct_https_on_default_port(self):
        connection = self.connect("https://jira.invalid/rest")
        self.assertIsInstance(
            connection,
            http.client.HTTPSConnection
        )
        self.assertEqual(
            (connection.host, connection.port, connection._tunnel_host),
            ("jira.invalid", 443, None)
        )

    def test_direct_http_on_default_port(self):
        connection = self.connect("http://jira.invalid/rest")
        self.assertNotIsInstance(
            connection,
            http.client.HTTPSConnection
        )
        self.assertEqual(
            (connection.host, connection.port),
            ("jira.invalid", 80)
        )

    def test_proxy_without_scheme_nor_port_nor_credentials(self):
        connection = self.connect(
            "https://jira.invalid/rest",
            https_proxy="proxy.invalid",
            no_proxy=""
        )
        self.assertIsInstance(
            connection,
            http.client.HTTPSConnection
        )
        self.assertEqual(
            (connection.host, connection.port, connection._tunnel_host, connection._tunnel_port),
            ("proxy.invalid", 80, "jira.invalid", 443)
        )
        self.assertNotIn(
            "Proxy-Authorization",
            connection._tunnel_headers
        )

    def test_proxy_user_without_password(self):
        connection = self.connect(
            "https://jira.invalid:8443/rest",
            https_proxy="http://user@proxy.invalid:3128",
            no_proxy=""
        )
        self.assertEqual(
            (connection.host, connection.port, connection._tunnel_port),
            ("proxy.invalid", 3128, 8443)
        )
        self.assertEqual(
            connection._tunnel_headers["Proxy-Authorization"],
            "Basic " + base64.b64encode(b"user:").decode()
        )

    def test_host_listed_in_no_proxy_bypasses_the_proxy(self):
        connection = self.connect(
            "https://jira.invalid/rest",
            https_proxy="http://proxy.invalid:3128",
            no_proxy="jira.invalid"
        )
        self.assertEqual(
            (connection.host, connection._tunnel_host),
            ("jira.invalid", None)
        )
