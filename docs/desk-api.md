# Desk API contract

The Desk is the 3.x service (`docs/design/ashigaru-3.md`, "The Desk"). The CLI,
the MCP server, the Claude Code hooks and Josui are all clients of this API.
The machine contract is [`desk-api.json`](desk-api.json) (OpenAPI 3.1),
generated from the code by `ashigaru-desk openapi`; a test fails when the two
differ.

Stack: FastAPI over the standard library's `sqlite3`, because its pydantic
models are both the validation and the published OpenAPI, so the contract
cannot drift from what the service enforces.

## Auth

Every route but `/healthz` takes `Authorization: Bearer ash_<key_id>_<secret>`.
A key belongs to one identity. Only its SHA-256 digest is stored; the token is
returned once, by the mint call. Keys never travel in a URL or a query string.

| Role | Who | Reads | Writes |
|---|---|---|---|
| `admin` | Josui, Scott | everything | every item, seat, identity and key |
| `seat` | one worker; its identity name is its seat name | everything | open items whose `seat` is its name, claims, `turn`/`task` and usage on its own seat row, its own keys (revoke) |
| `ci` | a job | everything | its own keys (revoke) |

A seat may set only `state`, `result`, `next`, `learned`, `note`,
`blocked_reason`, `blocked_on`, `memorized` and `check_after`, and may move an item only to
`working`, `review` or `blocked`. Josui verifies and closes. Once an item is
closed (`done`, `wontdo`, `abandoned`) or its wrap is `cleared`, only an admin
may change it or file under it. A seat row's `lane` is admin-only. Its `status`,
`owner` and `item` are derived from the seat's open item, so no one sets them
(see Seats).

The first admin key comes from the host, since every API call needs one:
`ashigaru-desk mint-key "Josui Prime" --role admin --db <file> --out <new key file>`,
which writes the token to a new file, mode 0600, and never prints it. If the
identity exists with another role it refuses, unless `--change-role` is given.

Every 4xx body is `{"detail": "..."}`; each route's contract lists the codes it
can return. A 409, 410 or 412 body also carries a `code`: `stale-session`,
`busy`, `held`, `unseen`, `no-lane`, `missing`, `derived`, `not-ready` (a wrap
before CC-DONE or mid-turn), `unproven` (a seat's DONE with no passing push for
its PR's head), `pr-open` (a close as `done` or `wontdo`, or a wrap, while the item's PR or its own subject is open), `not-holder` (a push for an item the seat does not hold),
`unready` (an assign or claim of an item in `triage` or `proposed`), `unsized`
(a move from `triage` to `queued` with no `size`), `children-open` (a close, or
a release, of a parent with an open child), `unreleased` (a close as `done` of
an item that owes a repo a merged release), `unsplittable` (a split of an item
closed, held by a seat, a child itself, or being released), `release-in-flight`
(a second release lease for a repo, or a close of an item with one in flight),
`closed` (a release of a parent closed with its children), `sealed` (a move
out of a closed state of an item shipped in a merged release), `not-triage` (a
triage verdict on an item not in triage), `too-big` (a triage size of 13 or
more: split it), `retired` (410) or
`version`.

A seat's requests carry `X-Ashigaru-Session`, the Claude Code session id its
hook was handed or its shell sees as `CLAUDE_CODE_SESSION_ID`. One that names
another session than the seat's current one, or a session the Desk has ended,
is 409 `stale-session` and changes nothing, its body's `session` naming the
seat's current session (null once the Desk ended it); the request is in that
session's epoch. A 5.0 client sends `X-Ashigaru-Epoch`, the epoch its session registered,
instead or as well, and is held to it. A REST request naming neither is
accepted only from a seat that never registered a session (epoch 0, a 4.x
client); MCP tool calls name neither and are not fenced.

Writes to an item take `If-Match: <version>`, where `version` is the item's last
event's seq. When the item has moved since, the write is 412 `version` and
changes nothing. Without the header the write applies as before.

## Routes (all under `/v1` but `/healthz`, `/webhook/` and `/api/rule-approvals/`)

| Route | Does |
|---|---|
| `GET /healthz` | 200 with the schema version; no key |
| `POST /webhook/{forge}` | a forge's webhook delivery (`/webhook/github`); its signature, not a key, authenticates it (see Webhooks) |
| `GET /me` | the caller's identity and role |
| `GET /items` | list, newest first; filters `state` (repeat it for any of several), `seat`, `lane`, `kind`, `mode`, `parent`, `subject_key` (normalised the same way), `ref`, `learned` (true: a Learned line other than `none` is recorded) and `memorized`; pages of `limit` (200, at most 1000) from `offset` |
| `POST /items` | admin (403 for anyone else): record work nobody filed, a finding above all. The item lands in `triage` with no seat, whatever `state` says; a `subject_key` (intake's), a `seat` or an `assign` is 422. 201 with the item. Also 422 `second-seat-prohibited` (see One seat per PR). |

| `GET /items/{id}` | one item |
| `PATCH /items/{id}` | the fields sent change; `null` clears; a `subject_key` that is a ref is stored as its key (a GitHub issue or PR URL or `owner/repo#N` becomes `owner/repo#N` in lowercase, an RT URL or `RT #N` becomes `RT#N`); `outcome` (an outcome's id, or an issue or RT ref: the item of kind outcome for it, recorded if none; a PR's ref is 422) or `outcome_text` (a new one-off outcome keeping the instruction as its note) sets `parent`; `pr` is settable by an admin and by the item's seat, and links that PR to the item (moving it from any other); `size` (points) is an admin's, set at triage; `blocked_on` (`scott`, `prime` or `seat`: who a `blocked` item waits on) is an admin's and the item's seat's, a move to `blocked` naming nobody records `prime`, leaving `blocked` clears it, and one on an item that is not and does not become `blocked` is 409 `not-blocked`; `question` (admin only) is an open question for Scott: the Desk stamps `question_by` and `question_at`, no report touches it, it lists under NEEDS YOU (`question`) while the item is open, and `null` or a blank one withdraws it, taking both stamps with it; takes `If-Match`. A move to `done` or `wontdo` while the item's `pr`, or its own `subject_key` issue or PR, is open at the forge (the Desk's `subjects` mirror) is 409 `pr-open` (a `done` whose subject the Desk closes at the source itself, an RT ticket, passes), unless the body also has `force: true` and a non-empty `reason`, which is appended to the `note` (neither is stored). A `state` move follows rule 5 (`model.TRANSITIONS`): triage → queued → assigned → working → review → done, with assigned → review for a seat's DONE; any open state may go to `blocked`, `wontdo`, `abandoned`, back to `queued` or `triage`, a `blocked` item resumes to `assigned`, `working` or `review`, and a closed one only reopens to `queued` or `triage`. Any other jump (`queued` to `done`, say) is 409 `illegal-move` unless an admin sends `force: true` and a non-empty `reason`, which is appended to the `note`; out of triage it is 409 `untriaged`, and a shipped item stays `sealed` whatever is forced. A seat's move to `review` needs the evidence `report` DONE does (409 `unproven`); an admin's is Josui's override. A `seat` moves the item: the new seat must hold no other open item (409 `busy`) and must have reported (409 `unseen`), and the old seat is freed; moving to `queued` or `proposed` drops the seat, and a seat given to a queued item makes it `assigned`. A seat's write to an item that another session took (its `epoch`) is refused. One that sets `seat`, `pr`, `ref` or `subject_key` on an item working on a PR another item owns is 422 `second-seat-prohibited` (see One seat per PR) |
| `POST /items/{id}/report` | the report contract (a seat's first `WORKING` text also becomes the item's `summary` while it has none): `DONE` to `review` with `text` as the result, from a seat only when the item's PR head (as the forge last reported it) has a passing push from the seat holding it in the session that took it (`POST /items/{id}/pushes`), else 409 `unproven` saying why and the item stays as it was, `BLOCKED` to `blocked` with `text` as the reason, `WORKING` to `working`, `CC-DONE` sets `memorized`; a `learned` of `none` is not recorded; takes `If-Match` |
| `POST /items/{id}/pushes` | seats only: record one push for the item the seat holds, `{sha, result: pass\|fail}` (the full commit), at the seat's epoch: the evidence a DONE needs, which the seat's pre-push chain sends (`ashigaru hook pre-push after`, reached only once sdlc's hook passed). 409 `not-holder` unless the seat holds the item, open; 409 `stale-session` from a session the Desk ended or one other than the session that took the item. The seat's last row for a commit counts, so a later fail undoes a pass. CI's `check` run is to replace it (`dispatch.unproven` is the one place it is read) |
| `GET /items/{id}/pushes` | `desk_pushes`: the item's push rows, oldest first (`PushEvidence`); an admin reads every seat's, anyone else only the rows it pushed itself. 404 for no such item |
| `GET /items/{id}/holder` | seats only: the pre-push check (`ashigaru hook pre-push before`), whether this session may push for the item: 200 `{item_id, seat, epoch}` when the seat holds it, open, in its current session, which took it; else the 409 a push row would get (`not-holder`, `stale-session`), so a stale seat's push stops before it leaves. Writes nothing |
| `POST /items/{id}/file` | `desk_file`, retired: always 410 `retired` (admin; 403 for anyone else), and nothing is recorded. A child comes from a split. The body is still read as before (`FileChild`), so an older client sees the refusal rather than a validation error. Proposed children filed before stay, and still expire |
| `POST /items/{id}/split` | admin, `desk_split`: `{children: [{task, size?}, ...]}` (1 to 50). In one transaction the item becomes an outcome (kind `outcome`, `working`), keeping its id and subject, and each child is minted under it, a story in `triage` with its own id, task and size, `parent` the item, in the item's `repo` and `lane`. 201 `{outcome, children}`. 409 `unsplittable` for an item closed, held by a seat, a child itself (one level deep), or with a release lease in flight; takes `If-Match` (412 `version`). See Work trees |
| `GET /triage` | `desk_triage` with no item: the items in `triage`, oldest first |
| `POST /items/{id}/triage` | admin, `desk_triage`: the verdict that moves an item out of triage, `{size?, lane?, task?, done_when?, touches?, hold?, review?, duplicate_of?, fixes?, summary?, approve, reply?}`. `duplicate_of` closes it `wontdo`; `summary` sets `Item.summary`. Else it needs its own task (422 while it has intake's) and a size of 1, 2, 3, 5 or 8 (422 off the scale; 409 `too-big` for 13 or more: split it); `touches` (`release`, `ci`, `image`, `desk`, `host`) or a floor repo raises it to 5. `hold` keeps it in triage, manual, for Scott (`triage-held`); a size of 5 is queued on Prime's verdict (the Desk's own `auto_pass` leaves it waiting on Prime's `approve`, a `prime` `triage-approval` row); a size of 8 stays in triage for Scott (`triage-approval`) until `approve` or `reply`, with `extra.triage.phone` the text Prime sends his phone: `reply` is his one-word answer, `yes` queuing it with `approved_by` Scott and `no` closing it `wontdo` ("Scott said no"), both recording `reply` and `relayed_by` (409 `not-awaiting` for an item not waiting on an approval, 422 for any other word); anything else is queued in its lane (422 with none). `review` (`gatehouse`, `gatehouse+ai`) defaults to gatehouse below 5, gatehouse+ai from 5 and for a dependency bot's PR. `fixes` names a closed item this one fixes (`Item.fixes`): the brief carries its PR and Learned line, the catalogue counts this one's cost against it, and its `reopened-shipped` flag clears. The verdict is kept in `extra.triage`. 409 `not-triage` for an item not in triage; takes `If-Match` |
| `GET /catalogue` | `desk_catalogue`: `envelopes`, per size (XS, S, M, L) the median hours from assigned to review and, once five sized actuals have a cost, the median cost, over Josui's `references` (catalogue.toml) and the sized items done since through a PR (one that reached review with no PR is left out), each with its fixes' hours and cost added; and `escaped`, the items later work fixed, counted by size, repo, seat and `reviewed` (`scott` when he approved it at triage). The stop rule reads the envelopes on every reconcile: an auto item a seat holds past its envelope (floored at half an hour), in the seat's hours less those its PR head had checks running (recorded as `extra.ci_wait`, `[start, end]` pairs), is flagged `over-envelope`; past twice it stays with its seat, marked `woken`, and wakes Prime. An XL's envelope is its points at the catalogue's rate per point; past twice it keeps running, flagged `checkpoint` for Scott, and past three times it is back in triage, held for Scott, and its seat's session ends, once the turn the seat is in ends (the Stop hook's `PATCH /seats/{name}` turning it idle, or the next pass that finds the seat idle), so it can push and report in that turn, which ends at the latest 30 minutes after the grace began or at 350%, whatever the turn is doing, and never while its PR head has checks running; unless a larger size brought it back under first. A triage verdict that queues again an item the stop rule marked records `extra.reapproved` (`usd` spent, `burn` of its envelope, `at`, `by`), and its cost is measured from that spend: a fresh envelope |
| `POST /items/{id}/assign` | admin: `{seat}` names one; `{}` or `{lane}` picks the seat in the lane (default: the item's) free longest and not held by Scott. 409 when the item is closed, still in `triage` or `proposed` (`unready`), or waits on an `after` item not done, or the seat is busy (`busy`), held (`held`), missing (`missing`) or unknown; the pick skips a missing, held, busy or mid-turn seat. 409 `taken` when another seat holds the item, unless `If-Match` names the version the caller read: then the item moves, and if it was `assigned` or `working` the losing seat's session is ended (next epoch, session and lease cleared), so that seat's next request is 409 `stale-session`. No version takes Scott's item while a seat holds it (409 `held`) or an item being wrapped (409 `wrapping`). Takes `If-Match`. A PR another item owns is 422 `second-seat-prohibited`. |
| `POST /items/{id}/wrap` | admin, `wrap` in the CLI and MCP: `{stage: wrapping}` records that `/cc seat` was sent; `{stage: clear-requested}` asks the seat's own `/clear` 5 minutes on, as an auto item's CC-DONE does. `{stage: cleared}` (the default) is 409 until the item is memorized (CC-DONE) or `learned` is sent, and while its seat's turn is active or its seat never reported, unless `force`; then it clears the wrap and closes an open item in `state` (`done`, `wontdo`, `abandoned`), which frees the seat. Forced or not, it is 409 `not-ready` while the item's seat is up and has started no session since it took the item (its epoch is not past the item's): the /clear never landed, so the item stays `wrapping`. `force` passes that only where the seat cannot show it: it is missing, never in a registered session, or holds an item recorded before 5.0, which names no epoch. Closing as `done` or `wontdo` while the item's PR or its own subject is open is 409 `pr-open` as `PATCH` says, unless `force` comes with a non-empty `reason`, which is appended to the `note`. A forced close without the clear ends the seat's session (next epoch, session and lease cleared), so its old context is fenced out (409 `stale-session`) instead of coming back to take new work; takes `If-Match` |
| `POST /items/{id}/claim` | `desk_claim`, seats and Josui Prime: a seat takes a `queued` (never `triage`: 409 `unready`), seatless, `auto` item in the seat's lane whose `after` items are done. Atomic; the loser of a race gets 409. The seat must be free, unheld and have a lane: a seat with no lane claims nothing, and an item with no lane is claimed by no seat (Josui sets its lane or assigns it). Josui Prime's claim holds a `queued` auto item, or one in `triage` unless it waits there on Scott, held or an L for him to approve (409 `held`), itself: `working` on no seat, `extra.claimed` `{by, at}`, its lane `prime` if it had none; Prime's seat keeps its one open item, Scott's manual hold. Any other caller is 403. Takes `If-Match`. A PR another item owns is 422 `second-seat-prohibited`. |
| `GET /items/{id}/events` | the item's history, ledger lines included, oldest first; pages of `limit` (200, at most 1000) after `after` (a seq) |
| `GET /ci/wait` | `desk_wait`: `repo` (owner/name), full `sha` and optional `branch` (default the repo's); the commit's CI result as soon as it is not `pending`, which needs every check that branch requires to have a conclusion (see CI below), else as it stands after `timeout` seconds (default and most 90; 0 reads now). A client waits again on `pending` |
| `GET /work` | `ashigaru work`, the whole check round: `machine`, the rows of `items` waiting on a machine, listed first (a release lease in flight 30 minutes with no release PR claimed and no open one whose title carries its version and `(aN)`; or the item's open PR with a check pending 45 minutes since the forge last changed it that the forge says the default branch requires and is still pending, or, when the forge cannot be read, `result missed` past 6 hours; their `step` reads `machine: ...`, after a red PR, which a failed check makes red beside a hung one); `items`, the check table (id, seat, mode, task, state, wrap, result or blocker, next, `since` the state was entered, `outcome` and its `outcome_label`, `step`: the one next step, `needs_you`, and `waiting_on`, `waiting_since`, `waiting_why`: who it waits on, since when, why, as `GET /status`'s `waiting`) of open items, never outcomes (an auto outcome closes once its stories all have), grouped by outcome: groups holding `needs_you` work first, then by newest, then work serving none; an item's outcome is its parent, else that of the story whose `pr` is its subject (a review), else that of the story it was filed under; with `?all=true` adding done, wontdo, abandoned and cleared ones, at most 1000 (`truncated`); `seats` as `GET /seats`; `summary` (`up`: seats not missing, `seats`, `open` items); `queue` as `GET /queue`; `stranded_prs`, open PRs whose linked items are all closed, Prime's to merge or close, oldest first; and `catch_up`, the issues and PRs intake recorded from the org webhook after a cursor: `new`, first seen, with title, `filed_by` (the author), lane, mode and `held`, and `reopened`, the delivery that took the source from closed to open while the item is closed, each item once. The cursor is an event seq (`after`): the `sweep` mark, or with `?since=` (or a mark that is a time) the event before the first stamped then; with neither, a day back; 422 for a time that is not one. `until` is the last event covered: the last committed when the round began, or the 1000th read when `truncated`. Events are numbered in commit order, so nothing is lost or repeated between rounds. It leaves the mark alone, though like `GET /queue` it abandons proposed children past their expiry |
| `POST /work` | admin: the same round, then the `sweep` mark becomes its `until` (`advanced` is true), so the next round reads on from there. Only forward: when it is already there, or a concurrent round moved it further, it stays and `advanced` is false. `?since=` is 422 here, since a round read from a time could move the mark past events it never read |
| `GET /status` | `ashigaru status` (`desk_status`), the `Board`: `busy` seats (seat, mode, item, `since`, last check-in, whole task, `outcome_label`, and the light and Now line: `health` (`moving`, `ci`, `stalled`, `stuck`, `quiet`; null for blocked work), `heard_at` (the seat's last sign of life on the work), `now` (the newest WORKING or BLOCKED report text or what the seat last said, its first sentence clipped to 140 characters) and `now_at`, unredacted like the task), `free` and `missing` seat names, `summary` (`up`, `seats`, `open`), `needs_you`, only the rows Scott acts on (each carries `escalated`), and `prime`, PRIME IS HANDLING, the rows Prime acts on: `unlinked`, `closed-upstream`, `reopened-shipped`, `over-envelope`, `silent`, `blocked` auto items whose `blocked_on` is not `scott`, and a `triage-approval` row for intake's item for a writer's own PR that names no item or for an M the Desk's own pass triaged; a `prime` row whose `since` is 24 hours old moves to `needs_you` with `escalated: true` and text "Prime hasn't acted since <since>: ...". Of the kinds below, those are Prime's; the rest are Scott's: an open item's `question` (`question`: "<who> asks: <question>", `since` when it was asked; it comes before the item's block, if any, and the Item page's Answer closes it with a note quoting both), Scott's holds on seats silent for a day (`stale`), Scott's blocked manual items and `blocked` ones whose `blocked_on` is `scott` (`blocked`: a seat's, or one no seat holds because it was cleared before the wrap), a writer's PR (not a bot's) that names no item (`unlinked`), and a PR merged in the last two days that named no item (one naming an item that closed first is linked to it, not shown), a writer's or the app's own (a release or a fix, not a dependency bot's), shown as `unlinked` with text "unlinked Prime work: ..." until dismissed, subjects intake holds for approval, parents whose subject closed at the source while a child is open (`closed-upstream`), items shipped in a merged release whose subject reopened at the source (`reopened-shipped`: file a new issue that links to it; it clears once an item `fixes` it), items triage keeps for Scott (`triage-approval`, `triage-held`), work a seat holds past its size's envelope (`over-envelope`), an XL a seat holds past twice its envelope, still running (`checkpoint`: raise its size to approve a new envelope, or requeue it; at three times it goes back to triage), auto work whose seat has been stalled 2 more hours (`stuck`: requeue it, ask Prime, or close it), and `outsider` subjects the sweep listed in the last day without storing them (at most 50); `waiting`, WAITING, which the board leads with: every open item and every open PR whose linked items are all closed, grouped by `owner` (`scott`, `prime`, `seat`, `machine`), the owner with the longest wait first and each group longest first, each row carrying `waiting_on`, `waiting_since` and `waiting_why` (waits.py); and `sweep`, the last run, for the board's last line; and `changes`, the caller's `GET /changes`, read without moving its mark |
| `GET /changes?since=` | `ashigaru changes` (`desk_changes`), the `Changes`: each item an event touched after the caller's own `seen:<identity>` mark (else the last day, or from `since`), written by anyone but the caller (an item whose writes set only `updated_at`, `version` or `extra` is left out), once, last changed first: `new`, the `fields` its writes set, `by` (writers in order), `writes`, `at`, its outcome and `step` (NEXT); `seen_at`, `after`, `until` and `truncated` (at 1000 events) as in the catch-up. It leaves the mark alone |
| `POST /changes` | `ashigaru changes --ack`: the same look, then the caller's seen mark moves to its `until`, only forward; `acked` is false when it was already there. Any identity, each its own mark |
| `GET /sweep` | `ashigaru sweep` (`desk_sweep`), anyone: `configured`, `every` (seconds), `running`, and `last`, the latest run with `trigger`, `started_at`, `finished_at`, `subjects`, `new`, `closed` and `error` |
| `POST /sweep` | admin, `ashigaru sweep --run` (`desk_sweep` with `run`): wakes the timer and returns at once; 409 when the sweep is not configured |
| `GET /subjects/{key}` | a `Subject`: the forge's own state of one issue or PR (`owner/repo#N`, `#` URL-encoded as `%23`): open, closed or merged, head, draft, review, title, labels, source and `source_updated_at`; 404 if no delivery has named it (migration 8) |
| `POST /subjects/{key}/dismiss` | admin, `ashigaru dismiss` (`desk_dismiss`): `{reason}` (required, 422 when empty) drops an open PR that no open item holds from `stranded_prs` and the board's waiting for good (the `dismissed` table, migration 25, which a re-read of the subject leaves alone); answers `{subject_key, reason, by, at}`. 404 when the Desk has no such subject; 409 `held` while an open item holds it. The sweep deletes a subject the forge answers 404 for |
| `GET /check` | `items` of `GET /work` alone, for clients older than 3.5, each with `waiting_on` (`scott`, `prime`, `seat`, `machine`), `waiting_since` and `waiting_why`, all null for a closed item |
| `GET /marks/{name}` | a named watermark (`sweep`: the event `GET /work`'s catch-up starts after; a time is read too): value, updated_at, updated_by; 404 until first set |
| `PUT /marks/{name}` | admin: `{value}` sets it; names are `[a-z][a-z0-9-]*` |
| `GET /queue` | `ashigaru queue`: the newest 1000 `queued` items, each with `waits_on` (every `after` id and its state, `unknown` for no such item), and the newest 1000 `proposed` children; `truncated` is true when either list was cut |
| `GET /seats`, `GET /seats/{name}` | seat state: free/busy, owner, `hold` (`free`, `busy-auto` or `busy-manual`), turn, task, item, since, and the last usage report. `missing` is true for a seat whose lease is not live, with its `epoch` and `lease_until`; the list ends with each seat identity that never checked in, `missing` with a null `updated_at` |
| `PATCH /seats/{name}` | created on first call; a seat sends `turn`, `task`, `waiting_on` (what it last asked before going idle; the `stop` hook sets it, best effort, a new turn or `/clear` clears it, and seat reconcile wipes it with `said` once 24 hours old; migration 7 adds the column) and `said` (at most 500 characters: the lead sentence of its last message, which the Now line shows; the Desk stamps `said_at`, a `/clear` drops it, a new turn keeps it; `turn_ended_at` is stamped when a turn goes idle). Only an admin and the seat itself read `waiting_on`: every other caller gets null from `GET /seats`, `GET /seats/{name}` and `GET /work`, and no `waiting` rows in `GET /status`. `since` is server-set when `status` changes, `turn_started_at` when the turn goes active. The Desk infers Scott's hold (below). Any authenticated request from the identity a seat is named for renews its lease, Josui Prime's CLI calls as much as a worker's hooks. An admin PATCH that would change `status`, `item` or `owner` is 409 `derived`; `lane` stays Josui's |
| `POST /seats/{name}/session` | the seat or an admin: `{session_id, source}` (`startup`, `resume` or `clear`) returns `{epoch, seat}`. `startup` and `clear` take the next epoch and end the previous session (see Seats). `resume` keeps the epoch and the session's work for the seat's current session, however long it was idle, unless the Desk ended it, which is 409 `stale-session`; a seat that never registered a session (epoch 0) adopts the resuming one at epoch 1, its work untouched. `rejoin: true` comes from a new session's `next` hook when its SessionStart request ran out of time: a no-op for the seat's current session, so a retry is safe, and 409 `stale-session` for a session the seat has registered before (that request landed and a newer session followed) |
| `POST /seats/{name}/next?wait=S` | the seat or an admin, for `ashigaru hook next`: when the `autodispatch` mark is `on`, claim the oldest queued auto item in the seat's lane, not being wrapped, whose `after` items are done, as `desk_claim` would, and return `{item, brief}`; an auto item whose light turned `stalled` (30 minutes quiet, seat idle and unheld) is instead answered 200 once per stall with the held item and `brief` "[aN] stalled Nm: if you are waiting in a loop, kill it and check the job's output; report WORKING/DONE/BLOCKED" (recorded as `extra.nudge`, the stall's `heard_at`, with an event of source `nudge`; a seat heard from again starts a new stall, one that stays quiet turns `stuck`); it reaches only a seat whose hook is still polling (the brief: the task, then `done_when`, `ref`, `repo` and `note` when set, then the standing limits a hand brief ends with: no merge, tag, release or deploy, no messaging other seats, the report contract, /cc seat, Gatehouse replies); waits up to `wait` seconds (at most 90) for one, then 204. Claims only while the seat's turn is idle, and never once the client has gone. 204 also while the switch is off, and while the seat is busy only with an item at wrap stage `wrapping` (the /clear that starts the hook comes before `wrap` closes it); 409 when the seat is otherwise busy (`busy`), held (`held`), unseen (`unseen`) or has no lane (`no-lane`), or the epoch is stale. An item handed to a seat that is still `assigned` after 10 minutes (`ACK_AFTER`) goes back to the queue; an item Josui assigned is never handed back. An item the Desk assigned itself (`autoassign`, below) is delivered here too, whatever the `autodispatch` mark says, and is handed back the same way; so is one Josui assigned, within `ACK_AFTER` of the assign (never handed back). For `Josui Prime`, nothing is claimed: the answer is `{item: null, brief}` once anyone but Prime and the Desk has written to an item through the API since the `wake` mark (a seat's report, Scott's note or Ask Prime), naming the items, writers and fields but never their text, or the Desk itself has moved one Prime acts on (an item intake or the web UI created in triage, a PR landed, checks on an item's PR head turned green, the stop rule marked an item past twice its envelope or halted one, a release lease ended, a seat ended a turn on auto work), or a row the board leaves for Prime (PRIME IS HANDLING, or escalated back to NEEDS YOU; never a manual item's or one blocked on Scott: `dispatch.prime_rows`, the same rows `status` shows) has sat unchanged for 20 minutes, each such row reminding Prime at most once per 20 minutes (the `reminded` mark, keyed by item id, else subject), or, with none, once an hour has passed since the last wake while auto work is open or an item has waited on Prime that long, naming each such item; the brief ends with the Prime round. The first ask only sets the mark. Before any of that, an idle, unheld seat wraps its own auto item (source `self-wrap`): one that landed (`landed_at`) and is not being wrapped is answered once with `brief` "[aN] landed: ... Run /cc seat now ..." and moves to `wrapping` (undone for a client that has gone); one whose CC-DONE is already in (Prime's own wrap sent `/cc seat`) moves to `wrapping` with no brief, and one a previous session took is left to Prime's wrap, so the session a `/clear` starts is never woken about it; its CC-DONE moves it to `clear-requested`; 5 minutes after (`CLEAR_GRACE`), until a new session starts, each ask is answered `{item, brief: "", clear: true}` for the hook to type `/clear`, and the new session closes the item. A prompt a person types on the seat meanwhile calls the clear off (back to `wrapping`, with a note, for Prime's wrap). An item closed during the grace still holds the seat for its clear: no claim, assign or Desk assign reaches the seat (409 `busy`, "clearing") until the new session clears it It skips an item working on a PR another item owns (`second-seat-prohibited`). |
| `POST /seats/{name}/usage` | the seat or an admin: `session_id`, `model`, `billing` (max / vertex / openrouter; else the seat's lane's, else what the row had; from a seat key the lane's comes first), `context_used`, `context_window`, `session_tokens`, `cost_usd` (the session's running total; what of it is not yet booked goes to today's spend, held until billing is known). Once the seat has registered a session, a report for another is 409 `stale-session` from anyone and never moves the seat's `session_id`; a seat's own must name in its body the session its header does |
| `POST /seats/{name}/pane?wait=S` | the seat or an admin, for `ashigaru pane`; body `{screen, done: {id, error}}`, both optional. `done` records how the last action went; `screen` is the pane's text, stripped of escapes and clipped to its last 200 lines, held in the Desk's memory only while the seat's page is watched and never written to disk; dropped unwatched or from a Vertex seat. Answers `{action: {id, line}, watch, private}`: the oldest action Scott asked for (taken once; one older than 2 minutes expires, and a line other than `/cc`, `/cc seat` or `/clear` is refused, never handed out), whether his page for the seat is open, and whether the seat is a Vertex one, which never sends its pane. With no action and no watch it waits up to `wait` seconds (at most 90). It renews no lease: the poller runs beside Claude Code, not in it |
| `GET /usage` | `ashigaru usage`: per seat model, context, session tokens and cost, turn and seconds in it; spend by billing source today and this month (UTC) with limits |
| `PUT /billing/{billing}` | admin: `daily_usd`, `monthly_usd` limits |
| `GET /outcomes` | `ashigaru outcomes`: each outcome item with its stories' total, done, blocked and open counts |
| `GET /releases?all=` | `ashigaru release` (`desk_release`), anyone: the release leases in flight, newest first; `all=true` adds the ended ones (the newest 200 in all). Each: `id`, `repo`, `version`, `item`, `started_at`, `started_by`, `ended_at`, `ended_by`, `ended_why` (`merged`, `closed`, `ended`, `dispatch-failed`), `pr`, `children` (the ids it ships), `includes` (`Includes: aX, aY`, null for none), `merged_commit` and `deploy` (a Desk cut's merged commit and deploy ticket) |
| `POST /releases` | admin: `{repo, version, item}` takes the repo's release lease (201), recording the children it ships. 404 for no such item; 409 `release-in-flight` while the repo has one, its detail naming it; 409 `children-open` while the item has an open child; 409 `unready` for an item in `triage` or `proposed`; 409 `closed` for a parent closed with its children. See Release leases |
| `DELETE /releases/{owner}/{name}?merged=` | admin, `ashigaru release <repo> --end [merged]`: end the repo's lease in flight by hand (`ended_why` `ended`, or `merged` with `merged=true`: released, so its item may close done); 404 when it has none |
| `GET`, `POST /identities` | admin; a POST of a retired name brings it back with no keys |
| `DELETE /identities/{name}` | admin: retire it (keys and MCP codes revoked, its seat off the board; 409 while its seat holds open work) |
| `GET /identities/{name}/keys` | admin or the owner; metadata only |
| `POST /identities/{name}/keys` | admin: mint; the token is in this response only |
| `DELETE /identities/{name}/keys/{key_id}` | admin or the owner: revoke, effective on the next request |
| `GET /identities/{name}/mcp` | admin or the owner: the identity's MCP codes, metadata only |
| `POST /identities/{name}/mcp` | admin: a new hosted MCP URL, `https://<host>/mcp/<code>`, in this response only |
| `DELETE /identities/{name}/mcp/{code_id}` | admin or the owner: revoke, effective on the next MCP request |

## Hosted MCP

The service serves MCP (Streamable HTTP, stateless) at `/mcp/<code>`. The code
is `<code_id>_<secret>`, minted like a key and stored the same way, as a
digest compared timing-safe; it names the one identity calling, and nothing
in a tool's arguments does. An unknown, revoked or disabled code is a 404. The
service's logs (uvicorn's access log, and its ASGI scope at TRACE) record
`/mcp/<code>` in its place, the code is gone from the scope before MCP sees the
request, and no path under a code answers with a redirect. A proxy in front must
redact the path the same way.

The tools are the shared command set: each `ashigaru` command but `mcp` and
`hook` is the tool `desk_<command>` with the command's arguments, from
`desk_usage` to `desk_release` (`tests/test_skill.py` fails when they drift).
`desk_wait` takes an `item_id`, polling it until it settles, or a `repo` and
`sha` (the `GET /ci/wait` long-poll), and returns `{"result": ...}`. Each calls the REST route's own
function with the code's identity, so authority is the API's: a refusal comes
back as a tool error carrying the same status and detail.

## Web UI

`/ui` is a page set for Scott's browser, his phone included (`src/ashigaru/desk/ui/`):
Jinja2 templates and one CSS file, no build step and no framework. Only a private vhost, reachable
over the WireGuard network alone and proxying nothing but `/ui`, serves it: the vhost sets `X-Ashigaru-Front` to a secret the Desk holds, `ASHIGARU_UI_FRONT_SECRET`, compared in
constant time. Without the setting, or with the header missing or wrong, every `/ui` path, the CSS and
JS included, answers the same 404 as a path that does not exist, so the public vhost never shows the
pages. The secret opens nothing under `/v1`, `/mcp` or `/webhook/`, and an API key opens nothing here.

The public name also serves `/ui` behind Cloudflare Access. There the front header is not trusted on
its own: with `ASHIGARU_ACCESS_TEAM` (the team domain) and `ASHIGARU_ACCESS_AUD` (the application's
audience tag) set, a `/ui` request whose Host is `ASHIGARU_ACCESS_HOST`, or that carries
`Cf-Access-Jwt-Assertion` at all, needs that header to hold an RS256 token signed by a key in
`https://<team>/cdn-cgi/access/certs` (cached an hour, refetched for an unknown key id at most once a
minute), with that
audience, the team as issuer, and `exp` and `nbf` in date (30 s of skew). Anything else is 403, before
the front header is looked at. The WireGuard name sends no token and is not checked. With all three
settings unset there is no check; with only some set, serve refuses to start.

| Route | |
|---|---|
| `GET /ui` | the Board: NEEDS YOU, then the pipeline as six stations (Intake, Triage, Queued, Working, Review, Shipped Recently (24 Hours)), each card with its seat, a pill and a burn meter (full at twice its size's envelope, the tick at the envelope); shipped work carries the seal |
| `GET /ui/items/{id}` | one item: its phase, burn against its envelope, facts (seat, blocker, PR and its state, source, done-when, NEXT, result) and its last 60 events, a line whose quoted text was clipped opening to the whole of it on a tap; 404 for none |
| `GET /ui/seats` | every seat by host: status, its work, context use, last check-in and session cost; each opens its page |
| `GET /ui/seats/{name}` | one seat: what it holds, its latest `/cc` and `/clear`, their buttons and, to Scott signed in, its pane as the seat last sent it; his read keeps the pane watched for 45 s. A Vertex seat's page shows no pane and is never watched; 404 for an unknown seat |
| `GET /ui/fragment/{page}` | the live part of `board`, `seats`, `item` or `seat` (`?id=` the item or the seat) alone, which the page's script swaps in every 15 s, every 3 s on a seat's page; `X-Desk-Updated` says when its data was read |
| `GET /ui/static/{file}` | `desk.css` and `desk.js`, behind the same front |

Scott's own work stays off the page: a seat he holds, and an item it holds, that is manual or that
sits in the Vertex lane, shows as "Your session" (or "Your item") with its id, state and meter,
never its task, prompt, question, done-when, blocker, PR or the text in its history. The pages
above only read. The writes are phase 2, below. A subject held for Scott's approval is not his
session: its row shows the subject's title and source.

The secret is the vhost's to set and the Desk's to check: a client that sends the header itself
still needs the secret.

### Phase 2: sign-in and actions (#305)

| Route | |
|---|---|
| `GET /ui/signin` | the sign-in form: one field for Scott's own Desk API key |
| `POST /ui/signin` | opens a session for this device, then 303 to `/ui?said=signed-in`. Only the identity Scott with the `admin` role signs in; any other key, a seat's included, is 403 |
| `POST /ui/signout` | ends the session and clears the cookie, then 303 to `/ui?said=signed-out` |
| `POST /ui/items/{id}/{verb}` | one action on one item (below); 404 for an unknown item or verb |
| `POST /ui/seats/{name}/{verb}` | `cc` or `clear` for the seat's pane, queued for its `ashigaru pane` (`POST /seats/{name}/pane`), then 303 to the seat's page. `cc` is `/cc seat` on a seat holding an auto item, else `/cc`. A `clear` that would end an auto item assigned, working, blocked or in review (not one whose wrap asked for it) needs `confirmed` naming that item, else 409. 404 for an unknown seat or any other verb |

The cookie is `__Host-desk-session`: HttpOnly, Secure, SameSite=Strict, path `/`, 30 days. It holds
a random id, never the key. The Desk stores the id's SHA-256 in `ui_sessions` (migration 18) with the
key the browser signed in with, so a copy of the database opens no session. A session ends at
sign-out, at expiry, or when that key is revoked or its identity disabled.

Every POST passes three checks, in order: the front header (else the 404 an unknown path gets),
an `Origin` equal to the `Host` it was sent to (else 403), and a session (else 403, "Sign in to
act"). Sign-in needs the first two. A refusal answers a small HTML page, not the API's JSON.

An action form carries `version`, the item's version when the page was read, which the Desk sends as
`If-Match`; and `back` (`board` or `item`), the page to return to. Each verb calls what the API's
route for it calls, as Scott, so the rules are the route's own:

| Verb | Field | Calls |
|---|---|---|
| `approve` | `lane` (Exedore, Dolza Max or Vertex) | the triage verdict with Scott's approval (`POST /items/{id}/triage`); for a subject intake held for a maintainer, the approval a lane label would give (trusted, in that lane, `auto`) |
| `return` | `note` | an item patch: back to triage with the note, no longer awaiting his approval; 409 if it is not awaiting it |
| `requeue` | | an item patch to `queued`, freeing its seat |
| `reassign` | `seat` | `POST /items/{id}/assign` |
| `wontdo` | | an item patch to `wontdo` |
| `ask` | `note` (at most 2000 characters) | an item patch setting `note`, which Josui's `changes` round lists |
| `release` | `repo`, `release` | a note on the item whose release lease named that version, asking Josui to release it; 409 once the version has a tag or another item holds the lease |

A stale `version` is 409 with "It changed since you loaded it." and a reload link. Any other refusal
keeps its own code and says why. A done action is 303 to the page it came from with `?said=` and
`on=` set, and that page's status line says what happened. A form body over 16 KB is 413.

Each NEEDS YOU row carries the actions its item allows: a subject held for Scott or held by triage,
`approve` and `wontdo`; an item awaiting his approval at triage, `approve` and `return`; a blocked or
over-envelope item, `requeue`, `ask` and `wontdo`. The Item
page offers every action that fits its state, `reassign` among them when a free seat sits in the
item's lane, and `release` on the item whose release lease named a version stranded past the grace. The fragment poll pauses while a form is open. "Ask Prime to release" is offered only on that item: item creation is retired, so the note goes there. Without a session the buttons are a "Sign in to act" link.

## Scott's hold

The Desk infers it from a seat's own reports, so no seat can claim or drop one.
A seat's own `task` is set once a session: a seat that already has one
reporting another is reporting only its turn, and `startup` and `clear` drop
it. A seat holding no item that reports `turn: active` with a `task` (its
session's first typed prompt) becomes busy, `owner: Scott`, holding a new
`manual` item in `working` with that task and the seat's lane, unless an open
`manual` item already names the seat (imported, or left `blocked`): it takes
that one back in whatever state it is. Turns without a
task (an assignment arriving, a background task's result) start nothing. A turn
that starts on Josui's item still `assigned` moves it to `working`; when that
turn carries a task, Scott's first typed prompt, the unstarted item goes back to
the queue and the seat becomes his, with a new `manual` item. A `/clear` (`task: null`) clears the held
item; a wrap or close of it does too; either frees the seat. The hold follows
the held item's mode: `auto` hands it to Josui, `manual` back to Scott.

## Rule approvals

sdlc's `scott-rules` check, run in the PR's repo, asks Scott to approve a change to his rules, bound to the
PR's head commit. `GET /api/rule-approvals/{owner}/{repo}/{pr}?sha=<40 hex, lowercase>` answers
`{"approved": bool, "asked": bool, "declined": bool}` for that head: `asked` is whether he was asked,
`approved` and `declined` his answer. `POST` to the same path with `{"sha": ..., "summary": 1-4000 chars}`
asks him and answers the same shape. It is idempotent per head, so a second ask changes nothing, and an
unanswered ask for an older head of the PR is superseded, so his answer to it approves nothing.

The job sends its GitHub Actions OIDC token (audience
`ashigaru`, issuer `https://token.actions.githubusercontent.com`), checked against GitHub's JWKS; its
`repository` claim must equal `{owner}/{repo}`, case-insensitively, and its `repository_owner` must be the
org in `ASHIGARU_FORGE_ORG_GITHUB`. A token for another repo is 403, a bad or absent one 401, and an OIDC token
to a Desk with no org set 503. A Desk key of any role may `GET`; `POST` with one is 403.

Nothing here approves. The phone pass texts him once per head, with the repo, PR, short sha and summary,
as `r<n>`; only his own "yes" or "no" there moves it (bare when it is his only ask, or "yes r7"). After his
answer the Desk reruns the PR's `scott-rules` check with a token minted for Actions: write alone, so the
App must hold Actions: write; a refused rerun is kept on the approval and logged, not retried. The public
vhost must forward `/api/rule-approvals/`.

## Seats

A seat holds at most one open item (a unique index), and its row's `status`,
`item` and `owner` are recomputed from that item on every item write. Assigning,
claiming, updating or wrapping the item is the only way to change them.

A session registers with `POST /seats/{name}/session` and gets an epoch; the
items it takes record it. `startup` and `clear` take the next epoch and end the
previous session. Josui's item the session held leaves the seat: `blocked` ("...
was cleared before the wrap: its context is gone") when it was `assigned` or
`working`, else its state as it stands; a `wrapping` item stays for `wrap`, and a
`clear-requested` one is closed, even if it closed meanwhile: wrap `cleared`, an open item `done`
(an item made manual keeps Scott's rules). A
manual item of Scott's is wrap-cleared on `clear` and left open and seatless on
`startup`.

A lease is `lease_until`, renewed by any authenticated request from the identity
the seat is named for, whatever it asks (an admin's key too, so Josui Prime's
CLI calls keep it up): `LEASE` (10 minutes) while idle, `LEASE_ACTIVE` (60
minutes) mid-turn. A request from a session the Desk has ended renews nothing,
nor does any request once the Desk has ended the seat's session; a seat's reads
write the renewal at most once a minute. A seat is
`missing` when its lease is not live: never picked or assigned, its session and
work kept. Seat reconcile ends the session of a seat whose lease ran out
`STALE_SEAT` (24 hours) ago (the epoch moves on, and the session id and the
lease clear): Josui's
`assigned` and `working` items go back to `queued` with the note "seat lease
lapsed: its session ended", other `auto` items leave the seat as they stand, and
`wrapping` and `manual` items stay. It counts no silence from before the Desk
came up, so an outage lapses nothing. Migration 12 adds `seats.epoch`,
`seats.lease_until`, `items.epoch` and `subjects.unlinked_at`, drops the seat of
queued and proposed items, keeps on a seat that held several open items the one
its row named (else the newest) and takes the others off it with an event from
source `migration` (Josui's `assigned` or `working` items back to `queued`, any
other `blocked` with the reason, under NEEDS YOU), then recomputes every seat
row.

## Item

States: `proposed`, `triage`, `queued`, `assigned`, `working`, `review`, `done`,
`blocked`, `wontdo`, `abandoned`. Every new intake item starts in `triage`;
nothing assigns or claims it until triage sizes it (`size`, in points) and moves
it to `queued`, which is ready. `cost_usd` is what its seats spent while they
held it (`POST /seats/{name}/usage` books each delta to the item the seat
holds, without an item write, so `version` does not move). Wrap-up is separate, in `wrap`: `wrapping`
when `/cc seat` has been sent, `clear-requested` once an auto item's CC-DONE (or `wrap`) asks the
seat's own `/clear` (`extra.clear_requested`, when), `cleared` once the seat is cleared. Setting a
state stamps `assigned_at`, `queued_at` or `closed_at`; `wrap: cleared` stamps
`cleared_at`. `version` is the seq of the item's last event, `epoch` the session that took it.
Closing an item, clearing it, moving it to another seat, or moving it to
`triage`, `queued` or `proposed` frees the seat that held it. Migration 15 (6.2)
is additive only, so a 6.1 Desk still runs on it: the `item_subjects` link table
(each subject owned by one item, backfilled from `pr`, then `subject_key`),
`items.size`, `items.cost_usd` and `push_evidence`. Migration 16 is additive too,
so the Desk that applied 15 still runs on it: `items.source_closed_at` and the
`releases` table. Migration 18 is additive too: `ui_sessions`, the web UI's sign-ins.
Times are UTC, `YYYY-MM-DDTHH:MM:SSZ`.

**Work trees.** One level deep: an outcome's stories name it as `parent`, and a
split (`POST /items/{id}/split`) makes an item an outcome with new children in
`triage`. A parent closes only once every child has: any write that would close
or clear an item with an open child is 409 `children-open`, from an admin as
from anyone, and an auto outcome no seat holds closes on its own (`all its
stories closed`) once its last child does and it owes no release. A child that
opens again under a closed parent opens the parent (`working`). Settling
respects it (see Settling). A parent's releases hold it too: while one it opened
is in flight, any close is 409 `release-in-flight`; and it closes `done` (409
`unreleased` before) only once every repo it owes has a merged release: each
repo whose last release it opened did not merge, and, for a parent a split made,
each repo a `done` child's PR shipped in. A parent whose work spans repos takes
one release per repo, all carrying its id, so it (and so its RT ticket) closes
only when every one has merged. `wontdo` and `abandoned` stay open to an admin
once nothing is in flight. An item shipped in a merged release (the parent it
carries, or a child it lists) is sealed: any move out of its closed state is 409
`sealed` ("shipped in <repo> <version>; file a new issue that links to it"),
admins included. Its own subject reopening at the source (GitHub or RT, one path)
never queues it again: it shows under NEEDS YOU as `reopened-shipped`, with the
release, while the subject stays open. An item closed with no merged release
(`wontdo`, or `done` with no PR) opens again as before.

**Release leases.** One release in flight per repo: `POST /releases` records a
lease (`repo` unique while `ended_at` is null), refused while the repo has one
or the item has an open child, since a release ships one triaged parent with all
its children. It records those it ships, the parent's `done` children whose work
(their PR, else their repo) is in the lease's repo, as `children`, and
`includes` is the line `Includes: aX, aY` naming them; the dispatcher passes
sdlc the bare ids `aX, aY`, which it writes into the release PR's body: sdlc
takes them as an optional input and never calls the Desk. Taking a lease writes an event on the item (`release`). It ends when the release PR merges or closes: settling a PR
subject in the lease's repo, closed or merged and changed at the source since
the lease began, whose title carries the version (`1.2.3` or `v1.2.3`) and
`(aN)` for the lease's item, and which is linked to that item or is its own
trusted intake item, ends the lease (`ended_why` `merged` or `closed`, `pr` the
subject). A PR the Desk cannot tie to the item that way (first seen already
merged, against an item closed by then) leaves the lease for `DELETE`. Taking a
lease through `POST /releases` does not dispatch the release: that is run by
hand once the lease is held. The Desk's own cut (Release cuts, below) takes the
lease and dispatches through `releases.take`'s `dispatch`, which ends the lease
(`dispatch-failed`) when the forge refuses.

## Webhooks

Each forge posts to `POST /webhook/<forge>` (`/webhook/github`), the only path
Cloudflare and the proxy let in from the internet. That forge's adapter checks
the signature against each of its configured secrets, timing-safe. None
verifies, or the forge has no adapter or no secret: 401, `{"detail":
"unverified delivery"}`, nothing echoed and nothing stored. A verified delivery
the adapter cannot read is 400; one over 2 MiB is 413. The answer is
`{"duplicate", "handled"}` and nothing else. A delivery is remembered for 7
days by a SHA-256 of the forge, the event and the signed body, never by the
delivery id, which the signature does not cover. It is recorded in the
transaction that applies it, so a replay or redelivery changes nothing and a
delivery that failed is applied whole when the forge retries.

Adapters live in `src/ashigaru/desk/forges/`, and nothing outside them names a
forge. GitHub's: `X-Hub-Signature-256`, `X-GitHub-Event`, content type JSON;
subscribe the org webhook to Workflow runs, Check suites, Issues, Pull
requests and Pull request reviews (`pull_request_review`: submitted or dismissed
sets the subject's review to approved, changes_requested or dismissed). Its permission checks call the collaborator permission API with
`ASHIGARU_FORGE_TOKEN_GITHUB`, which needs read access to the repos'
collaborators, metadata (rulesets, branches), checks and commit statuses, issues and pull requests, and the search API, and
nothing more. With `ASHIGARU_FORGE_APP_ID_GITHUB`, `ASHIGARU_FORGE_APP_KEY_GITHUB_FILE` and
`ASHIGARU_FORGE_ORG_GITHUB` set, every read goes instead as the App's installation token for the
org, which covers each repo the App is installed on, new private ones included (a fine-grained PAT
limited to selected repos gets 403 on those). The Desk mints it as sdlc does (an RS256 JWT, then
`POST /app/installations/{id}/access_tokens`), asking for read alone: metadata (collaborator
permissions, rulesets, tags), contents, issues, pull requests, checks and commit statuses, all of
which the App must hold or GitHub refuses to mint. Auto-merge mints a token of its own for each merge,
Contents: write alone, and a rule approval's check rerun one of Actions: write alone (see Rule approvals). The collaborator permission API needs only
metadata, so no organization permission is involved. A token is reused until five minutes before
it expires, and a failed renewal keeps the old one while it lasts. GitHub never calls an app's bot a writer, so
the accounts in `ASHIGARU_FORGE_AUTHORS_GITHUB` (the image sets
`ashigaru-crunchtools-com[bot]`) are trusted as authors of their own issues and
PRs, so listing an account makes its own subjects auto-claimable: a `lane:*`
label on one sets its lane and mode `auto`, as for any writer's. Their lane
labels on anyone else's subject approve nothing. The record issues the sweep
keeps (labeled `ashigaru-inbox`, `ashigaru-releases`, `ashigaru-red` or
`ashigaru-observe`) are
never queued, and one queued before is held on its next delivery. A subject
authored by a bot that is not in that list (Dependabot or Renovate, say) is not
queued when first seen, by webhook or sweep; it used to be held. The sweep queues
a Dependabot or Renovate PR that is still open a day on (see Sweep).

RT's (`forges/rt.py`, RT 6): a scrip on the queue (`deploy/rt-scrip.pl`, installed
as README.md's RT intake says) POSTs each ticket On Create, On Status Change and On
Correspond to `/webhook/rt` as JSON (`event`, `transaction`, `id`, `queue`,
`subject`, `status`, `creator`, `requestors`, `created`, `last_updated`; never the
ticket's text), signed as GitHub signs: `X-RT-Signature-256: sha256=<hex>`, an
HMAC-SHA256 of the body with `ASHIGARU_WEBHOOK_SECRET_RT`. A ticket is an outcome
keyed `RT#N`, its ref `<ASHIGARU_FORGE_LINK_URL_RT>/Ticket/Display.html?id=N` (the
public host people open; the API URL when unset). Only
the queue in `ASHIGARU_FORGE_ORG_RT` (Professional) is taken; a delivery from any
other, or to a Desk with no queue set, is answered and dropped. RT has no write
permission to ask about, so trust is `ASHIGARU_FORGE_AUTHORS_RT` alone: a ticket
whose creator's address (else RT user name) is listed is a writer's, both sides
compared lowercased and without the quotes RT keeps around an address entered
quoted; anyone
else's (RT takes outside mail) is held for Scott, as an outsider's issue is.
Resolved, rejected and deleted are closed and settle the item as a closed issue
does; new, open and stalled are open.

**Writing back** (`writeback.py`) is the one exception to "the Desk only reads a
forge", and only for a forge whose adapter writes (RT; never GitHub), through one
call in the adapter (`PUT /REST/2.0/ticket/N`). An open item whose own ticket is
open and that is trusted (its author writes, or Josui set it `auto`) gets
` (aN)` appended to the ticket's subject, unless the Desk's copy or RT's own has it:
right after the Desk answers the delivery that brought it (never before: the
scrip waits inside RT's own update), else on the next sweep run.
An item the Desk closed `done` (its stories all closed, or its PR merged) whose
ticket is still open is resolved at once, right after the write that closed it commits (a
report, a PATCH, a delivery, or the settling `status` and `work` do), and each sweep run
resolves any still due, the retry. It happens once: the item records
`finished_at_source`, so a ticket someone reopens after that is left alone. Both read the
ticket first, so repeating one writes nothing. A write that fails is logged and is
the run's error, never the delivery's, and the next run tries again. The RT user
behind `ASHIGARU_FORGE_TOKEN_RT` needs SeeQueue, ShowTicket and ModifyTicket on
the queue, and nothing more.

**Seat reconcile.** `serve` runs it at startup and every 5 minutes; it needs no
forge. It ends the session of a seat whose lease ran out (see Seats). A seat turn active longer than `ASHIGARU_TURN_MAX` (3 hours) whose row
has had no write for 10 minutes (the `statusline` hook posts every 30 seconds)
goes `idle` with `turn_reconciled_at` set: its `stop` hook never arrived. A
seat idle for a day with no hold of Scott's loses its `task`, as a `/clear`
would. Any seat's `waiting_on` and `said` older than 24 hours (`WORDS_TTL`, from
`turn_ended_at`, else `said_at`, else `updated_at`) are wiped too. All update the row without moving `updated_at`, so a dead seat still
goes `missing`. It never closes an item: a hold of Scott's on a seat silent for
a day shows under NEEDS YOU as `stale` (migration 10 adds the column). A busy
seat with no write for `ASHIGARU_SILENT_AFTER` (an hour) gets `silent_since`
and shows as `silent`; any write clears it (migration 11).

**Auto-assign.** Each pass then gives, per lane, the oldest ready auto item (oldest queued, not
wrapping, `after` all done) that has been queued 10 minutes to an unheld (never a seat Scott holds),
idle, up seat free that long in the lane, as an `autoassign` assign; the seat's `next` delivers it.
The `autoassign` mark set to `off` stops it; unset, it is on. An auto item whose seat has had no sign
of life for 30 minutes is `stalled`, and for 2 hours more `stuck` (NEEDS YOU).

**Sweep.** With `ASHIGARU_FORGE_TOKEN_GITHUB` (or the App, above) and `ASHIGARU_FORGE_ORG_GITHUB`
set, `serve` runs a sweep at startup, every `ASHIGARU_SWEEP_EVERY` seconds and
on `POST /sweep`. One run covers every forge with a token and an org (RT: a token,
`ASHIGARU_FORGE_URL_RT` and the queue), GitHub first, each re-reading only its own
subjects and searching from its own mark (`sweep-search`, `sweep-search:rt`). RT's
search is REST2's `GET /tickets` with the TicketSQL
`Queue = '<queue>' AND LastUpdated >= '<mark less 10 minutes>Z'`, oldest first,
100 a page, at most 10 pages; its read-back is `GET /ticket/N`. A run re-reads every open item's subject and PR and settles
them as a delivery does; searches the org for subjects updated since the
`sweep-search` mark less 10 minutes (the search index lags), queuing only an
OWNER's, MEMBER's or trusted author's new subject (claimable when the forge says
its author writes to that repo, else held: org membership is not write access;
a PR links to an item only from such a writer) and listing anyone else's in
the run's `outsiders` (shown under NEEDS YOU for a day) without storing it,
except Dependabot's and Renovate's (`dependabot[bot]`, `renovate[bot]`): their PRs are recorded as subjects, re-read every run while
open, and one still open `ASHIGARU_DEPENDABOT_AFTER` seconds after it was
opened is queued, auto on exedore-max, to land or close (Renovate waits a week
after a release and automerges green minor and patch bumps, so one still open is
stuck: red CI, a major, or a conflict);
links a writer's PR as Linking says; once an hour checks the release invariant
(below); then settles everything. The mark moves to the
run's start once the search was read whole, or to the last hit's time when the
forge's cap of 1000 cut it short, but never past a hit it could not judge (its
author's write access unknown), so the next run reads that hit again; a hit
deferred for over a day stops holding it. A run that cannot renew its lease stops at
once, without moving the mark. One
run at a time holds the `sweep-lock` mark as a 60-second lease it renews every
15 seconds, so a run killed mid-way frees it within a minute; a run that finds a
live lease writes a row with `skipped` saying whose, and the timer retries once
it could lapse. A subject it cannot read, or whose author's write access the
forge cannot say, is one error and the run goes on, and its row always finishes. After settling it
closes each outcome whose stories are all closed, then writes back to RT (above); it never writes
to GitHub. Runs are rows of the
`sweeps` table (migration 9).

**Release invariant.** Every version a repo's CHANGELOG heads has a tag. Once an
hour (the `sweep-releases` mark) a run reads each repo the Desk saw a subject or
an item of in the last 30 days (at most 100, the most recent first) back from
the forge: `CHANGELOG.md` on its default branch and every tag. A `## [x.y.z]`
heading with neither `vx.y.z` nor `x.y.z` as a tag is merged but not released;
once it has been so for an hour (the release job tags in minutes) the Desk opens
one auto item in Prime's lane (`prime`, story, size 3 (S), `queued`, `subject_key`
`owner/repo@version`, one per repo@version) whose task names the repo and version,
and the item whose release lease named it when one did. When a later check finds the
tag it closes the item `done` ("tagged"); if a newer version was tagged first, so
this one is no longer one to finish, `done` ("superseded by a tagged release"). What it found
is the `changelog-untagged` mark (`{repo: {version: first seen}}`); a repo the
forge cannot read keeps what it had and is the run's error. Only reads the forge: the fix,
tagging it or cutting the release again, is Prime's.

**Settling.** Each delivery records the subject; one older by `updated_at`
never overwrites, and merged is sticky. It then settles items whose
`subject_key` or `pr` names it, or that owns it in `item_subjects` (a linked
subject acts as a `pr` does). A seatless item nobody has started (`auto`, or
`manual` still `triage`, `queued` or `proposed`) goes `done` ("merged at
<sha12>") when merged, `done` ("closed at the source") for a closed issue or
ticket while none of its stories is open (with one open, it waits and closes with
its last story), or
`wontdo` ("closed unmerged at the source") for a closed-unmerged PR, with
`verified_by` desk. A seat-held item, or a `manual` one Scott has started, is
never closed, only given `landed_at` on merge, and so is Prime's: a seatless item whose `pr` or a
linked PR (a release PR among them) merged, or a `prime`-lane item whose subject merged. Its NEXT reads
"landed: Prime to close", since its `done_when` may have steps left after the merge. An item settling closed (by its events, not by
`verified_by`, which an admin can write) is queued again when its own subject
reopens and nothing else it names is closed or merged. A `pr` link acts only on
merge. A re-cut moves it: an open item whose `pr` closed unmerged while another
PR it owns is open takes the newest such as its `pr` (actor `desk`), whether the
closing or the replacement arrives first. Settling never closes a parent with an
open child: it marks it `source_closed_at` instead, and it stays open under NEEDS
YOU (`closed-upstream`) until its last child closes, when it closes; its own
subject reopening, with nothing else it names closed or merged, clears the mark.
Settling a PR also ends the release lease it carries (Release leases). `GET /work` and `GET /status` run the same pass as a fallback, as they do
proposed expiry; the pass matches only items it will change, so a read with
nothing due takes no write lock.

**CI.** One result per (repo, commit): each check's name and verdict
(`pending`, `success`, `failure`, `cancelled`, `skipped`, `neutral`), and a
status, `pending` while any check is or none has reported, else `failure` when
any check failed or was cancelled, else `success`. A forge conclusion the
adapter does not know counts as `failure`. A newer run of a check (a re-run)
always replaces an older one, which never comes back; within one run the newest
forge time wins, so a late `in_progress` never undoes a `completed`. A commit's
checks are kept 30 days after their last delivery. GitHub: each workflow on each triggering event is a check
(`CI (push)`, `CI (pull_request)`), from `workflow_run`; another App's
`check_suite` completed is a check named for the App (an org webhook gets no
`requested` for those, so they appear once they finish); the Actions App's
suites are left to `workflow_run`.

**Required checks.** A branch requires jobs (`sdlc ci`) where the Desk's
checks are workflows, and a workflow the forge never started sends no delivery
at all. So before a commit is `success` the Desk asks the forge which checks
the target branch requires and what each has reported on the commit: one with
no conclusion yet (never started counts) keeps it `pending` and is named in
`pending`; one that failed makes it `failure`. When the commit is still
`pending` at the end of a wait, the required ones are named too. The result
carries `branch` and `required`; when the forge cannot say (no token, an
error), `unverified` says why and the status is never `success`. GitHub: the
union of `GET /repos/{repo}/rules/branches/{branch}` (repo and org rulesets)
and the branch's classic protection, held 60 seconds; each matched against the
commit's check runs and commit statuses, read fresh, by exact name (`CI / sdlc
ci` is not `sdlc ci`). A check required from an App (the ruleset's
`integration_id`, protection's `app_id`) counts only that App's check runs, as
GitHub's merge gate does; without one, any run or status of that name counts.

**Linking.** A seat's brief says to branch `fix/aN-<short-slug>` (or another
type prefix) and end the PR body with `Ashigaru-Item: aN`. Intake, by webhook
and by sweep alike, links a subject whose author it trusts (a writer, or a
trusted author such as the app's bot) to the first open item it names, in its
own repo or another the author may also write to (the forge is asked; a trusted
author may name any), whether or not that item has a PR already, by the trailer line, else a
head branch `aN-` or `aN/` after one type prefix (`fix/aN-...`) or none, else
`(aN)` in the title or body: the link goes in `item_subjects`, a PR becomes the
item's `pr` when it has none, and no item is inserted. A new link is an event in
the item's history: `{"pr": ...}` when it became the `pr`, else
`{"linked": "<subject>"}`. Linking runs on every
delivery, edits included: a subject with an item of its own that intake made and
nobody has touched (still `triage` or `queued`, seatless, written only by intake
and settling), edited to name another open item, is linked there and its own
item folded in (`abandoned`, its note naming the item, one event with the
delivery's refresh); a touched one is Josui's
to fold. A subject already linked stays where it is. A subject an item owns never
queues one again, and a stranger's never links. A writer's PR (not a bot's) that
names nothing is not queued: the session that wrote it owns it, and
CI is its merge gate (no second seat reviews it). It is recorded as a subject
with `unlinked_at` and listed under NEEDS YOU as `unlinked` until an item names
it (`ashigaru update aN --pr <url>`). Issues and the app's own bot PRs queue
as before.

**One seat per PR.** The Desk refuses any item that would put a second seat on
a PR. An item works on a PR when its `ref`, `subject_key` or `pr` names it (a
URL or `owner/repo#N`, read as `subject_key` is). If that PR is the `pr` of
another item, the first item whose `pr` it is owns it and the Desk answers 422
`second-seat-prohibited`: on create (`POST /items`, and the MCP and CLI create
and assign-with-new-item paths), on assign (a named seat, a lane pick, and the
Desk's own assign), on claim (a seat's and Prime's) and on `PATCH /items/{id}`
when it sets `seat`, `pr`, `ref` or `subject_key`. A seat's `next` never claims
such an item: it skips it and takes the next ready one. The item that owns the
PR is always allowed, so its fix rounds and reassignments go through. The
`gatehouse` and `gatehouse+ai` tiers stay; they only name which CI review runs.

**Auto-merge.** While the `automerge` mark is `on` (any other value, or none,
is off), the Desk merges a seat's PR itself (`automerge.py`): the `pr` of an
open auto item a seat holds, not blocked, open, out of draft, every check the
Desk holds on its head
passed. It reads the PR back and squash-merges it, pinned to that head, only
when the Desk runs as the App, every check the PR's base branch requires passed,
the check carrying Gatehouse's verdict (`sdlc / gate (pull_request_target)` from
GitHub Actions, app 15368) succeeded, it carries no `needs-human` label, no reviewer's
latest review requests changes, its author may write to the repo, and it is
under 150 changed lines (a file with no lines, a rename or a mode change,
counts one) with no file GitHub shows no diff for (a binary one). The item is
read again just before the merge. Anything else is left for Prime, whom the
green PR wakes as before. Each outcome is kept as `extra.automerge` `{sha, at,
merged, why}`, and a merge once recorded is never written over; a head is
judged again once another check lands on it. A webhook delivery wakes it; each
sweep run is the retry. Each merge mints its own token, Contents: write alone,
used once and never kept, so the App must hold Contents: write; a Desk on a
plain token never merges.

**Release cuts.** While the `release-cuts` mark is `on` (any other value, or
none, is off), the Desk cuts each repo's release itself (`cuts.py`), one per
batch. A repo is due when it holds `done` items whose PR merged there and that
no merged release shipped, none of its items is queued, in triage, assigned,
working or in review (its queue has drained), and no release is in flight there; a repo
named in the `release-now` mark (repos separated by spaces or commas, set by
Scott or Prime) skips the wait, and is dropped from it once cut. The batch is
every such item merged (GitHub's own `merged_at`) since the repo's latest
GitHub Release. The version is
the next one `[Unreleased]` calls for (BREAKING or `### Removed` major, minor
below 1.0.0; `### Added`, `### Changed` or `### Deprecated` minor; else patch),
and the default branch is preflighted with `ashigaru release`'s own rules. Then
the Desk takes the lease (`started_by` `desk`), carrying the batch's newest item
and listing the batch as `children`, and dispatches `ci.yml` on the default
branch with `version`, `item` and `includes`; a refused dispatch ends the lease
`dispatch-failed`, and the next cut first looks for its release PR (adopted) or
a workflow run since (waited on) before dispatching again. A repo's cuts stop,
and Prime gets an auto item for it (`owner/repo@version/cut-N`), once its latest
Desk lease ended other than `merged` or `dispatch-failed` (its release PR
closed unmerged, `stalled`, or ended by hand) or its last three dispatches all
failed; `release-now` naming it afterwards lets it cut again. A Desk lease in
flight two hours with no release PR ends `stalled`, unless its PR is open at
the forge, which is adopted. A repo it did not cut is kept in the `release-held` mark,
`{repo: {at, ships, why}}`, and read again after an hour, when its batch
changes, or when `release-now` is set after the hold. Once the bot's release PR
the lease claimed is green on every check the Desk holds, the Desk reads it
back and squash-merges it pinned to its head when it comes from
`ashigaru/release-<version>` in the repo itself (a fork's branch of that name never merges), every check its base branch requires passed, it
carries no `needs-human` label, no reviewer's latest review requests
changes and its author is a bot among the forge's trusted authors
(`ASHIGARU_FORGE_AUTHORS_GITHUB`, the App's own); the line cap of auto-merge does not apply. Each
judgment is kept on the lease (`judged`), and a merge ends the lease `merged` at
once. The lease then records the commit its PR merged as (`merged_commit`),
and, for each repo's newest merged release (within seven days) of a repo the
`deploy-services` mark names (`{"owner/repo": "container"}`,
the container name), files one RT ticket in the `Deploy` queue whose body is
`service:`, `repo:` and `commit:` and nothing else (`deploy`, `RT#N`), after
searching the queue for that subject so a filing whose answer was lost is not
filed twice; the deploy
robot deploys it. Each dispatch mints its own token, Actions: write alone, so
the GitHub App must hold **Actions: write**; a cut checking whether a failed
dispatch went through mints its own Actions: read token for the release
workflow's runs, never the read token, so an App without Actions still reads; the merge needs Contents: write as
auto-merge's does; the ticket is REST2's `POST /REST/2.0/ticket` with the RT
token, which needs **CreateTicket** on the `Deploy` queue. A webhook delivery
or an item closing `done` wakes it; each sweep run is the retry.


**Intake.** An issue or PR becomes an item keyed `owner/repo#N`, lower case as
GitHub's names are case-insensitive (`crunchtools/ashigaru#190`): an issue an
`outcome` in `triage`, a stranger's or the app's bot's PR a `story` in `triage` (a
writer's PR that names no item is listed `unlinked` instead, never queued). Its task is the Desk's own words
(`Triage owner/name#N (from github; read it at the ref)`, `Review ...` for a
PR), never the source's title, which is data under `extra`. An item is
claimable (mode `auto`) only when the forge says its **author** may write to the
repo (GitHub: write, maintain or admin), with a `lane:<lane>` label as its lane,
or once a maintainer approves it: a `labeled` event adding a `lane:<lane>`
label, from a sender who may write. Anything else (an outsider, a bot, a
failed check, a missing token, or a writer editing, reopening or commenting on
an outsider's issue) leaves it held, no lane and mode `manual`, for Josui.
While it is held, a delivery at the head it was held at (`held_head`, for a PR)
asks about the author again, so a check that failed is retried; a writer's push
from `held_head` moves it, and a delivery at any other head, or with none, does
not retry: a maintainer's label is needed. A PR held before heads were recorded
has none, so only a label trusts it. An approval is recorded under `extra` as `approved_by`,
`approved_at`, `approved_lane` and, for a PR, `approved_head`: approval is tied
to that commit. A PR trusted because its author writes is tied to its head the
same way, as `approved_head`, and once withdrawn only an approval restores it. It is withdrawn (held again, `trusted` false, with `held_by`,
`held_at` and `held_for`: `lane removed` or `head moved`) when a writer removes
the approved `lane:` label, or when any delivery, a writer's included, carries a
head other than `approved_head` (a PR approved before heads were recorded has
none, so it is held on its next delivery). The one exception is a writer's push
whose `before` is `approved_head`: that moves `approved_head` to the new head.
A lost or late delivery therefore errs toward holding. An outsider editing the
title or body withdraws nothing: seats read it as data. Deliveries are judged
against the row as it was before the transaction that applies them; if the row
moved in between, the delivery is rolled back and judged again, up to 3 times,
so an approval is not lost. A
writer's lane removal whose permission check fails is lost, since its delivery
is already recorded: Josui holds the item by hand, or the writer re-adds and
removes the label. Approval, retry and
withdrawal set lane and mode only while the item is queued, seatless, and
nobody but intake has set its lane or mode; once Josui has (a manual hold, a
lane), Josui's choice wins and the change is recorded only. `extra` also
records the `author` and whether the item is `trusted`. Later deliveries refresh `ref` and, under
`extra`, the source's `title`, `labels` and `source_state` (open or closed), unless
the delivery is older by `updated_at` than `extra.source_updated_at`;
nothing else changes task, lane, mode, state or seat. A subject first seen
closed is not queued.

## Ledger import

`ashigaru-desk import <ledger.jsonl>` folds Josui's agents ledger in, in one
transaction. A ledger line is a patch, so the newest value of each field wins,
and every line is also kept as an event. A seat stays on one open item: a later line that would seat a second leaves the name in `extra.ledger_seat`. A line already imported (same number,
same hash) is skipped, so a re-run changes nothing and a grown ledger applies
only its new lines. `assigned`, `queued`, `blocker`, `wrapped`, `cleared`,
`closed` and the old `wrapping` state map onto columns; anything else, and any
value outside the Desk's enums, is kept in `extra`.

## Deploy

The service ships two ways, both built on GitHub:

- **Image:** `quay.io/crunchtools/ashigaru` (`Containerfile`, built by ci.yml's `image` job).
  `:main` follows the default branch; `:latest` and `:X.Y.Z` the 3.x release tags.
  It runs as uid 65532 with a read-only root; the SQLite file is on the `/data`
  volume. Its HEALTHCHECK is `ashigaru-desk health`.
- **RPMs:** `ashigaru` (the CLI) and `ashigaru-desk` (the service), for Fedora
  and EL10, attached to each 3.x GitHub release (`.github/workflows/rpm.yml`).
  The RPM Desk has no hosted MCP: fastmcp is the image's `mcp` extra, so there
  `/mcp` is not served and minting an MCP code is a 409.

Settings are flags on `ashigaru-desk serve`, else these environment variables:

| Variable | Means | Default (image) |
|---|---|---|
| `ASHIGARU_DESK_DB` | the SQLite file | none (`/data/desk.db`) |
| `ASHIGARU_BIND` | the address to listen on | `127.0.0.1` (`0.0.0.0`) |
| `ASHIGARU_PORT` | the port | `8080` |
| `ASHIGARU_TRUSTED_PROXIES` | comma-separated addresses or CIDRs of the reverse proxies in front | none |
| `ASHIGARU_WEBHOOK_SECRET_GITHUB` | GitHub's webhook secret; each forge has its own `ASHIGARU_WEBHOOK_SECRET_<FORGE>` | none: its deliveries are refused |
| `ASHIGARU_WEBHOOK_SECRET_GITHUB_FILE` | a file of GitHub's secrets, one per line, all accepted while one rotates | none |
| `ASHIGARU_FORGE_TOKEN_GITHUB` | a GitHub token that can read collaborator permissions, rulesets, branches, checks, commit statuses, issues and pull requests, and use the search API; each forge has its own `ASHIGARU_FORGE_TOKEN_<FORGE>` | none: all intake is held for Josui, and no commit's CI is `success` |
| `ASHIGARU_FORGE_TOKEN_GITHUB_FILE` | a file holding that token | none |
| `ASHIGARU_FORGE_APP_ID_GITHUB` | the Ashigaru App's Client ID (or numeric App ID); with the key file and `ASHIGARU_FORGE_ORG_GITHUB`, every GitHub read goes as the App's installation token and the token above is unused | none: the token above |
| `ASHIGARU_FORGE_APP_KEY_GITHUB_FILE` | a file holding that App's private key (PEM); one that is not an RSA key stops `serve` | none |
| `ASHIGARU_FORGE_AUTHORS_GITHUB` | comma-separated accounts, such as the app's bot, whose own issues and PRs are trusted as a writer's, so a lane label on one makes it auto-claimable; each forge has its own `ASHIGARU_FORGE_AUTHORS_<FORGE>` | none; the image sets `ashigaru-crunchtools-com[bot]` |
| `ASHIGARU_FORGE_ORG_GITHUB` | the GitHub org the sweep searches; the sweep runs only with this and the token. It also gates rule-approval OIDC tokens (see Rule approvals) | none: no sweep, and rule approvals answer 503 to an OIDC token |
| `ASHIGARU_WEBHOOK_SECRET_RT` | the RT scrip's signing secret (the same bytes as the scrip's secret file) | none: RT's deliveries are refused |
| `ASHIGARU_WEBHOOK_SECRET_RT_FILE` | a file of RT's secrets, one per line | none |
| `ASHIGARU_FORGE_URL_RT` | RT's web root as the Desk reaches it, such as `http://10.89.20.2` when the public host sits behind an access gate: REST2 at `/REST/2.0`, and ticket links unless the next is set | none: no RT reads or writes |
| `ASHIGARU_FORGE_LINK_URL_RT` | RT's web root people open, such as `https://rt.fatherlinux.com`: ticket links | `ASHIGARU_FORGE_URL_RT` |
| `ASHIGARU_FORGE_ORG_RT` | the one RT queue the Desk takes and sweeps (`Professional`) | none: RT deliveries are dropped and RT is not swept |
| `ASHIGARU_FORGE_TOKEN_RT` | an RT auth token (RT::Authen::Token) for a user with SeeQueue, ShowTicket and ModifyTicket on that queue | none: RT is not swept or written |
| `ASHIGARU_FORGE_TOKEN_RT_FILE` | a file holding that token | none |
| `ASHIGARU_FORGE_AUTHORS_RT` | comma-separated addresses (or RT user names) whose tickets are a writer's: Scott's and Josui's; matched without case or surrounding quotes | none: every ticket is held |
| `ASHIGARU_MATRIX_HOMESERVER` | the Matrix homeserver whose room Josui's RCS bridge carries to Scott's phone; with the next three, the Desk sends an L's approval ask (`extra.triage.phone`) there itself and applies his one-word answer as triage's `reply`. It must be `https`, or `http` to a loopback or private address such as the bridge's local homeserver on its podman network (anything else stops `serve`); a redirect is refused, so the token never leaves for another host | none: Prime relays the ask and the answer |
| `ASHIGARU_MATRIX_ROOM` | that room's ID | none |
| `ASHIGARU_MATRIX_TOKEN_FILE` | a file holding the Desk bot's access token, kept in OpenBao and mounted as a podman secret; one that cannot be read stops `serve` | none |
| `ASHIGARU_MATRIX_SCOTT` | Scott's ID in the room, the bridge's stand-in for his number: only his messages are answers | none |
| `ASHIGARU_SWEEP_EVERY` | seconds between sweeps | `3600` |
| `ASHIGARU_DEPENDABOT_AFTER` | seconds a Dependabot or Renovate PR may stay open before the sweep queues it for an exedore-max seat to land or close | `86400` |
| `ASHIGARU_TURN_MAX` | seconds a seat turn may stay active, with no write to its row for 10 minutes, before seat reconcile ends it | `10800` |
| `ASHIGARU_SILENT_AFTER` | seconds a busy seat may go without a write before seat reconcile flags it silent | `900` |
| `ASHIGARU_WEBHOOK_SECRET` | GitHub's secret under the bare name the first deploy used; added to `_GITHUB` | none |
| `ASHIGARU_WEBHOOK_SECRET_FILE` | the same, as a file | none |

A webhook secret is read from the environment or its file at start, never from
the database, a flag or a log; mount the file as a podman secret.

Behind Cloudflare and Gloval's proxy, set `ASHIGARU_TRUSTED_PROXIES` to the
address the proxy connects from. The client address and scheme then come from
`X-Forwarded-For` and `X-Forwarded-Proto`, but only on requests from those
addresses; a client that connects directly cannot forge either.

First key, on the host:
`podman exec ashigaru ashigaru-desk mint-key "Josui Prime" --role admin --db /data/desk.db --out /data/josui.key`,
then move the key file off the volume into the client's secret store.
