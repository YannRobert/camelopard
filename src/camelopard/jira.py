import base64
import gzip
import json


class JiraClient:
    """JSON reads from Jira, through the relay's connection pool."""

    def __init__(
            self,
            host,
            token,
            upstream,
            email=None
    ):
        self._host = host
        self._upstream = upstream
        # Jira Cloud has no personal access token: it takes an Atlassian account's e-mail and API token.
        self.cloud = email is not None
        self.authorization = authorization(
            token,
            email
        )

    def get_json(
            self,
            path,
            origin
    ):
        status, body, headers = self._upstream.get(
            f"{self._host}/{path}",
            {"Authorization": self.authorization, "Accept-Encoding": "gzip", "Accept": "application/json"},
            origin
        )
        if headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        if status != 200:
            raise JiraError(
                f"Jira {status} on {path.split('?')[0]}",
                retry_after_s(headers)
            )
        return json.loads(body)


def authorization(
        token,
        email=None
):
    """The Authorization header: the PAT as a Bearer on Server / Data Center, Basic e-mail:token on Cloud."""
    if email is None:
        return "Bearer " + token
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


def retry_after_s(headers):
    """The seconds Jira asks to wait before the next request (Retry-After), or None: Cloud gives them with
    its 429 once its rate limit is reached. A date instead of seconds is ignored, Jira does not send one."""
    value = headers.get("Retry-After", "").strip()
    return int(value) if value.isdigit() else None


class JiraError(Exception):

    def __init__(
            self,
            message,
            retry_after_s=None
    ):
        super().__init__(message)
        self.retry_after_s = retry_after_s
