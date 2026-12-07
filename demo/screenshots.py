"""The screenshots of Camelopard's website, taken on the demo boards: the same views at every run, so they
are taken again when the page changes rather than by hand.

    python3 demo/screenshots.py <directory>              # every screenshot, under <directory>
    python3 demo/screenshots.py <directory> --only backlog board-light
    python3 demo/screenshots.py --list                   # their names

Each one starts from a page nothing was done on, on a fake Jira where nobody else is at work: what shows
only depends on the scenario's dataset and on the day. The board has been open for a minute by then, as it
is all day for its user: the request counter of the header shows that, not the first load of a new browser
(--no-wait skips the minute, to try a change). They are written where the website expects them, never in
this repository: they would go stale there.

Needs Playwright (requirements-dev.txt), as the tests of the page do.
"""
import argparse
import socket
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import run
from fakejira import server as fakejira

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STARTUP_TIMEOUT_S = 30
WAIT_MS = 15000
# The header counts the Jira requests of the last minute: past it, those of the first load are forgotten.
METER_WINDOW_S = 62
POLL_MS = 50
# Longer than a frame or two: a smooth scroll that has not moved in that time has ended.
SCROLL_POLL_MS = 150
# The website shows the board at the size of a laptop screen, and the large one at that of a desktop screen.
LAPTOP = {"width": 1440, "height": 900}
DESKTOP = {"width": 1920, "height": 1080}
# Away from every card and button: nothing hovered, no tooltip in the picture.
POINTER_REST = (2, 2)
# The issue the detail panel is shown on, by its name in the dataset: one with a description, an attachment,
# links and comments.
DETAILED_ISSUE = "saved-card"
SEARCHED_WORD = "checkout"


def light(shot):
    shot.page.locator("#theme").click()


def view(label):
    def show(shot):
        shot.page.locator("#views button").filter(has_text=label).click()
    return show


def search(shot):
    shot.page.locator("#q").fill(SEARCHED_WORD)


def my_filter(shot):
    shot.page.locator(".qf.me").click()


def filters(shot):
    shot.page.locator("#criteria-toggle").click()
    shot.page.locator("#criteria-panel input[data-criterion]").first.wait_for()


def reporter(shot):
    filters(shot)
    shot.page.locator('#criteria-panel input[data-criterion="reporter"]').first.check()


def detail(shot):
    key = next(issue["key"] for issue in shot.board.issues if issue["detailed"] == DETAILED_ISSUE)
    open_issue(
        shot,
        key
    )


def first_detail(shot):
    open_issue(
        shot,
        shot.page.locator("#board .card[data-key]").first.get_attribute("data-key")
    )


def open_issue(
        shot,
        key
):
    shot.page.locator(f'#board .card[data-key="{key}"]').click()
    # Its comments: the detail is whole, read from Jira if the local copy did not hold it yet.
    shot.page.locator('#panel-content [data-jump="comments"]').wait_for()


def comments(shot):
    detail(shot)
    shot.page.locator('#panel-sections [data-target="comments"]').click()
    # The panel scrolls there smoothly: the picture waits for it to have moved, then stopped.
    positions = "() => [...document.querySelectorAll('#panel-content, #panel-content > *')].map(part => part.scrollTop)"
    deadline = time.monotonic() + WAIT_MS / 1000
    previous = None
    while True:
        scrolled = shot.page.evaluate(positions)
        if any(scrolled) and scrolled == previous:
            return
        if time.monotonic() > deadline:
            raise TimeoutError("The detail panel did not scroll to its comments")
        previous = scrolled
        shot.page.wait_for_timeout(SCROLL_POLL_MS)


def detail_at_the_bottom(shot):
    detail(shot)
    shot.page.locator("#panel-dock").click()


def sprints(shot):
    shot.page.locator("#sprint-toggle").click()
    shot.page.locator("#sprint-panel [data-sprint]").first.wait_for()


def planned_sprint(shot):
    sprint_id, name = shot.data.FUTURE_SPRINTS[0]
    sprints(shot)
    shot.page.locator(f'#sprint-panel [data-sprint="{sprint_id}"]').click()
    shot.page.locator("#sprint-name").filter(has_text=name).wait_for()
    shot.page.locator("#board .card[data-key]").first.wait_for()


def backlog(shot):
    shot.page.keyboard.press("b")
    shot.page.locator("#backlog .sprint-section .row").first.wait_for()
    # The next sprint unfolded above the backlog: where an issue is dragged to plan it.
    sprint_id, _ = shot.data.FUTURE_SPRINTS[0]
    shot.page.locator(f'#backlog [data-fold="{sprint_id}"]').click()
    shot.page.locator(f'#backlog .sprint-section[data-section="{sprint_id}"] .row').first.wait_for()


def nothing(shot):
    pass


# Name: (scenario, size, what is done on the page, files under the directory given).
SHOTS = {
    "board": ("bookshop", LAPTOP, nothing, ("board-dark.png", "tour/board.png")),
    "board-light": ("bookshop", LAPTOP, light, ("board-light.png", "tour/board-light.png")),
    "view-qa": ("bookshop", LAPTOP, view("QA"), ("tour/view-qa.png",)),
    "search": ("bookshop", LAPTOP, search, ("tour/search.png",)),
    "quick-filter": ("bookshop", LAPTOP, my_filter, ("tour/quick-filter.png",)),
    "criteria": ("bookshop", LAPTOP, filters, ("tour/criteria.png",)),
    "reporter": ("bookshop", LAPTOP, reporter, ("tour/reporter.png",)),
    "detail": ("bookshop", LAPTOP, detail, ("tour/detail.png",)),
    "detail-scrolled": ("bookshop", LAPTOP, comments, ("tour/detail-scrolled.png",)),
    "detail-bottom": ("bookshop", LAPTOP, detail_at_the_bottom, ("tour/detail-bottom.png",)),
    "sprints": ("bookshop", LAPTOP, sprints, ("tour/sprints.png",)),
    "planned": ("bookshop", LAPTOP, planned_sprint, ("tour/planned.png",)),
    "backlog": ("bookshop", LAPTOP, backlog, ("tour/backlog.png",)),
    "wide-view": ("supplier", DESKTOP, view("Supplier"), ("tour/wide-view.png",)),
    "wide-detail": ("supplier", DESKTOP, first_detail, ("tour/wide-detail.png",)),
}


class Shot:
    """What a screenshot acts on: the page, and the scenario behind it."""

    def __init__(
            self,
            page,
            jira,
            data
    ):
        self.page = page
        self.board = jira.board
        self.data = data


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", nargs="?", type=Path, help="where the screenshots are written")
    parser.add_argument("--only", nargs="+", choices=sorted(SHOTS), metavar="NAME", help="only these screenshots")
    parser.add_argument("--list", action="store_true", help="list the screenshots and their files")
    parser.add_argument("--no-wait", action="store_true", help="do not let the request counter settle first")
    args = parser.parse_args()
    if args.list:
        for name, (scenario, size, _, files) in SHOTS.items():
            print(f"{name}: {scenario}, {size['width']}x{size['height']}, {', '.join(files)}")
        return
    if args.directory is None:
        parser.error("a directory to write the screenshots to")
    if sync_playwright is None:
        sys.exit("Playwright is not installed: python3 -m pip install -r requirements-dev.txt && python3 -m playwright install chromium")
    wanted = args.only or list(SHOTS)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        demos = []
        try:
            for scenario in sorted({SHOTS[name][0] for name in wanted}):
                demos.append(Demo(
                    browser,
                    scenario
                ))
            if not args.no_wait:
                print(f"Boards loaded: waiting {METER_WINDOW_S} s for the request counter to settle", flush=True)
                time.sleep(METER_WINDOW_S)
            for demo in demos:
                for name in wanted:
                    scenario, size, act, files = SHOTS[name]
                    if scenario != demo.scenario:
                        continue
                    image = demo.take(
                        size,
                        act
                    )
                    for file in files:
                        path = args.directory / file
                        path.parent.mkdir(
                            parents=True,
                            exist_ok=True
                        )
                        path.write_bytes(image)
                        print(path, flush=True)
        finally:
            for demo in demos:
                demo.close()
            browser.close()


class Demo:
    """A scenario on a fake Jira, a Camelopard started for it, and its board open in a browser."""

    def __init__(
            self,
            browser,
            scenario
    ):
        self.scenario = scenario
        self.data = run.load(scenario)
        # Nobody else at work (activity 0): the board stays as the dataset sets it.
        self.jira = fakejira.start(
            0,
            self.data,
            0,
            True
        )
        port = free_port()
        self.url = f"http://127.0.0.1:{port}/"
        self.mirror_dir = tempfile.TemporaryDirectory(prefix="camelopard-screenshots-")
        self.camelopard = run.start_camelopard(
            run.config_of(
                scenario,
                self.mirror_dir.name
            ),
            self.jira.base_url,
            port,
            self.mirror_dir.name,
            ["--quiet"]
        )
        self.context = None
        try:
            wait_for(self.url)
            # One browser profile for all the screenshots of the board: its images are fetched once, as in
            # the browser of someone who uses it.
            self.context = browser.new_context()
            self.page = self.context.new_page()
            self.page.set_default_timeout(WAIT_MS)
            self.load()
            # What the page keeps of a first visit, before anything was chosen on it.
            self.untouched = self.page.evaluate("Object.entries(localStorage)")
        except BaseException:
            self.close()
            raise

    def load(self):
        self.page.goto(self.url)
        self.page.locator("#board .card[data-key]").first.wait_for()

    def take(
            self,
            size,
            act
    ):
        """The picture of the page once act has been done on it, starting from the page as first visited:
        nothing remembered from the previous screenshot (theme, filters, where the detail panel sits)."""
        self.page.evaluate(
            "entries => { localStorage.clear(); for (const [key, value] of entries) localStorage.setItem(key, value); }",
            self.untouched
        )
        self.page.set_viewport_size(size)
        # Through an empty page: going to the same address with other filters in it would not load it again.
        self.page.goto("about:blank")
        self.load()
        act(Shot(
            self.page,
            self.jira,
            self.data
        ))
        self.page.mouse.move(*POINTER_REST)
        until(
            self.page,
            "() => document.fonts.status === 'loaded' && [...document.images].every(image => image.complete)"
        )
        return self.page.screenshot(animations="disabled")

    def close(self):
        if self.context:
            self.context.close()
        self.camelopard.terminate()
        self.camelopard.wait()
        self.jira.shutdown()
        self.jira.server_close()
        self.mirror_dir.cleanup()


def until(
        page,
        condition,
        arg=None
):
    """Waits for a condition on the page, asked again from here until it holds: the page's security policy
    forbids Playwright's own waiting, which evaluates a string inside the page."""
    deadline = time.monotonic() + WAIT_MS / 1000
    while not page.evaluate(condition, arg):
        if time.monotonic() > deadline:
            raise TimeoutError(f"Still not true on the page: {condition}")
        page.wait_for_timeout(POLL_MS)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for(url):
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Camelopard did not answer on {url}")


if __name__ == "__main__":
    main()
