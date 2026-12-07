"""Jira Cloud's dialect of the fake Jira's answers.

The board is the same as on Server / Data Center: only how Jira Cloud tells it differs, and that is translated
here, after the board has answered, so that the Server answers stay exactly what they were. The shapes follow
what a real Cloud site answers (company-managed project), with the scenario's invented content:

- people are known by an account id, with no login ("name") nor key;
- the board and the backlog repeat the types, priorities, statuses and epics on each issue instead of listing
  them once (entityData), and give the assignee's account id apart from a legacy "assignee" key;
- the agile API leaves an epic's name empty and gives its title as "summary";
- the backlog writes the word "None" for the dates of a sprint not scheduled yet;
- a quick filter's JQL names people by account id;
- rest/api/2/search is gone (410), replaced by rest/api/2/search/jql, which pages with a token.

Not reproduced: a real site answers an attachment with a 303 to a signed link on api.media.atlassian.com, which
the relay follows (tests/test_handler.py); here the attachments are served directly, as on Server.
"""
import re
import uuid

# Prefix of the account ids of Atlassian accounts, followed by a UUID.
ACCOUNT_PREFIX = "557058:"
# "assignee = login" in a quick filter: a login, not a JQL function such as currentUser().
PERSON_JQL = re.compile(r"^(\s*assignee\s*=\s*)([\w.@-]+)\s*$")


def account_id(login):
    """The same account id for the same login, at every start: a page reloaded keeps knowing who is who."""
    return ACCOUNT_PREFIX + str(uuid.uuid5(uuid.NAMESPACE_URL, f"camelopard-demo/{login}"))


def legacy_key(login):
    """The user key Cloud still puts in a board's "assignee", which no other request knows."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"camelopard-demo-key/{login}"))


def login_of(account, logins):
    """The login behind an account id, among the board's people; None when nobody has it."""
    return next((login for login in logins if account_id(login) == account), None)


def translate(
        path,
        payload
):
    """The Server answer to `path`, as Jira Cloud gives it."""
    if path == "/rest/greenhopper/1.0/xboard/work/allData.json":
        payload = board_data(
            payload,
            payload["issuesData"]["issues"]
        )
    elif path == "/rest/greenhopper/1.0/xboard/plan/backlog/data.json":
        payload = backlog_data(payload)
    elif path == "/rest/greenhopper/1.0/rapidviewconfig/editmodel.json":
        for quick_filter in payload["quickFilterConfig"]["quickFilters"]:
            quick_filter["query"] = PERSON_JQL.sub(
                lambda match: match.group(1) + account_id(match.group(2)),
                quick_filter["query"]
            )
    elif path.startswith("/rest/agile/1.0/board/") and "issues" in payload:
        for issue in payload["issues"]:
            epic = issue["fields"].get("epic")
            if epic:
                epic["summary"], epic["name"] = epic["name"], ""
    return people(payload)


def board_data(
        payload,
        issues
):
    entities = payload.pop("entityData")
    for issue in issues:
        status = entities["statuses"][issue["statusId"]]
        issue["status"] = status["status"]
        epic_id = issue.pop("epicId", None)
        if epic_id is not None:
            epic = entities["epics"][str(epic_id)]["epicField"]
            issue["epic"] = epic["epicKey"]
            issue["epicField"] = {
                "id": epic["id"],
                "label": epic["label"],
                "issueId": int(epic_id),
                "summary": epic["text"],
                "epicKey": epic["epicKey"],
                "epicColor": epic["epicColor"],
            }
        login = issue.get("assignee")
        if login:
            issue["assignee"] = issue["assigneeKey"] = legacy_key(login)
            issue["assigneeAccountId"] = account_id(login)
    return payload


def backlog_data(payload):
    epics = payload["entityData"]["epics"]
    payload["epicData"] = {
        "epics": [
            {
                "id": int(epic_id),
                "key": epic["epicField"]["epicKey"],
                "summary": epic["epicField"]["text"],
                "epicColor": epic["epicField"]["epicColor"],
            }
            for epic_id, epic in epics.items()
        ],
    }
    for sprint in payload["sprints"]:
        for field in ("startDate", "endDate"):
            sprint.setdefault(field, "None")
    return board_data(
        payload,
        payload["issues"]
    )


def people(value):
    """Every user object known by its account id rather than its login, every assignee change too."""
    if isinstance(value, list):
        return [people(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "displayName" in value and "name" in value:
        login = value.get("name")
        value = {key: item for key, item in value.items() if key not in ("name", "key")}
        value["accountId"] = account_id(login)
        value["self"] = value["self"].split("?")[0] + f"?accountId={value['accountId']}"
        return value
    if value.get("field") == "assignee":
        value = dict(value)
        for side in ("from", "to"):
            if value.get(side):
                value[side] = account_id(value[side])
    return {key: people(item) for key, item in value.items()}


def search_page(
        answer,
        start
):
    """A page of rest/api/2/search, as rest/api/2/search/jql gives it: a token for the next one, no total."""
    end = start + len(answer["issues"])
    page = {"issues": answer["issues"], "isLast": end >= answer["total"]}
    if not page["isLast"]:
        page["nextPageToken"] = f"page-{end}"
    return page


def page_start(token):
    return int(token[len("page-"):]) if token else 0
