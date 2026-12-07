import http.client
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .constants import (
    ACTIVITY_COMMENT_LENGTH,
    ACTIVITY_FIELDS,
    BASE_DETAIL_FIELDS,
    FULL_SYNC_INTERVAL_S,
    ISSUE_EXPAND,
    MAX_RETRY_AFTER_S,
    SEARCH_PAGE_SIZE,
    CHECKED_MARGIN_S,
    DEFAULT_WATCH_INTERVAL_S,
    SYNC_OVERLAP_MIN,
    WATCH_TTL_S,
)
from .files import write_json
from .jira import JiraError
from .workflow import Workflows, workflow_of


class IssueMirror:
    """Local copy of the board's issues: one JSON file per issue, written atomically."""

    def __init__(
            self,
            directory,
            jira,
            board_id,
            fields,
            watch_interval_s=DEFAULT_WATCH_INTERVAL_S,
            cloud=False
    ):
        self._issues = Path(directory) / str(board_id) / "issues"
        self._state_file = Path(directory) / str(board_id) / "sync-state.json"
        self._issues.mkdir(parents=True, exist_ok=True)
        self._jira = jira
        self._board_id = board_id
        self._fields = fields
        self._cloud = cloud
        self.watch_interval_s = watch_interval_s
        # How long the last pass vouches for the copies it found unchanged: until the next one is due.
        self.checked_fresh_s = watch_interval_s + CHECKED_MARGIN_S
        # What determines the content of a local copy: if it changes, the next pass is a full one.
        self._signature = f"{fields}&expand={ISSUE_EXPAND}"
        self._lock = threading.Lock()
        self._watched_at = None
        self.workflows = Workflows(Path(directory) / str(board_id) / "workflows.json")
        # Last time a pass found an issue that differs from its local copy (epoch seconds): the page reloads
        # its board when it is older.
        self.changed_at = None
        # When each issue last changed in Jira (epoch milliseconds), its labels and reporter: read from the files at
        # the first question, then kept up to date by every write, so that the page's frequent polling and
        # its board refreshes read no file.
        self._updated = None
        self._labels = None
        self._reporters = None
        # Start of the last pass (epoch seconds), and the issues of the sprints it covered: the ones the
        # full pass found, then those the incremental passes rewrote. An issue removed from the sprints
        # only leaves at the next full pass: its detail is then fetched as if it had never been checked.
        self._checked_at = None
        self._in_sprints = frozenset()
        self._updated_lock = threading.Lock()

    def read(self, key):
        try:
            return json.loads((self._issues / f"{key}.json").read_bytes())
        except (FileNotFoundError, ValueError):
            return None

    def sync_issue(self, key):
        issue = self._jira.get_json(
            f"rest/api/2/issue/{key}?fields={self._fields}&expand={ISSUE_EXPAND}",
            "detail"
        )
        return self._write(issue)

    def watch(self):
        """A page is showing the board: until WATCH_TTL_S without news from it, passes run every
        watch_interval_s."""
        self._watched_at = time.monotonic()

    def watched(self):
        return self._watched_at is not None and time.monotonic() - self._watched_at < WATCH_TTL_S

    def sync_board(self, refresh_sprints=True):
        """Full pass if the last one is more than a day old, incremental otherwise; returns the number of issues
        written. One pass at a time.
        An incremental pass first asks only for the modification date of recently updated issues, then the
        whole of those that differ from their local copy: frequent passes stay light, and an issue already
        resynced after a write from the page is not fetched again."""
        with self._lock:
            state = self._read_state()
            now = time.time()
            # Field list changed: existing copies lack the new fields, so the pass is a full one.
            full = state.get("fields") != self._signature or now - state["fullSyncAt"] > FULL_SYNC_INTERVAL_S
            # Active sprints rarely change: the frequent passes reuse those of the last regular one.
            if refresh_sprints or full or "sprints" not in state:
                state["sprints"] = [sprint["id"] for sprint in self._jira.get_json(
                    f"rest/agile/1.0/board/{self._board_id}/sprint?state=active",
                    "sync"
                )["values"]]
            if not state["sprints"]:
                return 0
            jql = f"sprint in ({','.join(str(sprint) for sprint in state['sprints'])})"
            if full:
                issues = self._search(jql)
            else:
                minutes = int((now - state["syncAt"]) / 60) + SYNC_OVERLAP_MIN
                issues = self._search_changed(f"{jql} AND updated >= -{minutes}m")
            written = set()
            for issue in issues:
                previous = self.read(issue["key"])
                if not previous or previous["data"]["fields"].get("updated") != issue["fields"].get("updated"):
                    self.changed_at = time.time()
                self._write(issue)
                written.add(issue["key"])
            # Replaced rather than updated: the server's threads read it without the lock.
            self._in_sprints = frozenset(written) if full else self._in_sprints | written
            self._checked_at = now
            state["syncAt"] = now
            if full:
                state["fullSyncAt"] = now
                state["fields"] = self._signature
            state["lastCount"] = len(written)
            write_json(
                self._state_file,
                state
            )
            return len(written)

    def checked_at(self, key):
        """When Jira last confirmed the copy of the issue (epoch seconds): the start of the last pass, if the
        issue is one of the sprints it covered; None otherwise."""
        return self._checked_at if key in self._in_sprints else None

    def status(self):
        state = self._read_state()
        return {
            "syncedAt": iso(state["syncAt"]) if "syncAt" in state else None,
            "fullSyncedAt": iso(state["fullSyncAt"]) if "fullSyncAt" in state else None,
            "issues": sum(1 for _ in self._issues.glob("*.json")),
            "directory": str(self._issues),
        }

    def recently_updated(self, minutes):
        """Issues changed in Jira in the last minutes: {key: epoch milliseconds}."""
        since = (time.time() - minutes * 60) * 1000
        return {key: at for key, at in self._updated_since(since)}

    def activity(self, since_ms):
        """Moves between statuses, assignments and comments made since since_ms, per issue, the most recent
        activity first. Read from the local copy only: no Jira request."""
        issues = []
        for key, _ in self._updated_since(since_ms):
            entry = self.read(key)
            changes = entry and issue_changes(
                entry["data"],
                since_ms
            )
            if changes:
                fields = entry["data"].get("fields", {})
                issues.append({
                    "key": key,
                    "summary": fields.get("summary"),
                    "assignee": person(fields.get("assignee")),
                    "changes": changes,
                })
        issues.sort(
            key=lambda issue: issue["changes"][-1]["at"],
            reverse=True
        )
        return issues

    def labels(self):
        """Labels of every issue of the local copy, {key: labels}: the board's cards show them, and Jira's
        board answer lacks them."""
        with self._updated_lock:
            self._load_index()
            return dict(self._labels)

    def reporters(self):
        """Reporter of every issue of the local copy, {key: {"login", "name"}} or None: the filters offer
        it, and Jira's board answer lacks it."""
        with self._updated_lock:
            self._load_index()
            return dict(self._reporters)

    def _updated_since(self, since_ms):
        with self._updated_lock:
            self._load_index()
            return [(key, at) for key, at in self._updated.items() if at >= since_ms]

    def _load_index(self):
        if self._updated is None:
            self._updated, self._labels, self._reporters = {}, {}, {}
            for path in self._issues.glob("*.json"):
                entry = self.read(path.stem)
                if entry:
                    self._note(entry["data"])

    def _note(self, issue):
        fields = issue.get("fields", {})
        at = jira_time(fields.get("updated"))
        if at is not None:
            self._updated[issue["key"]] = at
        self._labels[issue["key"]] = fields.get("labels") or []
        reporter = fields.get("reporter")
        self._reporters[issue["key"]] = reporter and {
            "login": reporter.get("name"),
            "name": reporter.get("displayName"),
            "avatar": (reporter.get("avatarUrls") or {}).get("48x48"),
        }

    def _search_changed(self, jql):
        stale = [
            issue["key"] for issue in self._search(
                jql,
                "updated",
                light=True
            )
            if (self.read(issue["key"]) or {}).get("data", {}).get("fields", {}).get("updated") != issue["fields"].get("updated")
        ]
        for start in range(0, len(stale), SEARCH_PAGE_SIZE):
            yield from self._search(f"key in ({','.join(stale[start:start + SEARCH_PAGE_SIZE])})")

    def _search(
            self,
            jql,
            fields=None,
            light=False
    ):
        expand = "" if light else f"&expand={ISSUE_EXPAND}"
        if self._cloud:
            yield from self._search_cloud(f"jql={quote(jql)}&fields={fields or self._fields}{expand}")
            return
        start = 0
        while True:
            page = self._jira.get_json(
                f"rest/api/2/search?jql={quote(jql)}&fields={fields or self._fields}{expand}"
                f"&startAt={start}&maxResults={SEARCH_PAGE_SIZE}",
                "sync"
            )
            yield from page["issues"]
            start += len(page["issues"])
            if not page["issues"] or start >= page["total"]:
                return

    def _search_cloud(self, query):
        # Cloud has retired rest/api/2/search (410 Gone): its successor pages with a token, and gives no total.
        token = None
        while True:
            page = self._jira.get_json(
                f"rest/api/2/search/jql?{query}&maxResults={SEARCH_PAGE_SIZE}"
                + (f"&nextPageToken={quote(token)}" if token else ""),
                "sync"
            )
            yield from page["issues"]
            token = page.get("nextPageToken")
            if not page["issues"] or page.get("isLast", True) or not token:
                return

    def _write(self, issue):
        if self._cloud:
            name_people(issue)
        # Only the workflow's graph needs them: the transitions of the moment are read again before a move.
        transitions = issue.pop("transitions", None)
        if transitions is not None:
            self.workflows.learn(
                workflow_of(issue),
                issue["fields"]["status"],
                transitions
            )
        if "changelog" in issue:
            # Before slimming: the history's status changes carry the status ids the workflow's graph needs.
            if "issuetype" in issue["fields"]:
                self.workflows.learn_history(
                    workflow_of(issue),
                    issue["changelog"].get("histories", [])
                )
            issue["changelog"] = {"histories": [slim_history(history) for history in issue["changelog"].get("histories", [])]}
        entry = {"key": issue["key"], "syncedAt": iso(time.time()), "data": issue}
        write_json(
            self._issues / f"{issue['key']}.json",
            entry
        )
        with self._updated_lock:
            if self._updated is not None:
                self._note(issue)
        return entry

    def _read_state(self):
        try:
            return json.loads(self._state_file.read_bytes())
        except (FileNotFoundError, ValueError):
            return {}


def detail_fields(custom_fields):
    """Fields requested from Jira: the standard fields, plus the configured custom fields."""
    return ",".join([BASE_DETAIL_FIELDS, *sorted(set(custom_fields.values()))])


def slim_history(history):
    """A history entry reduced to what the detail panel shows: Jira repeats the whole author (e-mail, four
    avatar sizes…) on every change, which doubles the weight of the issue."""
    author = history.get("author") or {}
    return {
        "author": {
            "name": author.get("name"),
            "displayName": author.get("displayName"),
            "avatarUrls": {"48x48": (author.get("avatarUrls") or {}).get("48x48")},
        },
        "created": history.get("created"),
        "items": [
            {"field": item.get("field"), "from": item.get("fromString"), "to": item.get("toString")}
            for item in history.get("items", [])
        ],
    }


def issue_changes(
        issue,
        since_ms
):
    """The issue's status and assignee changes and its comments since since_ms, oldest first."""
    changes = []
    for history in (issue.get("changelog") or {}).get("histories", []):
        at = jira_time(history.get("created"))
        if at is None or at < since_ms:
            continue
        for item in history.get("items", []):
            if item.get("field") in ACTIVITY_FIELDS:
                changes.append({
                    "at": at,
                    "author": person(history.get("author")),
                    "kind": item["field"],
                    "from": item.get("from"),
                    "to": item.get("to"),
                })
    for comment in (issue.get("fields", {}).get("comment") or {}).get("comments", []):
        at = jira_time(comment.get("created"))
        if at is not None and at >= since_ms:
            body = " ".join((comment.get("body") or "").split())
            changes.append({
                "at": at,
                "author": person(comment.get("author")),
                "kind": "comment",
                "text": body if len(body) <= ACTIVITY_COMMENT_LENGTH else body[:ACTIVITY_COMMENT_LENGTH - 1] + "…",
            })
    changes.sort(key=lambda change: change["at"])
    return changes


def name_people(value):
    """Gives every Cloud user object of an issue the login Server / Data Center has, its account id: Cloud
    has no login. Everything after the copy, here and in the page, then knows people by "name" alone."""
    if isinstance(value, dict):
        if "accountId" in value and "name" not in value:
            value["name"] = value["accountId"]
        for item in value.values():
            name_people(item)
    elif isinstance(value, list):
        for item in value:
            name_people(item)
    return value


def person(user):
    return user and {"name": user.get("name"), "displayName": user.get("displayName")}


def iso(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).isoformat(timespec="seconds")


def jira_time(text):
    """Epoch milliseconds of a Jira date ("2026-01-02T10:00:00.000+0100"); None if missing or unreadable."""
    try:
        return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def run_background_sync(
        mirror,
        interval_s,
        quiet
):
    """A pass every interval_s; every mirror.watch_interval_s while a page is watching, so that a change made
    in Jira shows in it within a minute rather than five."""
    last_regular = None
    while True:
        started = time.monotonic()
        pause_s = min(interval_s, mirror.watch_interval_s)
        regular = last_regular is None or started - last_regular >= interval_s
        if regular or mirror.watched():
            if regular:
                last_regular = started
            try:
                written = mirror.sync_board(refresh_sprints=regular)
                # The frequent passes mostly find nothing: only the regular ones are always logged.
                if not quiet and (regular or written):
                    print(f"[mirror] {written} issue(s) synced in {time.monotonic() - started:.1f} s", flush=True)
            except JiraError as error:
                print(f"[mirror] sync failed: {error}", flush=True)
                # A pass before the time Jira asks for would be refused too, and counted against its limit.
                pause_s = max(pause_s, min(error.retry_after_s or pause_s, MAX_RETRY_AFTER_S))
            except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
                print(f"[mirror] sync failed: {error}", flush=True)
        time.sleep(pause_s)
