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
            raise JiraError(f"Jira {status} on {path.split('?')[0]}")
        return json.loads(body)


def authorization(
        token,
        email=None
):
    """The Authorization header: the PAT as a Bearer on Server / Data Center, Basic e-mail:token on Cloud."""
    if email is None:
        return "Bearer " + token
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


class JiraError(Exception):
    pass
