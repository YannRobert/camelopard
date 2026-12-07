// The page's pure logic (src/camelopard/static/logic.mjs), with Node's built-in runner: cd tests/js && node --test
// (run from here, it finds the *.test.mjs files itself: a folder given as argument fails on Node 22).
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  DIFF_MAX_PAIRS,
  activityBy,
  agileEpic,
  entitiesOfIssues,
  epicColorKey,
  loginOf,
  sprintDate,
  compactDuration,
  criterionValues,
  diffBlocks,
  diffLines,
  diffStats,
  diffWords,
  escapeHtml,
  formatSize,
  issueKeyOf,
  lastFieldChange,
  latestSprint,
  matchesCriteria,
  newestFirst,
  normalize,
  pairLines,
  parseSearch,
  standupSince,
  timeline,
  toJiraDate,
} from "../../src/camelopard/static/logic.mjs";

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
// The keywords the page understands; only the keys count for parsing.
const FIELDS = { type: 1, status: 1, priority: 1, label: 1, epic: 1, assignee: 1 };

describe("compactDuration", () => {
  it("counts seconds in steps of 5 for two minutes, so a fresh refresh is told from an old one", () => {
    assert.equal(compactDuration(0), "< 5 s");
    assert.equal(compactDuration(4 * SECOND), "< 5 s");
    assert.equal(compactDuration(12 * SECOND), "10 s");
    assert.equal(compactDuration(119 * SECOND), "115 s");
  });

  it("then minutes, hours and days", () => {
    assert.equal(compactDuration(2 * MINUTE), "2 min");
    assert.equal(compactDuration(HOUR), "1h");
    assert.equal(compactDuration(HOUR + 5 * MINUTE), "1h05");
    assert.equal(compactDuration(DAY), "1 d");
    assert.equal(compactDuration(DAY + 3 * HOUR), "1 d 3h");
  });

  it("treats a clock running ahead as no time at all", () => {
    assert.equal(compactDuration(-5 * SECOND), "< 5 s");
  });
});

describe("escapeHtml", () => {
  it("escapes what would end a tag or an attribute", () => {
    assert.equal(escapeHtml(`<img src="x" onerror='y'>&`), "&lt;img src=&quot;x&quot; onerror=&#39;y&#39;&gt;&amp;");
  });

  it("writes nothing for a missing value", () => {
    assert.equal(escapeHtml(null), "");
    assert.equal(escapeHtml(undefined), "");
    assert.equal(escapeHtml(0), "0");
  });
});

describe("formatSize", () => {
  it("uses the unit that keeps the number short", () => {
    assert.equal(formatSize(512), "512 B");
    assert.equal(formatSize(2048), "2 KB");
    assert.equal(formatSize(3.5 * 1024 * 1024), "3.5 MB");
  });
});

describe("Jira dates", () => {
  it("writes an ISO date as Jira's board does, in UTC", () => {
    assert.equal(toJiraDate("2026-10-05T07:30:00Z"), "05/10/2026 07:30");
  });

  it("picks the most recently started sprint, the highest id when they started together", () => {
    const sprints = [
      { id: 1, start: "01/09/2026 09:00" },
      { id: 3, start: "28/09/2026 09:00" },
      { id: 2, start: "28/09/2026 09:00" },
      { id: 4 },
    ];
    assert.equal(latestSprint(sprints), 3);
    assert.equal(latestSprint([]), null);
  });
});

describe("standupSince", () => {
  const at = (day, hour) => new Date(2026, 9, day, hour, 30);

  it("starts at midnight of the previous working day", () => {
    assert.equal(standupSince(at(7, 9)), new Date(2026, 9, 6).getTime());
  });

  it("goes back to Friday on a Monday, and on a weekend", () => {
    const friday = new Date(2026, 9, 9).getTime();
    assert.equal(standupSince(at(12, 9)), friday);
    assert.equal(standupSince(at(11, 9)), friday);
  });
});

describe("parseSearch", () => {
  const parse = query => parseSearch(query, FIELDS);

  it("splits words, ignoring accents and case", () => {
    assert.deepEqual(parse("Réglé  Panier"), [
      { negate: false, field: undefined, value: "regle" },
      { negate: false, field: undefined, value: "panier" },
    ]);
  });

  it("reads keywords, their aliases, quotes and exclusions", () => {
    assert.deepEqual(parse(`status:"in progress" prio:high -label:back`), [
      { negate: false, field: "status", value: "in progress" },
      { negate: false, field: "priority", value: "high" },
      { negate: true, field: "label", value: "back" },
    ]);
  });

  it("takes @name for the assignee", () => {
    assert.deepEqual(parse("@alice"), [{ negate: false, field: "assignee", value: "alice" }]);
  });

  it("keeps an unknown prefix as a plain word, so a URL or a key stays searchable", () => {
    assert.deepEqual(parse("http://x ABC:1"), [
      { negate: false, field: null, value: "http://x" },
      { negate: false, field: null, value: "abc:1" },
    ]);
  });

  it("ignores a keyword still being typed, and a lone dash", () => {
    assert.deepEqual(parse("type:"), []);
    assert.deepEqual(parse("-"), []);
  });

  it("runs an unclosed quote to the end, as it is still being typed", () => {
    assert.deepEqual(parse(`epic:"login pa`), [{ negate: false, field: "epic", value: "login pa" }]);
  });
});

describe("normalize", () => {
  it("drops accents and case", () => {
    assert.equal(normalize("Éléonore ÇA"), "eleonore ca");
  });
});

describe("diffLines", () => {
  it("keeps the unchanged lines and marks only those removed or added", () => {
    const lines = diffLines(
      "title\nfirst\nsecond\nend",
      "title\nfirst\nchanged\nend\nmore"
    );
    assert.deepEqual(
      lines.map(line => `${line.type} ${line.text}`),
      ["same title", "same first", "del second", "add changed", "same end", "add more"]
    );
    assert.deepEqual(diffStats(lines), { added: 2, removed: 1 });
  });

  it("numbers each line on the side it belongs to", () => {
    const [same, del, add] = diffLines(
      "a\nb",
      "a\nc"
    );
    assert.deepEqual([same.before, same.after], [1, 1]);
    assert.deepEqual([del.before, del.after], [2, null]);
    assert.deepEqual([add.before, add.after], [null, 2]);
  });

  it("ignores line endings and trailing spaces, which Jira changes from one save to the next", () => {
    const lines = diffLines(
      "h2. Context\r\n\r\nSome text  \r\nmore",
      "h2. Context\n\nSome text\nmore"
    );
    assert.deepEqual(diffStats(lines), { added: 0, removed: 0 });
  });

  it("treats a value set or cleared as all added or all removed", () => {
    assert.deepEqual(diffStats(diffLines("", "a\nb")), { added: 2, removed: 0 });
    assert.deepEqual(diffStats(diffLines("a\nb", null)), { added: 0, removed: 2 });
  });

  it("still answers on texts too long to match, showing the middle as removed then added", () => {
    const before = Array.from({ length: 2100 }, (_, i) => `old ${i}`).join("\n");
    const after = Array.from({ length: 2100 }, (_, i) => `new ${i}`).join("\n");
    assert.deepEqual(diffStats(diffLines(before, after)), { added: 2100, removed: 2100 });
  });
});

describe("diffWords", () => {
  it("marks the words that changed within a line", () => {
    assert.deepEqual(
      diffWords(
        "the cat sleeps here",
        "the dog sleeps there"
      ),
      [
        { type: "same", text: "the " },
        { type: "del", text: "cat" },
        { type: "add", text: "dog" },
        { type: "same", text: " sleeps " },
        { type: "del", text: "here" },
        { type: "add", text: "there" },
      ]
    );
  });

  it("removes every word of a line emptied", () => {
    assert.deepEqual(diffWords("gone", ""), [{ type: "del", text: "gone" }]);
  });
});

describe("diffBlocks", () => {
  const numbers = count => Array.from({ length: count }, (_, i) => `line ${i + 1}`);

  it("folds the unchanged lines away from a change, keeping the context around it", () => {
    const after = numbers(20);
    after[9] = "changed";
    const blocks = diffBlocks(
      diffLines(numbers(20).join("\n"), after.join("\n")),
      3
    );
    assert.deepEqual(
      blocks.map(block => block.type === "change" ? "change" : `${block.type} ${block.lines.length}`),
      ["skip 6", "same 3", "change", "same 3", "skip 7"]
    );
  });

  it("does not fold fewer lines than the fold itself would take", () => {
    const after = numbers(8);
    after[3] = "changed";
    const blocks = diffBlocks(
      diffLines(numbers(8).join("\n"), after.join("\n")),
      3
    );
    assert.ok(!blocks.some(block => block.type === "skip"));
  });
});

describe("pairLines", () => {
  const change = (before, after) => diffBlocks(diffLines(before, after)).find(block => block.type === "change");

  it("faces lines in order without comparing them when the block is too large to compare every pair", () => {
    const side = count => Array.from({ length: count }, (_, i) => `line ${i} of a long rewrite`);
    const block = { del: side(150).map(text => ({ type: "del", text })), add: side(150).map(text => ({ type: "add", text })) };
    assert.ok(block.del.length * block.add.length > DIFF_MAX_PAIRS);
    const rows = pairLines(block);
    assert.equal(rows.length, 150);
    assert.ok(rows.every((row, k) => row.del.text === `line ${k} of a long rewrite` && row.add.text === row.del.text));
    assert.ok(rows.every(row => row.parts === null));
  });

  it("reads blank lines facing each other as unchanged", () => {
    assert.deepEqual(pairLines({ del: [{ type: "del", text: "  " }], add: [{ type: "add", text: "" }] }).map(row => row.parts), [[{ type: "same", text: "" }]]);
  });

  it("leaves the removed lines beyond the added ones alone on their row", () => {
    const rows = pairLines({
      del: [{ type: "del", text: "first" }, { type: "del", text: "second" }],
      add: [{ type: "add", text: "" }],
    });
    assert.deepEqual(rows.map(row => [row.del?.text ?? null, row.add?.text ?? null]), [["first", ""], ["second", null]]);
    assert.ok(rows.every(row => row.parts === null));
  });

  it("sets an edited line next to its former version, with its word diff", () => {
    const rows = pairLines(change(
      "x\nThe report is sent before 8:00.",
      "x\nA new line.\nThe report is sent before 8:30."
    ));
    assert.equal(rows.length, 2);
    assert.deepEqual([rows[0].del, rows[0].add.text], [null, "A new line."]);
    assert.equal(rows[1].del.text, "The report is sent before 8:00.");
    assert.equal(rows[1].add.text, "The report is sent before 8:30.");
    assert.ok(rows[1].parts.some(part => part.type === "add" && part.text === "30"));
  });

  it("does not mark words between lines that have little in common, but still faces them", () => {
    const rows = pairLines(change(
      "x\nCompletely different words here",
      "x\nNothing alike at all"
    ));
    assert.equal(rows.length, 1);
    assert.equal(rows[0].parts, null);
    assert.ok(rows[0].del && rows[0].add);
  });

  it("finds an edited line's former version across the blank lines that stayed between changes", () => {
    const rows = pairLines(change(
      "x\n\nh3. Files\n\n* An empty file is rejected.\n\nh3. Lines\n\n* A line without fault replaces the reference.",
      "x\n\n||Criterion||State||\n|An empty file is rejected.|Done|\n|A line without fault replaces the reference.|To do|"
    ));
    const edited = rows.filter(row => row.parts).map(row => row.add.text);
    assert.deepEqual(
      edited,
      ["|An empty file is rejected.|Done|", "|A line without fault replaces the reference.|To do|"]
    );
  });

  it("faces a line with the closest of the new lines it is alike to, not the first", () => {
    const rows = pairLines(change(
      "x\nThe nightly job sends the daily report to the whole team",
      "x\nThe nightly job sends the report\nThe nightly job sends the daily report to the whole team today"
    ));
    const pair = rows.find(row => row.parts);
    assert.equal(pair.add.text, "The nightly job sends the daily report to the whole team today");
  });

  it("keeps a blank line unchanged between the changes it sits in", () => {
    const rows = pairLines(change(
      "x\nOne old line\n\nAnother old line",
      "x\nOne new thing\n\nAnother new thing\nAnd more"
    ));
    assert.ok(rows.some(row => row.same && row.same.text === ""));
  });
});

describe("lastFieldChange", () => {
  const change = (created, field, name) => ({ created, author: { displayName: name }, items: [{ field }] });

  it("finds the latest change of the field, whoever made later changes to other fields", () => {
    const found = lastFieldChange(
      [
        change("2026-10-01T09:00:00.000+0200", "status", "Ann"),
        change("2026-10-02T09:00:00.000+0200", "status", "Bob"),
        change("2026-10-03T09:00:00.000+0200", "assignee", "Cid"),
      ],
      "status"
    );
    assert.equal(found.author.displayName, "Bob");
    assert.equal(found.at, Date.parse("2026-10-02T09:00:00.000+0200"));
  });

  it("has no author for a change Jira kept without one", () => {
    assert.deepEqual(
      lastFieldChange([{ created: "2026-10-01T09:00:00.000+0200", items: [{ field: "status" }] }], "status"),
      { author: null, at: Date.parse("2026-10-01T09:00:00.000+0200") }
    );
  });

  it("is null when the field never changed", () => {
    assert.equal(lastFieldChange([{ created: "2026-10-01T09:00:00.000+0200", author: null }], "status"), null);
    assert.equal(lastFieldChange([change("2026-10-01T09:00:00.000+0200", "labels", "Ann")], "status"), null);
    assert.equal(lastFieldChange([], "status"), null);
  });
});

describe("timeline", () => {
  const at = created => ({ created });
  const order = entries => entries.map(entry => `${entry.kind}${entry.index}`);

  it("mixes comments and changes, newest first", () => {
    assert.deepEqual(order(timeline(
      [at("2026-10-01T09:00:00.000+0200"), at("2026-10-03T09:00:00.000+0200")],
      [at("2026-10-02T09:00:00.000+0200"), at("2026-10-04T09:00:00.000+0200")]
    )), ["history1", "comment1", "history0", "comment0"]);
  });

  it("puts a change made at the same second as a comment after it", () => {
    assert.deepEqual(order(timeline(
      [at("2026-10-01T09:00:00.000+0200")],
      [at("2026-10-01T09:00:00.000+0200")]
    )), ["history0", "comment0"]);
    assert.deepEqual(order(timeline(
      [at("2026-10-01T09:00:00.000+0200"), at("2026-10-01T09:00:00.000+0200")],
      [at("2026-10-01T09:00:00.000+0200"), at("2026-10-01T09:00:00.000+0200")]
    )), ["history1", "history0", "comment1", "comment0"]);
  });

  it("keeps the later of two entries of a list on top when they share a time", () => {
    assert.deepEqual(order(timeline(
      [at("2026-10-01T09:00:00.000+0200"), at("2026-10-01T09:00:00.000+0200")],
      []
    )), ["comment1", "comment0"]);
  });

  it("orders a change before its comment whichever is compared first", () => {
    const comment = { kind: "comment", index: 0, at: 1 };
    const change = { kind: "history", index: 0, at: 1 };
    assert.ok(newestFirst(change, comment) < 0);
    assert.ok(newestFirst(comment, change) > 0);
  });

  it("compares times across time zones", () => {
    assert.deepEqual(order(timeline(
      [at("2026-10-01T09:30:00.000+0200")],
      [at("2026-10-01T08:00:00.000+0000")]
    )), ["history0", "comment0"]);
  });

  it("is empty with nothing on either side", () => {
    assert.deepEqual(timeline([], []), []);
  });
});

describe("activityBy", () => {
  const issues = [
    { key: "A-1", changes: [{ author: "me" }, { author: "ann" }] },
    { key: "A-2", changes: [{ author: "me" }] },
    { key: "A-3", changes: [{ author: "bob" }] },
  ];
  const isMine = change => change.author === "me";
  const keys = scope => activityBy(issues, scope, isMine).map(issue => `${issue.key}:${issue.changes.length}`);

  it("keeps other people's changes by default", () => {
    assert.deepEqual(keys("others"), ["A-1:1", "A-3:1"]);
  });

  it("keeps only the user's own", () => {
    assert.deepEqual(keys("mine"), ["A-1:1", "A-2:1"]);
  });

  it("keeps everyone's", () => {
    assert.deepEqual(keys("all"), ["A-1:2", "A-2:1", "A-3:1"]);
  });

  it("leaves the issues given untouched", () => {
    activityBy(issues, "mine", isMine);
    assert.equal(issues[0].changes.length, 2);
  });
});

describe("issueKeyOf", () => {
  const JIRA = "https://jira.example.org/jira";
  const key = href => issueKeyOf(
    href,
    JIRA
  );

  it("finds the issue of Jira's page of it", () => {
    assert.equal(key(`${JIRA}/browse/ABC-12`), "ABC-12");
  });

  it("keeps it whatever the page points to inside the issue", () => {
    assert.equal(key(`${JIRA}/browse/ABC-12?focusedCommentId=3#comment-3`), "ABC-12");
  });

  it("works with Jira at the root of its host, given with a trailing slash", () => {
    const found = issueKeyOf(
      "https://jira.example.org/browse/X1-7",
      "https://jira.example.org/"
    );
    assert.equal(found, "X1-7");
  });

  it("leaves the other pages of Jira to Jira", () => {
    assert.equal(key(`${JIRA}/secure/RapidBoard.jspa?rapidView=1`), null);
    assert.equal(key(`${JIRA}/browse/ABC`), null);
    assert.equal(key(`${JIRA}/browse/ABC-12/attachments`), null);
  });

  it("leaves the links to elsewhere alone", () => {
    assert.equal(key("https://other.example.org/jira/browse/ABC-12"), null);
    assert.equal(key("https://jira.example.org/browse/ABC-12"), null);
    assert.equal(key("mailto:someone@example.org"), null);
    assert.equal(key("not a url"), null);
  });
});

describe("criterionValues", () => {
  it("counts each value, most frequent first, then by name, the missing one under an empty value", () => {
    const issues = [{ s: "2" }, { s: "1" }, { s: "2" }, { s: null }, { s: "3" }];
    const names = { 1: "Grooming", 2: "New", 3: "Analysis", "": "None" };
    assert.deepEqual(
      criterionValues(
        issues,
        issue => issue.s,
        value => names[value]
      ).map(v => [v.value, v.count]),
      [["2", 2], ["3", 1], ["1", 1], ["", 1]]
    );
  });
});

describe("matchesCriteria", () => {
  const valueOf = { status: issue => issue.status, reporter: issue => issue.reporter };

  it("lets every issue through when nothing is picked", () => {
    assert.ok(matchesCriteria({ status: 1 }, { status: new Set(), reporter: new Set() }, valueOf));
  });

  it("adds up the values of a criterion and narrows across criteria", () => {
    const picked = { status: new Set(["1", "2"]), reporter: new Set(["ada"]) };
    assert.ok(matchesCriteria({ status: 2, reporter: "ada" }, picked, valueOf));
    assert.ok(!matchesCriteria({ status: 3, reporter: "ada" }, picked, valueOf));
    assert.ok(!matchesCriteria({ status: 1, reporter: "bob" }, picked, valueOf));
  });

  it("matches a missing value with the empty one", () => {
    assert.ok(matchesCriteria({ status: 1, reporter: null }, { reporter: new Set([""]) }, valueOf));
  });
});

// Jira Cloud: shapes copied from a Cloud site's answers, values invented.
describe("loginOf", () => {
  it("is the login on Server / Data Center", () => assert.equal(loginOf({ name: "jdoe", key: "JIRAUSER1" }), "jdoe"));
  it("is the account id on Cloud, which has no login", () => assert.equal(loginOf({ accountId: "557058:abc", displayName: "J" }), "557058:abc"));
  it("keeps the login when an answer carries both", () => assert.equal(loginOf({ name: "jdoe", accountId: "557058:abc" }), "jdoe"));
  it("is null for nobody", () => assert.equal(loginOf(null), null));
  it("is null for a user named neither way", () => assert.equal(loginOf({ displayName: "J" }), null));
});

describe("epicColorKey", () => {
  it("names the agile API's colour as the board does", () => assert.equal(epicColorKey("color_13"), "ghx-label-13"));
  it("leaves the board's own name alone", () => assert.equal(epicColorKey("ghx-label-4"), "ghx-label-4"));
  it("is null without a colour", () => assert.equal(epicColorKey(undefined), null));
});

describe("entitiesOfIssues", () => {
  const issue = {
    typeId: "10004", typeName: "Story", typeUrl: "t.svg",
    priorityId: "2", priorityName: "High", priorityUrl: "p.svg",
    statusId: "10001", statusName: "In Progress", status: { statusCategory: { key: "indeterminate" } },
    epicField: { issueId: 10004, epicKey: "ABC-5", summary: "Checkout", epicColor: "ghx-label-7" },
  };
  it("reads every entity from the issues", () => {
    assert.deepEqual(entitiesOfIssues([issue, { ...issue, priorityId: undefined, epicField: undefined }]), {
      types: { 10004: { name: "Story", url: "t.svg" } },
      priorities: { 2: { name: "High", url: "p.svg" } },
      statuses: { 10001: { name: "In Progress", category: "indeterminate" } },
      epics: { 10004: { key: "ABC-5", text: "Checkout", color: "ghx-label-7" } },
    });
  });
  it("takes the backlog's epics, with their colour", () => {
    const { epics } = entitiesOfIssues([{ ...issue, epicField: { ...issue.epicField, epicColor: undefined } }], [{ id: 10004, key: "ABC-5", summary: "Checkout", epicColor: "ghx-label-2" }]);
    assert.deepEqual(epics, { 10004: { key: "ABC-5", text: "Checkout", color: "ghx-label-2" } });
  });
  it("keeps the colour an issue gave when the backlog's epic has none", () => {
    const { epics } = entitiesOfIssues([issue], [{ id: 10004, key: "ABC-5", summary: "Checkout" }]);
    assert.deepEqual(epics, { 10004: { key: "ABC-5", text: "Checkout", color: "ghx-label-7" } });
  });
  it("names an epic by its text when the issue gives no summary", () => {
    const { epics } = entitiesOfIssues([{ ...issue, epicField: { issueId: 10004, epicKey: "ABC-5", text: "Checkout" } }]);
    assert.deepEqual(epics, { 10004: { key: "ABC-5", text: "Checkout", color: undefined } });
  });
});

describe("agileEpic", () => {
  it("reads Server's epic, named", () => {
    assert.deepEqual(agileEpic({ epic: { id: 9, key: "A-9", name: "Pay", summary: "Payments", color: { key: "ghx-label-3" } } }), { id: 9, key: "A-9", text: "Pay", color: "ghx-label-3" });
  });
  it("reads Cloud's epic, whose name is empty", () => {
    assert.deepEqual(agileEpic({ epic: { id: 9, key: "A-9", name: "", summary: "Payments", color: { key: "color_13" } } }), { id: 9, key: "A-9", text: "Payments", color: "ghx-label-13" });
  });
  it("takes an epic parent, in a team-managed project", () => {
    assert.deepEqual(agileEpic({ epic: null, parent: { id: "5", key: "A-5", fields: { summary: "Search", issuetype: { hierarchyLevel: 1 } } } }), { id: "5", key: "A-5", text: "Search", color: null });
  });
  it("ignores a sub-task's parent", () => {
    assert.equal(agileEpic({ parent: { id: "6", key: "A-6", fields: { summary: "Story", issuetype: { hierarchyLevel: 0 } } } }), null);
  });
});

describe("sprintDate", () => {
  it("keeps a date", () => assert.equal(sprintDate("07/Dec/26 12:55 AM"), "07/Dec/26 12:55 AM"));
  it("reads Cloud's \"None\" as no date", () => assert.equal(sprintDate("None"), null));
  it("reads a missing date as none", () => assert.equal(sprintDate(undefined), null));
});
