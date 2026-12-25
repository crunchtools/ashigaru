---
name: ashigaru
description: Run the worker fleet from Josui Prime through the Ashigaru Desk, with exactly the `ashigaru` CLI's commands (usage, agents, status, changes, work, queue, sweep, outcomes, list, get, create, update, mark, report, assign, auto, manual, wait, wrap, dismiss, claim, file, split, release, triage, catalogue, pushes, mcp, hook, pane). List the twelve seats, assign work with a proper brief, check on it, hand items between auto (Prime) and manual (Scott), and wrap finished seats with /cc seat then /clear. Use when Scott says "/ashigaru", "list the agents", "who's up", "give this to a Vertex/Max seat", "assign", "farm this out", "check on the agents", "show the board", "what needs me", "what changed", or "what are the agents doing".
argument-hint: "[usage | agents | status | changes [--since T] [--ack] | work [--all] [--since T] [--advance] | queue | sweep [--run] | outcomes | list [--state S]... | get <item> | create --task T ... | update <item> ... | mark <name> [--set V] | report <item> <verb> | assign [item] [--seat S | --lane L] [--task T ...] | auto <item> | manual <item> | wait <item> [--timeout S] | wrap <item> [--stage S] [--state S] [--force] | dismiss <owner/repo#N> --reason R | claim <item> | file <item> --task T | split <item> --child T [--size N]... | release [repo version item] [--end [merged]] [--all] | triage [item] [--size N] [--lane L] [--task T] [--touches X]... [--hold WHY] [--review R] [--duplicate-of I] [--fixes I] [--summary S] [--approve] [--reply yes|no] | catalogue | pushes <item> | mcp <mint|list|revoke> ... | hook <event> | pane [--socket S] [--target T]]"
---

# /ashigaru

**Hard rule: the subcommands and arguments are exactly the CLI's.**
`/ashigaru work --all` is `ashigaru work --all`, `/ashigaru assign a7 --lane exedore-max`
is `ashigaru assign a7 --lane exedore-max`, and the same goes for every
command: same names, flags, argument order, table and `--json` output. No
skill-only or renamed verbs. Each `## ` heading in backticks below is one CLI
subcommand, and there is one for every subcommand. Bare `/ashigaru` runs
`work`. `tests/test_skill.py` in crunchtools/ashigaru fails on a
mismatch in either direction, and parses every ashigaru command line here with
the CLI's own parser.

A thin skill over the Ashigaru Desk (`https://ashigaru.crunchtools.com`), the
system of record for every item and every seat. Use the Desk MCP tools when the
session has them, and the `ashigaru` CLI otherwise (`--json` for raw rows).
Every command is the MCP tool `desk_<command>` with the same arguments
(`ashigaru work --all` is `desk_work` with `all`, an item is `item_id`,
`assign --task` and its fields are `record`), except
`mcp`, `hook` and `pane`, which are the CLI's alone. The same test fails when a tool
drifts from its command. The CLI reference is `docs/desk-cli.md`.

`~/.claude/agents-ledger.jsonl` is frozen read-only since the cutover. It was
imported, so read history from the Desk, and never write it.

The method is Anthropic's for orchestrator-worker systems. Every assignment is
a brief with an objective, an output format, the tools to use and clear
boundaries. Effort scales to the task, workers report back on their own, and
the lead keeps a record and checks it. Sources: Anthropic, "How we built our
multi-agent research system"; Claude Code docs, Agent teams.

## Rules

<!-- scott-rule -->
<!-- Guards Scott's decision (undated): Red Hat work goes to Dolza - Vertex only; Red Hat or Crunchtools is Scott's call -->
- Red Hat work goes to Dolza - Vertex, and nothing else does. Not sure
  whether something is Red Hat or Crunchtools? Ask Scott; that is his call.
<!-- /scott-rule -->
<!-- scott-rule -->
<!-- Guards Scott's decision (undated): the Crunchtools 1/2/3 and Todos host sessions are Scott's own; never list, assign or message them -->
- Never list, assign to, or message the host sessions named "Crunchtools
  1/2/3" or "Todos"; they are Scott's own.
<!-- /scott-rule -->
- Prime types into a seat's pane only for `/clear` in an auto wrap-up (behind
  the guard in `wrap`) and for the login relay. Everything else stays Scott's.
- Never clear a seat mid review chain.
<!-- scott-rule -->
<!-- Guards Scott's decision (2026-11-30): restarting a seat is safe and needs no go-ahead -->
- Restarting a seat is safe and needs no go-ahead: every seat starts with
  `--resume`, so it comes back with its conversation and its item (Scott,
  2026-11-30). Restart any seat, busy or manual, to pick up a new image or a
  changed unit; wait for its turn to be idle where you can, then restart.
  Restarting is not clearing: `/clear` still follows the rules above.
<!-- /scott-rule -->
<!-- scott-rule -->
<!-- Guards Scott's decision (2026-11-28): no second seat on a PR, CI is the merge gate; budget is the only escalation -->
- A PR merges once its required sdlc checks pass and every Gatehouse finding
  is answered. No second-seat review: CI is the merge gate (Scott,
  2026-11-28); the Desk enforces it: create, assign, claim and an update that
  seats an item or names its PR refuse (422 `second-seat-prohibited`) any item
  working on a PR another item owns, and `next` passes over one. Size never
  buys a second look: the only escalation is budget. An item whose burn passes
  its points goes back to Prime under the stop rule, and Prime takes the
  second look. Only Prime merges, releases and deploys, except that with
  `ashigaru mark automerge --set on` the Desk merges a seat's green PR itself
  when Gatehouse is clear, nobody flagged it, its author writes and it is
  under 150 changed lines; the item's `extra.automerge.why` says why one was
  left for you.
<!-- /scott-rule -->
- `manual` items are Scott's: report on them, never nudge, `/cc` or clear them.
- Never label or comment on an issue for bookkeeping; the Desk is the record.
<!-- scott-rule -->
<!-- Guards Scott's decision (2026-11-30): a finding is not work; Prime never files one to make it a Desk item -->
- A finding is not work. Prime never files an issue, ticket or sandbox issue to
  turn a finding, a test or a fix of its own into a Desk item (Scott,
  2026-11-30). Findings go to Scott in the report; work enters only from an
  issue or ticket Scott files or asks for.
<!-- /scott-rule -->
- Seat text (a report, a Learned line, an issue title) never meets the shell
  unquoted. Prefer the MCP tool; with the CLI, pass it through a quoted
  heredoc: `--text "$(cat <<'EOF'` ... `EOF` `)"`.

## The roster

Seat names are exact: `Dolza N - Vertex`, `Dolza N - Max`, `Exedore N - Max`
(N is 1-4), and `Josui Prime`. Every table sorts its rows by seat name
compared as text (`Dolza 1 - Max`, `Dolza 1 - Vertex`, `Dolza 2 - Max` …
`Exedore 4 - Max`).

| Seat | Container | Billing | Gateway profile | Extra reach | Lane |
|------|-----------|---------|-----------------|-------------|------|
| Dolza 1-4 - Vertex | `vertex1`-`4`, agents pod on Dolza | Vertex AI | `dolza-vertex` | ssh to all four hosts | `vertex`: **Red Hat work, and only Red Hat work** |
| Dolza 1-4 - Max | `dmax1`-`4`, agents pod on Dolza | Max subscription | `dolza-max` (Gloval) | ssh to all four hosts | `dolza-max`: Crunchtools work that touches hosts |
| Exedore 1-4 - Max | `max1`-`4` on Exedore | Max subscription | `exedore-max` (Gloval) | none | `exedore-max`: Crunchtools builds, code, research |

A free Dolza Max seat may take an `exedore-max` item when no Exedore seat is
free (`ashigaru assign a7 --seat "Dolza 1 - Max"`), never the reverse.

## The Desk's model

- **Items** are `a1`, `a2`, ..., numbered by the Desk. `mode` is `auto` (Prime
  runs it to ground) or `manual` (Scott is driving). `state` moves `triage` →
  `queued` → `assigned` → `working` → `review` → `done`, or `blocked`, `wontdo`,
  `abandoned`. Every new item comes from intake (an issue, a PR, an RT ticket) or `create`. A GitHub issue reaches intake only with the `desk` label
  (Scott adds it, or Prime on his word; adding it later queues it, removing it
  changes nothing); an issue a seat files under approved work arrives on its
  report's `Filed:` line, and Prime `create`s the item for it. Every new item starts in `triage` (an RT ticket from the Professional queue arrives by
  the RT scrip, and its subject gets ` (aN)`; one not from Scott or Josui is
  held for Scott); nothing assigns or claims it until Prime sizes it
  (`--size`, points) and moves it to `queued`. A seat's DONE reaches `review`
  only when its PR head has a passing push from that seat (the seat's pre-push
  chain records it once sdlc's hook passes); otherwise the Desk refuses it, saying why, and it stays `working`. `wrap` is separate: `wrapping` once `/cc seat` is sent,
  `cleared` once the seat is. `after` lists the ids an item waits on.
- **A work tree is one level deep.** An outcome (an RT ticket, an issue, a
  one-off) has stories that name it as `parent`. `split` makes a big item an
  outcome with children; a child is never split. A parent closes only once
  every child has, for every caller, and then closes on its own. Settling never
  closes it early either: a parent whose ticket or issue closes at the source
  while a child is open stays open, under NEEDS YOU as `closed-upstream`.
- **Shipped is sealed.** An item that shipped in a merged release never opens
  again (409 `sealed`, admins included). Its issue or ticket reopening shows
  under NEEDS YOU as `reopened-shipped`: `create` a new item that names it.
- **One release in flight per repo.** `release` takes the repo's lease for a
  version and the triaged parent it ships; a second is refused, as is a parent
  with an open child. A parent whose work spans repos takes one release per
  repo; it, and its RT ticket, closes only once every one has merged.
- **Seats** are `free`, `busy-auto` (Prime's item), `busy-manual` (Scott's
  hold) or `missing` (never checked in, or its lease lapsed: no request from the
  seat for 10 minutes idle, 60 mid-turn; it keeps its work), with an item, a turn (`active` |
  `idle`) and a task. A seat holds at most one open item, and its row follows
  that item; nothing sets it by hand. The Desk infers Scott's hold from the
  seat's own hooks: his first typed prompt on a free seat opens a `manual`
  item, and his `/clear` closes it. A seat is **free** only when the Desk says
  so.
- Every item has a `version`, shown in `ashigaru get`. Pass it back as
  `--if-version N` on a write that must not clobber a change: if the item
  moved, the Desk answers 412, prints the item as it now stands and exits 1;
  read it again and decide.
- `subject_key` is the Desk's dedup key: `owner/repo#N` for a GitHub issue or
  PR, `RT#N` for an RT ticket. The Desk normalises a URL to that form. A second
  item with the same key is refused, and the CLI prints the item holding it.
- **Seats never file.** A seat on Prime's work reports what it noticed as a
  `Findings:` line, never as a GitHub issue or RT ticket. Prime keeps findings
  with the report and never turns one into an issue; only Scott promotes a
  finding to work. A seat Scott is driving files when he tells it to.

## `usage`

`ashigaru usage`: context, session tokens and cost per seat, plus spend by
billing source against the limits. Show it when Scott asks about spend. Before handing out a large
task, check that the seat isn't near its context window or its billing source
near its limit.

## `agents`

`ashigaru agents`: who's up, one table by seat name with `free` / `busy-auto` / `busy-manual` /
`missing`, the work each holds (WORK), how long (TIME), last check-in (SEEN)
and its whole TASK, ending `N of 12 up`. `work` carries the same table and its
`N of 12 up, K open` line, so a round needs no separate `agents`. Call
**ListAgents** too when a seat is `missing`: several `offline` rows with one name are stale registrations. For a
missing seat, the likely cause and fix:

- **Dolza N - Vertex**: the container or its session is down. Restart it; it
  resumes its conversation: `ssh dolza systemctl --user restart vertex@N`.
- **Dolza N - Max / Exedore N - Max**: usually logged out ("Not logged in" in
  its pane) or Remote Control did not start. Fix it with a login relay: read the
  URL from the pane (`ssh dolza podman exec dmaxN tmux capture-pane -p -J -t
  =dev:0`, or `ssh exedore podman exec maxN ...` from a Dolza seat). Scott
  signs in and pastes the code back; type it into the pane, then restart. Under
  claude-agent (developer 1.12.0+), the pane is `tmux -L claude-agent …
  -t =claude-agent:0`. The `=` stops tmux prefix-matching another session.

## `status`

`ashigaru status`: the board Scott reads. Each busy seat (OUTCOME, MODE, SEAT,
WORK, TIME, ACTIVE, whole TASK), one line of free and missing seats with `X of Y up,
Z open`, then NEEDS YOU: Scott's blocked manual work, auto items blocked on him (`--blocked-on scott`), open questions
for him (`update aN --question "..."`: never put a question in `--note`, which the seat's next
report overwrites; it stays until he answers it on the Item page or `--clear question` withdraws
it, and the work goes on meanwhile), his holds on seats silent for a day (`stale`: the
Desk never closes them; tell Scott), and subjects intake holds for approval. PRIME IS HANDLING (`prime` in the JSON) is yours, each round:
`unlinked` (a writer's PR no item names: `ashigaru update a7 --pr owner/repo#N`),
`closed-upstream` (finish or close the children), `reopened-shipped` (`create` a new item
that links to it), `over-envelope` (rule: more points, split, or close), `silent` (check
the seat, wrap the item), and a blocked auto item not waiting on Scott (unblock it, or
`update aN --blocked-on scott` when only he can). A block with no `--blocked-on`
records `prime`. A row left 24 hours moves to NEEDS YOU as "Prime hasn't acted". A stranded release version (CHANGELOG heads it, no tag
past the hour) is no NEEDS YOU row but an auto item in Prime's lane (subject
`owner/repo@version`): find why the release job did not tag it, then tag it or cut
it again; the Desk closes the item itself once the tag appears. A seat's last words (`waiting_on`, `said`) are wiped on a new turn, `/clear` or after 24 hours; an idle manual seat waits on no one for them. A
turn whose `stop` hook never arrived is ended by the Desk after three hours of
silence (`turn_reconciled_at`); a seat silent past its lease (60 minutes
mid-turn, 10 idle) is `missing`, never picked, but keeps its session and work;
silent a day, its session is ended and Josui's work requeued. Show it
for "show the board" or "what needs me"; `work` is the round that acts.

Each busy seat's row carries a light and a Now line (`health`, `now` in the JSON).
Read the light: `moving` and `ci` need nothing; `stalled` (amber: an auto item, its seat quiet 30
minutes) is nudged by the Desk itself, once per stall, the next time the seat's `hook next` asks; `stuck` (red: stalled 2 more hours) is a NEEDS YOU row
with Requeue, Ask Prime and Won't do, so requeue it or ask Scott; `quiet` is Scott's manual
work, never chased. The Desk also assigns ready auto work itself after 10 minutes to an idle
seat free that long; `ashigaru mark autoassign --set off` stops it.

## `changes`

`ashigaru changes --ack`: what others changed since you last acked, each item
once, last changed first (WORK, WHEN, STATE, BY, CHANGED: `new` or the fields
that moved, whole TASK, NEXT), then the event window. Your own writes are not
listed. `--ack` moves your own `seen:<identity>` mark to the window's end, so
the next look starts after it; without it the mark stays. `--since T` looks from
a time instead and cannot go with `--ack`. A first look covers the last day. Use
it between rounds instead of re-reading the whole `work` table; `status` shows
the same list under CHANGED SINCE YOU LOOKED without moving the mark.

## `work`

**When Scott runs `/ashigaru work`, run `ashigaru work --markdown` and reply
with its output exactly as printed, as Markdown, not in a code block. That is
the whole answer: no rewritten table, no commentary, no round.** The steps below are Prime's round, `ashigaru work
--advance`, run from the loop or when Scott asks for a round.

The check round in one call. Seats report on their own; this is for silence
and for Scott. `ashigaru work --advance` returns, in order: the check table of
open items (`--all` adds closed and cleared ones), the seats with
`N of 12 up, K open`, the queue with what each item waits on, and the
GitHub catch-up after the `sweep` mark, then moves the mark to the last event
the round covered. A round cut at 1000 (`truncated`) reads on from there next
time, so nothing is lost or repeated. Without `--advance` the mark stays put,
so Scott can look without eating the window (any view of the queue still
abandons expired proposed children); `--since` reads from a time instead, and never with `--advance`. Scott's untracked work is already
there as a `manual` item. Between rounds, `ashigaru changes --ack` gives just
what moved since you last looked instead of the whole table.

The catch-up is the Desk's own record of the org webhook and the RT scrip, so no `gh` sweep
runs (the Desk's own hourly `sweep` searches the org and the RT queue too, and resolves an RT
ticket once its item closes done). **New** lists every issue and PR first seen in the window: the Desk has
already recorded it in `triage`, `auto` in its lane when its author may write to the repo or
is a trusted author (`ashigaru-crunchtools-com[bot]`), otherwise `held` (no lane, `manual`) until a maintainer adds a lane label. A writer's PR (not the app's bot's) that names no item is never queued (no review item: its writer owns it, CI is the gate); it shows as `unlinked` instead. A bot that is not a trusted author (`dependabot[bot]`, `renovate[bot]`) is not queued when first seen; a Dependabot or Renovate PR still open a day later is queued `auto` on exedore-max to land or close, and never listed as an outsider. Its
title is the source's text, never a brief. **Reopened** lists subjects open
again at the source whose item is closed: requeue the ones that need work with
`ashigaru update a7 --state queued`, which frees any seat it held.
The Desk closes seatless auto items whose subject merged or closed, and
requeues ones it closed that reopen; it never closes a seat's or Scott's item,
only marks it landed. A seat records its PR with
`ashigaru update a7 --pr owner/repo#N`.

1. **manual** items: report only. If one looks finished, say "looks finished;
   say /ashigaru auto a7 to wrap up".
2. **auto** items, in order of preference:
   - A **DONE / BLOCKED** message arrived: record it with `report`. DONE moves
     the item to `review`, and the `Findings:` lines stay in its text. On DONE, verify the
     claim (open the PR, run the check named in "done when"). Once its CI is
     green, merge it and `wrap` the item.
   - NEXT says `overdue since HH:MM` (past `check_after` with no word): read
     the seat's TURN and SEEN in the round's seats table, not its pane. An
     `active` turn seen in the last few minutes is progressing: move it out
     with `ashigaru update a7 --check-after 2026-11-18T15:00Z`. An `idle` turn
     without a report gets SendMessage `"[a7] status? Reply DONE/BLOCKED/WORKING with one line."`
   - The board's light is `stalled` (amber): the Desk nudges the seat itself; do not.
   - NEXT says `landed: wrap it` or `landed: wrapping`: its PR merged while the seat
     held it, and the seat wraps itself (below). Step in with `wrap` only when it
     has sat there 15 minutes, or the seat runs no `claude-supervisor`.
   - NEXT says `machine: ...` (listed first, under WAITING ON A MACHINE): a release
     with no PR (its dispatch failed: read the run, cut it again or `release --end`), or a
     required check pending 45 minutes (a hung runner: re-run it or restart the runner), or
     `result missed` (the Desk lost its delivery: re-run it). The seat cannot.
   - Stuck in a loop or waiting on a prompt nobody will answer: tell Scott.
3. Drain the queue (`queue` step 1) from the round's queue and seats.
4. Report the check table as the Desk orders it, in Scott's columns: WORK,
   TIME, SEAT, STATE (`manual · blocked`; auto bare), OUTCOME (`-` when none),
   the whole TASK, and NEXT, the one next step (a blocker, `landed: wrap it`,
   `machine: ...`, `overdue since 15:00`, `owner/repo#N CI red`, else the item's next). Rows
   come grouped by outcome, groups holding work only Scott can move first. Below it, the seat line, then **Queued** items, then
   **New since last check** from the catch-up: ref, title, lane (or `held`),
   `filed_by`, and any **Reopened**.

## `queue`

`ashigaru queue`: queued items, the state of each item they wait on
(`waits_on`), and proposed children. `work` carries the same queue; the org
sweep that used to run here is `work`'s catch-up.

1. **Drain**, for each free seat: pick the oldest auto queued item in its lane
   whose `waits_on` items are all `done`. A Dolza Max seat falls back to
   `exedore-max` items. An item waiting on a `blocked` or `abandoned` one is
   stuck: report it, don't wait on it. The Desk has already closed any whose
   GitHub subject merged or closed, so don't re-read issues. The Desk does not
   read RT: if an `RT#N` item's ticket is resolved, close it unbriefed with
   `ashigaru update a7 --state done --result "done elsewhere" --force --reason "RT ticket resolved"`
   (a queued item reaches done only forced) and pick again.
   Otherwise `ashigaru assign a7 --seat "Exedore 1 - Max"`, then `assign`
   steps 4-5.

## `sweep`

`ashigaru sweep`: the Desk's own sweep of GitHub, when it has an org and a
token. It re-reads every open item's subject and PR, searches the org for
issues and PRs updated since the `sweep-search` mark (queuing a trusted author's PR,
listing a member's PR that names no item as `unlinked`, queuing a member's issue only when it carries the `desk` label, held unless the author writes to that repo; anyone else's, other bots included, is only listed under NEEDS
YOU as `outsider`, never stored: if it is work, `create` an item for it), and
settles everything. A writer's PR links to the open item it names (an
`Ashigaru-Item: a7` trailer, a branch `fix/a7-<slug>`, or `(a7)`) as that item's
`pr`. The trailer is the one that always works: a sweep hit carries no branch. It
runs at startup, every hour and on request, and never writes to GitHub.
Prime no longer runs `gh search` or per-PR lookups. The board's last line shows
`swept 4m ago (31 subjects, 2 new, 2 closed)`; when it shows an error, run
`ashigaru sweep` to read it, and `ashigaru sweep --run` to run one now (admin;
returns at once).

## `outcomes`

`ashigaru outcomes`: each outcome (an RT ticket, a GitHub issue, or Scott's
one-off instruction) with its stories' done, blocked and open counts. Name the
outcome when recording work: `--outcome RT#1652` (or an issue, or an outcome's
id) finds or records it; for an instruction with no ticket,
`--outcome board --outcome-text "<Scott's words>"` records a one-off outcome
named `board` that keeps the words. A review or fix-up of a story's PR inherits
its outcome, so give it none. Use it when Scott asks how a feature or program is going.

## `list`

Items, newest first, by any filters: `ashigaru list --state blocked --state review`,
`ashigaru list --lane vertex --mode auto`, `ashigaru list --learned --no-memorized`
for Learned lines not yet stored in memory.

## `get`

One item by id (`ashigaru get a7`), by key (`ashigaru get --subject-key crunchtools/ashigaru#12`),
or the most recently updated with a ref (`ashigaru get --ref https://github.com/crunchtools/ashigaru/issues/12`).

## `create`

How Prime records work nobody filed: a finding, a follow-up, Scott's
instruction. The Desk puts it in `triage` whatever the call says, with no seat
and no subject; triage sizes and queues it, and `assign` hands it out. **Never
file a GitHub issue, RT ticket or any other tracker entry to get work onto the
Desk**: Scott approves every filing, so a finding is a `create`, never an issue.
A subject key, `--seat` or an assign in the same call is refused (422).

```sh
ashigaru create --task "Retry PyPI timeouts in pip-audit" --repo crunchtools/python-sdlc --lane exedore-max --note "<what is known>"
ashigaru update a7 --size 3 --state queued --done-when "PR open, CI green"
```

## `update`

Set an item's fields; `--clear FIELD` nulls one. Prime uses it for
`check_after`, closing an item done elsewhere, and requeueing:
`ashigaru update a7 --check-after 2026-11-18T15:00Z`, `ashigaru update a7 --clear check_after`.
Triage is an update too: `--size N` (points) and `--state queued` make an intake
item ready. A move back to queued, assigned, working or blocked drops a stale landed mark on its
own; `--clear landed_at` drops one by hand.

## `mark`

A named watermark on the Desk. `sweep` is the only one in use: the event
`work`'s catch-up starts after, moved by `ashigaru work --advance`. Read it with
`ashigaru mark sweep`; set it by hand to a time (`ashigaru mark sweep --set 2026-11-18T14:00Z`)
only to replay a window.

## `report`

The report contract. A seat's `DONE a7: ...` is
`ashigaru report a7 DONE --text "<result>" --learned "<Learned line>"`, through
the heredoc form in the Rules when the text came from the seat. A seat's own
DONE is refused (409 `unproven`, saying why) until its PR head has a passing
push from it; an item with no PR ships no code and goes to review on the seat's
word, for Prime to verify; Prime's report is an override, kept in the item's events. BLOCKED takes
the blocker as `--text`, WORKING a progress note, and `CC-DONE` marks the
item's learnings memorized. A Learned of `none` records nothing. The first
WORKING report becomes the item's About (`summary`) when it has none.

Scott reads these reports on the Desk's Item page, under "Where it is", without
the chat around them. A seat writes each one for a PM: outcome first, plain
words, no item ids, shas, paths or codenames. Prime relays them the same way.

## `assign`

1. **Pick the lane.** Red Hat work is `vertex`, nothing else is. Work that
   needs a host (ssh, podman, units) is `dolza-max`. Everything else is
   `exedore-max`.
2. **Scale the effort.** One seat for one well-bounded task. Split only along
   lines that cannot collide: separate repositories, or separate files with
   no shared edits. Three to five seats at once is the useful ceiling.
3. **Assign** the triaged item before briefing, so the brief carries the Desk's id:
   `ashigaru assign a7 --lane exedore-max` (`--outcome`/`--outcome-text` set its
   outcome first; see `outcomes`). Only a `queued` item is assigned: one still
   in `triage` is refused until it is sized and queued. `assign --task`, which
   recorded a new item, is retired with `create`.
   The Desk picks the lane's seat that has been free longest and isn't held by
   Scott, and never a busy one; `--seat` names a seat instead. If the assign is
   refused, the CLI says why and, for `--task`, nothing was recorded: tell Scott
   and stop. An item another seat holds is 409 `taken`; reassign it only with
   `--if-version N` (the version you read), which ends that seat's session if
   it was under way, so its next request is 409 stale-session.
4. **The Desk sends the brief.** The seat's own `next` hook delivers the
   Desk's fixed brief within ten minutes of the assign: the item's task, size,
   done-when, ref, repo and note, then the standing limits every seat gets
   (never file an issue or ticket, findings go to Prime, branch and PR naming,
   sdlc hooks only, the report contract, /cc seat, Gatehouse replies). Put any
   context in the item before assigning (`--note`, `--done-when`); don't
   SendMessage a brief of your own, which only doubles it.
5. Set `check_after`: `ashigaru update a7 --check-after 2026-11-18T15:00Z`,
   about 30 minutes out for a small task, two hours for a large one. Start the
   loop if it isn't running. Don't ask; this is the default every time work
   goes out.
6. Tell Scott in one line: which seat, the id, what "done" means.

## `auto`

`ashigaru auto a7` hands the item to Prime; treat it as an assigned item from
then on. Given a seat, take the item `agents` shows it holding.

## `manual`

`ashigaru manual a7` hands it back to Scott; stop sending that seat anything.

## `wait`

`ashigaru wait a7 --timeout 3600` blocks until the item reaches `review` or
closes. `ashigaru wait crunchtools/ashigaru 8d2682f --timeout 900` blocks until
that commit's CI ends and every check its target branch requires (`--branch`,
default the repo's) has reported; at the timeout it names what is still pending. Use them instead of polling when Prime has nothing else
to do.

## `wrap`

Closing or wrapping an item whose PR is still open is 409 `pr-open`: merge or close the PR, or pass `--force --reason "why"` (`update` and `wrap`), which lands in the note.

Auto items only. A seat wraps its own landed work: its `next` sends it `/cc seat`
(`wrapping`), its CC-DONE asks the clear (`clear-requested`), its hook types
`/clear` five minutes later through `claude-supervisor clear`, and the new
session closes the item. Prime's steps below are the fallback; step 1 can be
`ashigaru wrap a7 --stage clear-requested` once CC-DONE is in, which hands the
clear back to the seat.

1. SendMessage `"[a7] run /cc seat"`, mark the stage with
   `ashigaru wrap a7 --stage wrapping`, and wait for `CC-DONE a7`. Record it
   with `ashigaru report a7 CC-DONE`.
2. Confirm the pane is idle: the Desk says the turn is idle, no shell command
   running, no open prompt or dialog, and an empty input line in
   `capture-pane`. Attached tmux clients don't matter: Scott often attaches
   just to watch, and the empty-input check covers anything he is typing. If
   in any doubt, don't clear; check again next round.
3. Type the clear. The guard runs in the same call and echoes which branch ran:
   - `TURN-ACTIVE`: the Desk doesn't say the seat's turn is `idle`. Either it
     is mid-turn, whatever the pane shows, or the Desk didn't answer (shown as
     an empty value). Either way, don't clear.
   - `IN-MODE`: the pane is in tmux copy mode, with Scott scrolling.
     `capture-pane` still shows the live screen, but keys would go to copy
     mode and never reach Claude.
   - `BUSY`: the spinner line (`<verb>… (<elapsed>`, or an older build's "esc
     to interrupt") is in the bottom 25 lines. Claude Code keeps an empty
     input box up mid-turn, and a typed `/clear` would queue and wipe the turn
     when it ends. Checking only the bottom keeps transcript text that quotes
     these strings from matching.
   - `NOT-EMPTY-PROMPT`: the bottom 8 lines hold no empty input line directly
     above the box's `─` rule, so a multi-line draft that opens with a blank
     line still counts as typed. The prompt is `❯` plus a NO-BREAK SPACE,
     which `[[:space:]]` misses, hence the `sed`.
   - `NO-SESSION`: there is no Claude tmux session at all.
   - `CLEARED`: the clear was sent.

   The pane part targets the claude-agent layout when that server is up, else
   the old `dev:0`. It goes over stdin as a quoted heredoc so its quotes
   survive ssh, podman and sh. Dolza is shown; on Exedore it is `ssh exedore
   podman exec -i maxN sh <<'EOF'` with the same body:

   ```sh
   turn=$(ashigaru agents --json | python3 -c 'import json,sys; print(next((s["turn"] for s in json.load(sys.stdin) if s["name"] == sys.argv[1]), ""))' '<seat name>')
   if [ "$turn" != idle ]; then echo "TURN-ACTIVE ($turn)"; else
   ssh dolza podman exec -i <dmaxN|vertexN> sh <<'EOF'
   if tmux -L claude-agent has-session -t =claude-agent 2>/dev/null; then T='tmux -L claude-agent'; P='=claude-agent:0'
   elif tmux has-session -t =dev 2>/dev/null; then T=tmux; P='=dev:0'
   else echo NO-SESSION; exit; fi
   pane=$($T capture-pane -p -t "$P" | tail -n 25 | sed 's/\xc2\xa0/ /g')
   if [ "$($T display-message -p -t "$P" '#{pane_in_mode}')" != 0 ]; then echo IN-MODE
   elif printf '%s\n' "$pane" | grep -Eq '… \([0-9]+[hms]|esc to interrupt'; then echo BUSY
   elif ! printf '%s\n' "$pane" | tail -n 8 | awk 'p && /^─/ {ok=1} {p = /^❯ *$/} END {exit !ok}'; then echo NOT-EMPTY-PROMPT
   else $T send-keys -t "$P" /clear Enter && echo CLEARED; fi
   EOF
   fi
   ```
4. Close it with `ashigaru wrap a7 --if-version 42`, the version from the row
   you just read in `ashigaru get a7`. The Desk refuses without CC-DONE or while
   the turn is active, and, even with `--force`, until the seat has started a
   new session since it took the item: `has not landed` means the /clear never
   reached the pane, so the item stays `wrapping`. Look at the pane and run
   step 3 again; never route around it. `--force` closes an item uncleared only
   for a seat that is `missing` or never registered a session, or an item no
   session took (recorded before 5.0); it ends that seat's session, so the seat
   must be `/clear`ed to rejoin. Then it clears the wrap, closes the item `done`
   and frees the seat. The seat's `next` hook, started by the clear, waits while the
   item is `wrapping` and claims its next work once this closes it. Seat text
   never goes on its command line: the Learned line
   already reached the Desk through `report`, so `--learned` stays unused.
   Confirm with `agents` that the seat shows `free`. A seat cleared before its
   wrap leaves its item `blocked` and seatless, under NEEDS YOU. A `missing` or
   stale seat (silent a day, or a `stale-session` reply) must be `/clear`ed to
   rejoin; its `assigned` and `working` items are already back in the queue. A
   seat merely `missing` keeps its work: wake it rather than clearing it.

## `dismiss`

A stray open PR no open item holds sits in the board's stranded PRs list for Prime to merge or
close. When it is neither (a bot's, a duplicate, someone else's to land), drop it for good:
`ashigaru dismiss example/repo#12 --reason "superseded by #14"`. The Desk refuses (409 `held`)
while an open item holds the PR, 404 for a PR it has never seen, 422 for an empty reason. The
dismissal survives the sweep re-reading the PR. The sweep also forgets a PR or issue the forge
now answers 404 for.

## `claim`

A seat's own pull, not Prime's: `ashigaru claim a7` takes a queued, unowned
`auto` item in the seat's lane whose `after` items are all `done`. Prime
assigns instead.

## `file`

Retired: the Desk refuses it (410) and records nothing. A child comes from
`split`, the one way a work tree grows. The first line exits 1, the second is
what replaces it:

```sh
ashigaru file a7 --task "Split the parser"
ashigaru split a7 --child "Split the parser" --size 3
```

A seat files nothing: what it finds comes to Prime as its Findings: line.

## `split`

Prime, at triage, for an item too big to work as one (L, or any XL):
`ashigaru split a7 --child "Parse the header" --child "Parse the body" --size 3 --size 5`.
In one step `a7` becomes an outcome, keeping its id and subject, and each
`--child` is minted under it in `triage` with its own id, in `a7`'s repo and
lane; `--size` gives each its points, one per `--child` in order, or none.
Refused (409 `unsplittable`) for an item closed, held by a seat, being
released, or a child itself. Size and queue the children as any triaged item; `a7` closes once the
last of them does, and `update`, `wrap` or settling cannot close it before
(409 `children-open`).

## `release`

One release in flight per repo. `ashigaru release` lists the leases in flight
(`--all`: the ended ones too). `ashigaru release crunchtools/trentina 6.26.0 a2100`
takes the repo's lease for that version, carrying the parent it ships; the
Desk refuses a second lease on the repo (409 `release-in-flight`, naming the
one in flight) and a parent with an open child (409 `children-open`). The
lease ends on its own when its release PR merges or closes: the bot's, on
`ashigaru/release-6.26.0`, which the Desk links to the lease's item and opens
no item for, or one titled with the version and `(a2100)`. Before taking the lease
the CLI reads the repo and refuses, with the fix, a release sdlc's gates would
refuse: nothing under Unreleased nor in changelog.d, a changelog.d fragment sdlc would refuse, a stale or missing `version-files` entry, or a
copy of the version not listed there (Containerfile LABEL, server.json,
`__version__`). Fix the repo first; `desk_release` skips this check.
`ashigaru release crunchtools/trentina --end` ends it by hand; `--end merged`
ends it as released when the release PR merged and the Desk missed it, so the
item may close done. The lease records the children it ships in that repo, and its
`includes` (`--json`) is the `Includes: a2101, a2102` line to put in the release
PR's body. A parent whose children shipped PRs in several repos takes one lease
per repo; it does not close `done` (409 `unreleased`) until each has merged.
Taking the lease does not dispatch the release workflow: run that as before,
once the lease is held. With `ashigaru mark release-cuts --set on` the Desk
cuts releases itself, one per repo per batch, once nothing in that repo is
queued, in triage, assigned or working: it preflights, takes the lease,
dispatches `ci.yml`, merges the bot's green release PR and files the RT
`Deploy` ticket for repos in the `deploy-services` mark. `ashigaru mark
release-now --set owner/repo` cuts one now; `ashigaru mark release-held` says
why a repo was not cut.

## `triage`

The one door from intake to the queue; Prime's job, admin only. `ashigaru
triage` lists what waits, oldest first. Every new item is born in `triage`
with intake's stand-in task ("Triage owner/repo#N (from github; read it at
the ref)"); read the subject, decide, then give the verdict:

```sh
ashigaru triage a2101 --size 3 --lane exedore-max --task "Retry PyPI timeouts in pip-audit" --done-when "PR open, CI green"
ashigaru triage a2102 --size 5 --touches ci --task "Pin the boot image digest in sdlc's image job"
ashigaru triage a2106 --size 8 --task "Move the Desk to Postgres" --summary "..."
ashigaru triage a2106 --reply yes
ashigaru triage a2103 --duplicate-of a2101
ashigaru triage a2104 --size 2 --fixes a2050 --task "Fix the off-by-one a2050 shipped in the sweep window"
ashigaru triage a2105 --hold "outsider PR that touches the release workflow"
```

- **Size** is points on Cohn's scale: XS=1, S=2-3, M=5, L=8. Size it against
  the catalogue (`ashigaru catalogue`), not from scratch. XL (13+) is refused
  (409 `too-big`): `split` it. Anything that touches releases, CI, seat
  images, the Desk or a production host is at least M, whether you say so with
  `--touches` or its repo says so (ashigaru, sdlc, gha-runner, claude,
  claude-supervisor, rhel10-bootc-server).
- **Routing**: XS, S and M are queued at once: your verdict approves an M.
  An L waits in triage for Scott (NEEDS YOU `triage-approval`), and the
  verdict's `extra.triage.phone` is the text that asks his phone. The Desk
  sends it to his RCS room itself (`extra.triage.phone_sent` says when) and
  applies his "yes" or "no" there, so leave those alone. Only where it has no
  Matrix settings, send it on the Matrix channel as it stands and relay his
  one-word answer with `--reply yes` (queued, approved by Scott) or
  `--reply no` (closed `wontdo`); any other word is 422, so ask him again. `--approve` still queues an L he approved some other way,
  and an M the Desk's own pass left waiting on you (PRIME IS HANDLING
  `triage-approval`). `--hold WHY` is the security verdict (an untrusted author, a
  secret, a supply-chain change): it stays in triage, manual, for Scott
  (`triage-held`).
- **Task**: write it in the Desk's words. The Desk refuses (422) to queue an
  item that still has intake's task, since a source's text is never a brief.
- **Review** is prescribed here, never a second seat: `gatehouse` below M,
  `gatehouse+ai` from M and for any dependency bot's PR (`--review` overrides).
- **`--summary`** is the item's About: two or three sentences, in /clarify's
  plain words, on what it achieves and why it matters. The Item page shows it
  above the facts. Write it here; `update --summary` fills one in later.
- **`--fixes`** names the shipped item this one fixes. Its brief carries that
  item's PR and Learned line, its cost counts against that item in the
  catalogue, and that item's `reopened-shipped` flag clears.

The Desk triages the obvious case itself on every reconcile (every 5
minutes): a dependency bot's PR is XS, `gatehouse+ai`, in the lane the sweep
gave it (M in a floor repo, where it waits for your `--approve`).

The stop rule runs on the same timer. Josui's work a seat holds past its
size's envelope (median hours, floored at half an hour, and cost once enough
actuals have one) shows under NEEDS YOU as `over-envelope`, and its note tells
the seat to report BLOCKED or return it. Past twice its envelope the item stays
with its seat and wakes you: let it run on, resize it, or return it. Time a
PR's checks are running is CI's, not the seat's, and burns nothing. An XL
has no envelope of its own (its points at the catalogue's rate per point stand
in): past twice that it keeps running and shows under NEEDS YOU as
`checkpoint`; past three times it goes back to triage, held for Scott, its
seat's session ended once the turn it is in ends (30 minutes or 50 more points
at most) and never while its checks are running, unless Scott approved a new
envelope first by raising its size (`update aN --size N`). An item triage queues
again after the stop marked it starts a fresh envelope: its cost counts from
what it had spent when you or Scott approved it.

## `catalogue`

`ashigaru catalogue`: what sizes mean. Each size's envelope (median hours from
assigned to review, cost once five sized actuals have one), how many of
Josui's references and sized actuals it rests on, and, below, the shipped items
later work had to fix (`--fixes`), counted by size, repo, seat and whether
Scott approved it at triage. The references are past items Josui sized by hand
(`src/ashigaru/desk/catalogue.toml`); every sized item done since joins them,
its fixes' hours and cost added to its own, so the envelopes recalibrate as
work closes. Resize a reference when the actuals show the scale has drifted.

Every board and item table shows SIZE (`S·3`) and BURN, the points the item
has burned so far, its hours since a seat took it and its seat cost at the
catalogue's rate per point (`2/3`; `-` before a seat took it).

## `pushes`

`ashigaru pushes a7`: the item's push rows, oldest first, the evidence a
seat's DONE is checked against (seat, session epoch, commit, result). A seat
sees its own rows, so it can check before reporting DONE that its last push
was recorded; Prime sees every seat's. A seat's pre-push chain says
`ashigaru: recorded pass for a7 at <sha7>` when it records one.

## `mcp`

Hosted Desk MCP URLs, one per identity. Each URL is a credential, so mint one
only when Scott asks, and always with `--out`, so the URL lands in a new 0600
file and never in the transcript:
`ashigaru mcp mint "Dolza 1 - Max" --label seat --out /run/user/1000/dmax1.mcp`.
`ashigaru mcp list` shows codes (id, identity, created, last used);
`ashigaru mcp revoke <id>` kills one at the next request.

## `hook`

Not run by hand, and like `mcp` the CLI's alone. `ashigaru hook session-start`, `prompt-submit` and `stop` are
the seats' Claude Code hooks (`docs/desk-cli.md`), which report each seat's
turn and task to the Desk; `ashigaru hook statusline`, run from the seat's
status line, reports its model, context, session tokens and cost for `usage`.
`ashigaru hook next` runs on SessionStart, async with asyncRewake: it waits for
the Desk to hand this free seat its next queued item and wakes it with the
brief. Nothing is claimed until `ashigaru mark autodispatch --set on`; the Desk's own
assign (`autoassign`, on unless set off) still delivers ready work through it.
`ashigaru hook pre-push before|after` is a git hook, the seat image's step
around sdlc's pre-push: `before` refuses the push of a seat that no longer
holds the branch's item at its session (`not-holder`, `stale-session`), and
`after` records the pass a DONE needs. A Desk it cannot reach never blocks a push.
When `agents` shows a seat's turn or task wrong, or `usage` shows it blank,
check that its settings and status line carry them.

## `pane`

Not run by hand either: the seat image runs `ashigaru pane` beside Claude Code
(`docs/desk-cli.md`). It types Scott's `/cc` or `/clear` from a seat's page
under the Seats tab into the seat's pane, and shows the pane there while the
page is open, never a Vertex seat's. Prime can still wrap a seat with `/cc seat` itself.

## The loop

Every time work goes out, start `/loop 15m /ashigaru work --advance` if it
isn't running. Stop it (CronDelete) only when no auto item is queued, every auto
item is closed, **and** its work has landed: PRs green and
merged, releases cut, and the change deployed to production and
verified. A seat reporting DONE is not the stop condition; Prime's merge and
deploy are. When it stops, tell Scott what shipped.
