# Camelopard

[![CI](https://github.com/YannRobert/camelopard/actions/workflows/ci.yml/badge.svg)](https://github.com/YannRobert/camelopard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Created and maintained by [Yann Robert](https://github.com/YannRobert) · Website: <https://yannrobert.github.io/camelopard/>

[![Camelopard showing a sprint board: To Do, In Progress and Code Review columns with issue cards, quick filters and the sprint's remaining days.](https://yannrobert.github.io/camelopard/board-light.png)](https://yannrobert.github.io/camelopard/)

*A sprint board in Camelopard, on the demo dataset: [take the tour](https://yannrobert.github.io/camelopard/tour.html),
or [try it](#trying-it-without-jira) without a Jira.*

**A blazing-fast alternative to the Jira web UI for your sprint board.** It shows the board of a
Jira Server / Data Center or Jira Cloud sprint — columns, issues, epics, and a detail panel with description,
comments and history — and every click answers instantly.

**How it works.** It is a small proxy that runs on your machine (Python, standard library only). It
keeps a local cache of the Jira data it shows and refreshes it regularly in the background, so the page
reads from the cache instead of waiting for Jira. Navigation is instant, without trading away freshness:
the board and open issues are kept up to date without you having to press F5.

**Mostly for reading, with a few edits.** It was designed for consulting the board, but it can
already move issues by dragging a card by one of its grips (⠿, top left and bottom right): within its column to reorder it, or to another
column to change its status. It can also change an issue's assignee from the detail panel (click the
assignee, or press `Shift+A`).

**Who put it there.** Next to the status and the assignee, the detail panel says in grey who last set them
and how long ago, or "since creation" when they never changed: no scrolling through the history to find
out who moved or assigned the issue.

**Moving an issue where the workflow does not lead directly.** When the workflow only reaches a status
through others (A → B → C → D, or from C back to B through D and A), dropping the card in the target
column is enough: it finds the shortest path, asks for confirmation, and applies the transitions one
after the other. A column holding several statuses leads to the first one of the board's configuration that a
path reaches. If Jira refuses one of them (a required field, a condition), the issue is brought back to
its starting status when the workflow allows it. Jira only shows a workflow to its administrators: the tool
learns it from the transitions Jira offers for the board's issues and from the status changes in their
history, and keeps it in the local copy. A column no known path leads to refuses the card. Jira often
changes a moved issue by itself (a post-function, an automation rule assigning whoever moved it): the card
takes what the move's answer already holds, and the issue is read again 5 and 20 seconds later (one Jira
request each) so that its card follows without reloading the board. The card stays in the column it was
dropped in: a read made just after the move can still give the former status. If the last read finds the
issue in another column, the board is reloaded and Jira's board settles it.

**Sharing a list of issues.** `Ctrl+C` copies the open issue, or the cards picked with Ctrl + click
(Cmd + click on a Mac) or Shift + click (a range), one line per issue (key and summary; with a link to
Jira when pasted into a mail or a chat). Picking a second card closes the detail; a bar above the board
then assigns the picked issues or moves them to a column, after a confirmation listing each one (and the
issues no known path can move, left as is).

**Filtering by status, reporter and more.** Besides the quick filters and labels, the button beside the
stand-up's opens a panel with the criteria of Jira's basic search: status, reporter, type, priority and epic,
each listing the values found in the sprint with how many issues the other criteria leave for them (a value
that would show nothing is dimmed). Values of one criterion add up,
criteria narrow: a column merging several statuses ("New", "Grooming"…) can then show only one of them.
The button counts the values picked, the address keeps them, and the clear button beside the search clears
them too. The reporter comes from the local copy: no Jira request.

**Planned sprints.** The sprint list also offers the sprints planned after the active ones, which Jira only
shows in its backlog: their issues are laid out in the board's columns, can be ranked, assigned and moved
like any other, so picking up the next sprint's work early is visible. They are read on demand (one request
per page of 50 issues, at each refresh while shown), the list of planned sprints along with the board's
settings; the local copy keeps following the active sprints only.

**Following a link to an issue.** In the detail, a link to an issue (in its description, its comments,
its epic or its links) opens that issue in the panel rather than in a Jira tab;
Ctrl + click (Cmd + click on a Mac) still opens it in Jira. The address names the open issue
(`?issue=KEY`): reloaded or shared, the page opens it again.

**Reading what changed in a description.** Jira's history strikes the whole former text through, then
gives the whole new one: past a few lines, the change is lost in them. In the detail's history, a change
longer than a line reads "+3 −2 lines"; clicking it opens a dialog with only the lines that changed, as
`git diff` does, a few unchanged ones around them and the rest folded. Within an edited line the words
that changed are marked. The dialog shows one column or the two versions side by side (the choice is
remembered), and "Whole text" unfolds everything. Line breaks and trailing spaces are ignored: Jira
switches between `\r\n` and `\n` from one save to the next, which would otherwise mark every line.

## Trying it without Jira

```bash
python3 demo/run.py
```

This opens a fictional board (an imaginary online bookshop and its team), served by a fake Jira
that runs on your machine: no Jira, no token, no configuration. Its history is placed relative to the
moment you start it, and colleagues keep moving issues and commenting while it runs, so that the live
refresh, the stand-up and the notifications have something to show. Moves, ranking, assignments and
planning from the backlog work; nothing is kept once it stops. `python3 demo/run.py --cloud` makes the fake
Jira answer as Jira Cloud. `python3 demo/run.py --help` lists the options and the other boards.

## Requirements

- **Python 3.8+** (nothing to install).
- **Jira Server, Data Center or Cloud**, with a Scrum board.
- Credentials in the environment, which depend on the Jira:
  - **Server / Data Center**: a personal access token in `JIRA_PAT`
    (Jira: avatar > Profile > Personal Access Tokens > Create token).
  - **Cloud**: the e-mail of your Atlassian account in `JIRA_EMAIL`, and an API token in `JIRA_API_TOKEN`
    (<https://id.atlassian.com/manage-profile/security/api-tokens> > Create API token, without scopes).

  Both kinds may be set side by side: Camelopard uses the one its Jira takes.

## Configuration

Copy [`camelopard.example.json`](camelopard.example.json) to the user configuration directory, then adapt it:

| System | Configuration file |
|---|---|
| Linux | `$XDG_CONFIG_HOME/camelopard/config.json` (defaults to `~/.config/camelopard/config.json`) |
| macOS | `~/Library/Application Support/camelopard/config.json` |
| Windows | `%APPDATA%\camelopard\config.json` |

Creating it takes a few minutes with a text editor:

1. **Copy the template** from the repository root to the file of the table above, creating its directory
   first. On Linux:
   `mkdir -p ~/.config/camelopard && cp camelopard.example.json ~/.config/camelopard/config.json`
2. **`jiraHost`**: the address of Jira, as in your browser before `/browse/…` or `/secure/…`.
3. **`boardId`**: open the board in Jira; it is the number after `rapidView=` in the address bar (on Cloud,
   the number after `/boards/`).
4. **`fields`**: while logged in to Jira, open `<jiraHost>/rest/api/2/field` in the browser. It lists
   every field as JSON: search (Ctrl+F) for the name shown on an issue, for instance `Story Points`, and
   copy its `"id"` (`customfield_…`). Remove the roles you do not need; `"fields": {}` is valid.
5. **`views`** (optional): see below.
6. **Start the server** (see [Running](#running)). If the file is missing, it prints the path it expects;
   if it is invalid, it names the faulty key and stops.

```json
{
  "jiraHost": "https://jira.example.com",
  "boardId": 42,
  "fields": {
    "storyPoints": "customfield_12345",
    "sprints": "customfield_12346"
  }
}
```

- `jiraHost`: URL of the Jira instance. A Cloud site (`https://<site>.atlassian.net`) is recognised as
  such.
- `cloud` (optional): `true` for a Cloud site under a domain of its own, `false` to treat an
  `atlassian.net` address as Server / Data Center. Left out, the address decides.
- `boardId`: id of the board, the `rapidView=` of its URL.
- `fields`: custom fields shown in the detail panel. Their id differs from one instance to another
  (step 4 above). A role left out is not shown.
  Known roles:

| Role | Expected content |
|---|---|
| `storyPoints` | number |
| `sprints` | sprints of the issue |
| `criticality` | select list |
| `developer`, `tester` | user |
| `environments` | multi-select |
| `deliveredAt`, `installedAt`, `acceptedAt` | date |

- `views` (optional): splits a board with many columns into views, for instance Dev and QA. Each view
  starts at column `from` (name as shown on the board, case-insensitive) and stops where the next view
  starts; a view showing the whole board is added, and keys 1, 2, 3… switch between them. The first view
  is the default one. Without `views`, the whole board is shown. The backlog view (`B`) is always there.

```json
"views": [
  { "label": "Dev", "from": "To Do" },
  { "label": "QA", "from": "Ready for QA" }
]
```

- `recentMinutes` (optional, default `120`): the cards of issues changed in Jira for less than this many
  minutes get a colored edge on their right side, so that what colleagues just changed catches the eye. `0` turns it off.
- `automation` (optional): the logins of the accounts Jira's automation rules act as, for instance
  `["automation"]`; on Cloud, which has no logins, their account ids (the end of the address of their
  profile page, `…/jira/people/<account id>`). Nothing in Jira tells them from a person: listed here, they are set apart at the end of
  the stand-up's round, after the unassigned issues, and the round passes over them; what they did is shown
  when they are picked.

`--jira-host` and `--board` override the file; `--config` points to another one.

## Running

- **Windows**: double-click `open.cmd` (after running `setx JIRA_PAT "the-token"` once, or for Cloud
  `setx JIRA_EMAIL "your-atlassian-e-mail"` and `setx JIRA_API_TOKEN "the-token"`). For a
  shortcut: right-click > Send to > Desktop, then rename it "Camelopard".
- **Linux / macOS**: `./open.sh` (after adding `export JIRA_PAT="the-token"` to `~/.profile` or
  `~/.zshrc`, or for Cloud `export JIRA_EMAIL="your-atlassian-e-mail" JIRA_API_TOKEN="the-token"`).

The launcher finds Python, starts the server and opens the browser; launching it again simply reopens
the board. Options are passed through (`./open.sh --port 9101`). Without a launcher:

```bash
cd src && python3 -m camelopard --open
```

To keep the server running after the terminal closes (Linux / macOS): `./start.sh` starts it in the
background with `nohup` (same options as `open.sh`, browser not opened), `./stop.sh` stops it. The pid and
the log sit in the [local copy](#local-copy)'s directory.

Then open <http://localhost:8766>.

### Starting with the computer

Nothing here needs administrator rights: the server runs as you.

- **Linux**: a systemd user service. The token goes in a file only you can read, since a service does not
  read `~/.profile`: `install -m 600 /dev/null ~/.config/sprint-board.env`, then write
  `JIRA_PAT=the-token` in it (for Cloud, `JIRA_EMAIL=…` and `JIRA_API_TOKEN=…` on two lines). Then create `~/.config/systemd/user/sprint-board.service` (adapt the path to the
  repository) and run `systemctl --user enable --now sprint-board`:

  ```ini
  [Unit]
  Description=Sprint board

  [Service]
  WorkingDirectory=%h/camelopard/src
  EnvironmentFile=%h/.config/sprint-board.env
  ExecStart=/usr/bin/python3 -u -m camelopard --quiet
  Restart=on-failure
  RestartSec=10
  NoNewPrivileges=yes

  [Install]
  WantedBy=default.target
  ```

  It starts with your session (`loginctl enable-linger`, when allowed, starts it at boot instead). Logs:
  `journalctl --user -u sprint-board`. While the service runs, use `systemctl --user stop|restart sprint-board` rather
  than `start.sh` / `stop.sh`.
- **WSL**: the same service, provided systemd is enabled (`systemd=true` under `[boot]` in
  `/etc/wsl.conf`): it starts with the distribution, at the first WSL window. To have WSL itself start at
  logon, and keep running once no WSL window is open, a script in the Windows startup folder (`Win+R`,
  `shell:startup`), for instance `sprint-board.vbs`, can start it hidden:

  ```vbscript
  CreateObject("WScript.Shell").Run "wsl.exe -d Ubuntu --exec sh -c ""XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user start sprint-board.service; exec sleep infinity""", 0, False
  ```

- **macOS**: a LaunchAgent, `~/Library/LaunchAgents/sprint-board.plist`, running `python3 -u -m camelopard --quiet`
  in the repository's `src` directory with `JIRA_PAT` (or `JIRA_EMAIL` and `JIRA_API_TOKEN`) in its `EnvironmentVariables`, and `RunAtLoad`
  set; then `launchctl load ~/Library/LaunchAgents/sprint-board.plist`. Keep the file `chmod 600`: it holds the token.
- **Windows**: a shortcut to `open.cmd` in the startup folder (`Win+R`, `shell:startup`); it also opens
  the browser.

### Options

| Option | Default | Purpose |
|---|---|---|
| `--config` | see [Configuration](#configuration) | configuration file |
| `--jira-host` | `jiraHost` from the configuration | URL of the Jira instance |
| `--board` | `boardId` from the configuration | Jira board id (`rapidView`) |
| `--port` | `8766` | local listening port |
| `--mirror-dir` | see [Local copy](#local-copy) | directory of the local copy of issues |
| `--sync-interval` | `300` | seconds between two incremental background syncs |
| `--watch-interval` | `30` | the same while a page is visible: fewer Jira requests when longer, changes made elsewhere show later |
| `--quiet` | — | do not log every request |
| `--open` | — | open the browser once the server is ready |

### Search

Every word must match the key, summary, assignee, epic, labels, type, status or priority (accents and case
ignored, part of a word is enough). Keywords narrow a word to one field, and a leading `-` excludes:

| Keyword | Matches |
|---|---|
| `type:bug`, `status:"in progress"`, `priority:high` (`prio:`) | type, status, priority name |
| `label:back`, `epic:login` | a label, the epic's name or key |
| `@alice`, `@me`, `@none` | assignee (login, name or first name), me, unassigned |
| `-label:back`, `-@me`, `-"won't fix"` | anything but |

## How it works

```
browser ──► http://localhost:8766 ──► Jira
            (src/camelopard)              (JIRA_PAT as Bearer, or on Cloud
                                           JIRA_EMAIL:JIRA_API_TOKEN as Basic)
```

| Route | Purpose |
|---|---|
| `GET /` | the page (`src/camelopard/static/index.html`, configuration injected) |
| `GET /static/<file>` | the page's style and scripts (`page.css`, `page.mjs`, `logic.mjs`), revalidated at every load |
| `GET /jira/<path>` | relay to Jira, restricted to an allow-list of paths |
| `GET /issue/<key>` | local copy of the issue; `?sync=1` resyncs it (`&force=1` ignores freshness) |
| `GET /transitions/<key>` | transitions available from the issue's status, and the known paths to the others |
| `PUT /rank` | reorders an issue on the board or in the backlog — one of the four possible writes |
| `PUT /assignee` | changes an issue's assignee (`null` unassigns) |
| `PUT /transition` | brings an issue to a status, through the transitions of the path |
| `PUT /sprint` | moves an issue to a sprint (`null`: to the backlog), then ranks it next to its neighbour if one is given |
| `GET /activity?since=<ms>` | status moves, assignments and comments since then, per issue, from the local copy (a month at most) |
| `GET /stats` | requests made to Jira over 1, 5 and 15 minutes, by origin; `?summary=1` gives the totals only (the header's counter) |
| `GET /changes` | when the background sync last found a changed issue, and the recently changed issues; tells the server a page is watching, unless `?watch=0` |
| `GET /labels` | labels of every issue of the local copy (Jira's board answer lacks them) |
| `GET /mirror/status` | state of the local copy |

- **Board in one call**: `allData.json`, the endpoint used by Jira's own board page. Its labels come from
  the local copy. Quick filters on the assignee, the labels or the issue type are evaluated by the page;
  any other costs another whole board, asked for only while the filter is switched on. Whoever holds issues
  on the board without a quick filter on them is added to the People list, after the board's filters, as a
  filter on the assignee the page evaluates too.
- **Backlog** (`B`, or the Backlog button next to the views): the sprints not closed, then the backlog,
  one line per issue in rank order, as on Jira's backlog page. Each section folds, and the fold is
  remembered. It is read only while shown, in one call to `data.json` (Jira's backlog page endpoint), plus
  the labels of the sprints to come and of the backlog (agile API, by 50); it refreshes with the board.
  `data.json` ignores quick filters: one Jira evaluates is asked of the agile API with its JQL, section by
  section, and only once turned on. A line dragged by its grip is ranked within its section, or moved to
  another sprint or to the backlog, where it is dropped.
- **Local copy**: one JSON file per issue. Full sweep at startup, then once a day; in between, only
  modified issues are resynced. Jira cannot notify a local tool (its webhooks need an administrator and an
  address Jira can reach), so it is asked: every 5 minutes, and every 30 seconds (`--watch-interval`) while
  a page is visible, with a light search (modification dates only) followed by the full fetch of the issues
  that changed. A change made elsewhere then reaches the open detail and the board within about 45 seconds.
  Opening an issue resyncs it from Jira only when neither its copy nor the last pass is recent: a pass
  that did not find it among the changed issues vouches for its copy.
- **Since your last visit** (the bell in the header, which counts the issues changed): what others changed since
  the page was last seen — column moves, assignments, comments — from the local copy's history. A visit
  ends after an hour unseen: a reload keeps the list, the next morning starts a new one.
- **Stand-up** (`Shift+S`, or the people icon in the header): whoever speaks hands over to anyone, so the floor
  is given rather than walked through. Click a person in the row, or type the start of their first name and
  press Enter (Enter alone, or `N`: someone who has not spoken yet). Since the previous working day (Friday
  on a Monday), the strip lists what that person did — column moves, assignments, comments, on any issue —
  then what others changed on their issues. The board shows their cards, plus the issues they acted on and
  handed over (dashed). The row greys out those who already spoke and counts those left. `Escape` twice
  returns to the whole board. Work that leaves no trace in Jira cannot show.
- **Notifications** (a box in the bell's panel): when someone else changes an issue assigned to you, the
  browser shows what changed (status, comment, assignment…), read from the local copy at no Jira cost. A
  hidden tab keeps asking `/changes?watch=0`, which does not speed up the sync: the notification then
  comes with the next regular pass, within `--sync-interval`.
- **Server stopped**: every request from the page has a deadline (a stopped server is not always
  refused: behind WSL's port forwarding, the connection just hangs). When `/changes` stops answering, a
  banner says so and the board keeps showing the last data; it goes away once the server is back.
- **Jira's rate limit** (Cloud): when Jira refuses a pass with a 429 and says how long to wait
  (`Retry-After`), the background sync waits that long before the next one, 15 minutes at most, rather than
  ask again and count against the limit. The board keeps showing the local copy meanwhile.

### Local copy

It is a cache: it can be deleted, and it rebuilds itself at the next launch.

| System | Directory |
|---|---|
| Linux | `$XDG_CACHE_HOME/camelopard` (defaults to `~/.cache/camelopard`) |
| macOS | `~/Library/Caches/camelopard` |
| Windows | `%LOCALAPPDATA%\camelopard\cache` |

## Security

- The server only listens on `127.0.0.1`; any other `Host` header is rejected (DNS rebinding).
- The PAT, or on Cloud the e-mail and API token, never leaves the server: the browser never sees it.
- Only `GET` is relayed, and only to the paths the page reads. On Cloud, an attachment is answered with a
  redirection to Atlassian's media host (`api.media.atlassian.com`): the server follows that one, over HTTPS,
  without the credentials, since the link is signed; it follows no other.
- The only four writes (`PUT /rank`, `PUT /assignee`, `PUT /transition` and `PUT /sprint`) require the
  same origin and a JSON body; the server builds the Jira request itself from validated values (issue keys,
  a user login or Cloud account id, a status id, whose path is made of the transitions Jira offers, a sprint
  id).

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Layout

```
open.cmd, open.sh         Windows and Linux / macOS launchers
start.sh, stop.sh         background server (Linux / macOS)
camelopard.example.json       configuration template
demo/                     fake Jira and fictional boards (scenarios/), to try it without Jira
src/camelopard/
  app.py                  entry point: options, configuration, startup
  handler.py              HTTP routes and security checks
  upstream.py             connections to Jira (proxy, reuse)
  jira.py                 JSON reads from Jira
  mirror.py               local copy of issues, background sync
  workflow.py             workflows' graph, learned from the issues, and paths between statuses
  files.py                atomic JSON file writes
  meter.py                counter of requests to Jira
  config.py, paths.py     configuration file, per-system locations
  constants.py            constants
  static/                 the page, loaded as is (no build step)
    index.html            its structure
    page.css, page.mjs    its look and its behaviour
    logic.mjs             its pure logic, tested by tests/js
tests/                    unittest tests, no network
  e2e/                    the page in a real browser, against the demo (Playwright)
  js/                     the page's pure logic (node --test)
```

## Roadmap

- **Ideas, not implemented and not committed to:**
  - more edits from the page, such as adding a comment or editing the description;
  - handing edits over to your own AI agent: rather than coding every possible change into the tool, the
    page would pass the request, written or spoken, to an agent that already has its own access to Jira
    (MCP server or REST API) and makes the change there.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). In short, from the repository root:

```bash
python3 -m unittest
```

## License

Copyright © 2026 Yann Robert. Released under the [MIT License](LICENSE).

Camelopard is not affiliated with or endorsed by Atlassian. Jira is a registered trademark of Atlassian.
