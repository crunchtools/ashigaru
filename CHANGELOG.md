# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and this project adheres to
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [7.9.1] - 2026-12-25

### Fixed

- A question typed to Josui Prime at its own seat no longer opens a manual Desk item; typed prompts on worker seats still do.

## [7.9.0] - 2026-12-25

### Changed

- Every card on the board, in every station and under Needs you and Needs Prime, is now one fixed width and height with the same fields: the title cut to two lines, who holds it (or a dash), one status tag and its number. Why a row waits, its source, the Now line and the buttons that answer it are on the page the card opens.

### Fixed

- A ticket nobody split into smaller tasks and no worker holds, such as one Prime keeps blocked, now shows in its stage column on the board and in the check table like any other task, instead of only as a NEEDS row.
- Your own manual sessions on a seat now show as cards in Working on the board, instead of vanishing from it. The Desk's core rules are written down in one spec, each tied to the test that enforces it.
- The Desk now refuses a work item jumping between states out of order, such as straight from the queue to done; Prime can still force one with a written reason, which is kept on the item. A finished outcome nobody split into smaller tasks now shows in Shipped like any finished task.

## [7.8.20] - 2026-12-24

### Fixed

- Pull requests from our own self-hosted Renovate app are now treated as dependency updates: the Desk queues each one for a worker as soon as it sees it, instead of listing it under NEEDS YOU as a stranger's work, and the ones earlier runs listed that way are picked up and cleared.

## [7.8.19] - 2026-12-21

### Fixed

- The Desk container no longer creeps up in memory over days of uptime: it now tells the C allocator to keep two memory pools instead of one per worker thread, which on a production-sized load test held memory at about 200 MiB where it used to climb past 330 MiB.

## [7.8.18] - 2026-12-20

### Fixed

- CI now runs the sdlc 0.35.2 bootstrap image, which carries the fix for a lagging Hummingbird base image; the release build could not pass on the older pin.

## [7.8.17] - 2026-12-20

### Fixed

- The Desk no longer hands Dolza Max work to an Exedore seat, by its own assign, a seat asking for work, or a claim by id. Lending between the Max lanes is one-way: a free Dolza Max seat may still take Exedore Max work that has waited 20 minutes.

## [7.8.16] - 2026-12-19

### Fixed

- A pull request whose CI went green just after the Desk checked it, while another wake moved Prime on, now still wakes Prime with "CI green" once its required checks pass, instead of waiting for the hourly round.

## [7.8.15] - 2026-12-19

### Fixed

- Prime's hourly round no longer fires when the only open automatic work is blocked on Scott or parked until a later check date; it fires again once that date passes.

## [7.8.14] - 2026-12-19

### Fixed

- Josui Prime is woken as soon as a release pull request passes its required checks, instead of waiting for the hourly round.

## [7.8.13] - 2026-12-18

### Fixed

- The Desk now tells Josui Prime that CI is green on a pull request only once every check the branch requires has passed, not as soon as the checks that happened to report did.

## [7.8.12] - 2026-12-18

### Fixed

- An item Prime has parked until a later date no longer wakes Prime before that date, whether it is blocked on Prime or queued in Prime's lane; once the date passes it wakes Prime once.

## [7.8.11] - 2026-12-18

### Changed

- The Python 3.15 and Perl test images now start from our own mirrored copy of Fedora 45 instead of the public Fedora registry, so CI no longer stalls when that registry is down.
- Release RPMs for Fedora 43 and 45 now build on our own mirrored, fixed copies of Fedora, the same ones the pull-request checks use, instead of the public Fedora registry, so a release no longer breaks when that registry is down or moves its images.
- Release RPMs for CentOS Stream 10 now build on our own mirrored, fixed copy of CentOS, like Fedora 43 and 45, and every release build now takes its build images from the same place the pull-request checks do, so the two cannot drift and the automatic dependency updates keep both current. A release can also be test-built by hand without publishing anything to it.

## [7.8.10] - 2026-12-18

### Fixed

- The Desk no longer closes a blocked item on its own when the pull request or issue behind it merges or closes; a blocked item now waits for whoever is unblocking it.

## [7.8.9] - 2026-12-18

### Added

- Every release now publishes a SHA256SUMS file next to its RPMs and opens the pull request that moves the seat image (crunchtools/claude) to the new version, with its checksum and boot-check pins, so seats no longer wait for a hand-made bump.

### Changed

- The pull-request RPM builds take their Fedora 43, Fedora 45 and CentOS Stream 10 build roots from the crunchtools mirror on quay.io, by the same digests, so an upstream retag that drops an old digest no longer breaks them.

### Fixed

- Blocking an item that is already blocked now drops a stale "landed" mark too, so the board stops asking for a wrap of a seat that is still on it.
- A blocked item whose pull request has merged now stays blocked without being marked landed, so the board no longer asks for a wrap of work that is stuck.

## [7.8.8] - 2026-12-18

### Added

- A test now proves that when Prime marks an item as blocked on Scott from the command line, it shows up in Scott's section of both the status view and the board.

### Fixed

- The Ansible boundary tests skip in a test container without Ansible instead of failing, and still run wherever Ansible is installed.
- A queued item now waits until every item it comes after is done. Before, a predecessor whose pull request had merged counted as finished even if it was still blocked or being wrapped up, so work could start on top of it too early.

## [7.8.7] - 2026-12-18

### Fixed

- A reconcile test no longer fails at random when the clock ticks over a second mid-test.
- An outcome a seat holds whole now shows everywhere work does: the status board, the work round, the open count, the longest waits and the machine marks, not just the web board.

## [7.8.6] - 2026-12-18

### Fixed

- The board no longer loses work handed to a seat whole, as an RT ticket is: it gets its Working (or Finished) card. A manual item blocked on Scott is under Needs you again, even when his own seat holds it.

## [7.8.5] - 2026-12-18

### Fixed

- Prime is now reminded of everything the board shows as waiting on Prime, including unlinked pull requests and unlinked Prime work, once it has sat unchanged for 20 minutes and again every 20 minutes after; before, those rows could sit for hours without ever waking Prime.

## [7.8.4] - 2026-12-12

### Fixed

- A worker that Prime has just wrapped up and cleared is no longer woken in its fresh session about the job it finished. When Prime wraps a finished job itself, the Desk no longer sends the worker a second wrap-up request, which used to arrive after the clear and fail.

## [7.8.3] - 2026-12-12

### Fixed

- A merged pull request that names finished work, such as the release pull request sdlc opens for an item whose own pull request already landed, now counts as that item's work instead of raising an "A PR names no item" card for Prime.
- The Desk no longer raises "A seat went silent" or a stale-hold card for Josui Prime's own conversation with Scott, which sits idle between his messages by design. Every worker seat keeps its silence alarm.
- The Desk no longer files a "release has no tag" item for a version whose release is still in flight: it waits while the release is leased, and for three hours after its release PR merges while the landing run builds and tags it, and files only once the release has stalled.

## [7.8.2] - 2026-12-07

### Fixed

- The Desk no longer marks a seat's work as landed because an earlier pull request for it merged while the item's current pull request is still open; it lands when its own pull request merges.

## [7.8.1] - 2026-12-07

### Fixed

- An item sent back to open work (queued, assigned, working or blocked) no longer keeps an old "landed" mark, so the board stops asking to wrap a seat that is working it; Prime can also clear the mark by hand with `ashigaru update --clear landed_at`.

## [7.8.0] - 2026-12-07

### Changed

- The Desk keeps the board in step with the work by rule. Work Prime holds, or that has no seat, is no longer closed on its own when a linked pull request or release merges: it is marked landed and reads "landed: Prime to close" until Prime closes it. Closing or wrapping an item as done or won't-do is refused while its pull request, or the issue or pull request it came from, is still open, unless forced with a reason (an RT ticket the Desk resolves itself is still closed by closing its item done). A pull request or release merged with no open item on the board now shows under Needs Prime as unlinked Prime work.

## [7.7.1] - 2026-12-06

### Fixed

- On the web board, work Prime holds itself on no seat now names Josui Prime on its Working card and carries a Prime pill, instead of looking idle while Needs Prime leaves it out. The release check reads a repository GitHub answers "not found" for (deleted, or out of reach) as one with no releases, so it no longer shows as the sweep's error on every run.
- The Desk installs as an app again from the public address: the page asks the browser to send the Cloudflare Access sign-in with its manifest request, which Chrome otherwise fetches without cookies and Access turns away.

## [7.7.0] - 2026-12-06

### Security

- The Desk now checks the Cloudflare Access login token itself on every web board request that comes in over the public address, and refuses one with a missing, expired, forged or wrong-application token, instead of trusting a header that anyone fronting the server through their own Cloudflare account could send. The WireGuard address works as before, and with the new settings left unset nothing changes.

## [7.6.1] - 2026-12-06

### Fixed

- The Desk board lists every item and PR once: the release PR of a release in flight no longer shows under Needs Prime as an open PR whose items closed, and an item a Working or Finished card already shows (past its estimate, say) is not listed again under Needs Prime, on the web board or in `ashigaru status`, so the Needs Prime count is only what needs Prime.

## [7.6.0] - 2026-12-06

### Changed

- Every seat brief and the coding prompt now tell the worker to put its release note in `changelog.d/<item>.md` in every repo, not only one that already has a changelog.d, and never edit CHANGELOG.md, so a pull request cut before a release can no longer land its entry under the version that shipped (a2413, Scott 2026-12-05).

### Added

- `ashigaru release` and the Desk's own cut accept sdlc's changelog fragments (a2409). A repo that moved to `changelog.d/<slug>.md` files, with nothing under `## [Unreleased]`, was refused "nothing under `## [Unreleased]`" before a lease was taken; now a fragment counts, its section moves the version as an Unreleased heading does, and a fragment sdlc's `check` would refuse is refused first in sdlc's own words: a stray file, a symlink, a first line naming no section, an empty entry or one holding a heading, or a fragment left on a hand-made release branch. A repo without `changelog.d` is judged as before. Seat briefs and the code agent's prompt now say to add a fragment instead of editing CHANGELOG.md in such a repo.

## [7.5.4] - 2026-12-05

### Fixed

- A push made while the Desk does not answer is still recorded before the seat's DONE (a2407). The pre-push hook's `after` stage warned "pushing anyway" and dropped the pass row, so the next DONE was refused 409 unproven. Now it asks again twice, after one and three seconds, and if the Desk is still silent (or answers 5xx) queues the row in `$XDG_STATE_HOME/ashigaru/pushes.jsonl`; the hook's next run and every `ashigaru` command send the queue first, for the same Desk and session only, so the row lands before the DONE that needs it.

- The board counts each item once (a2411). An item past its size envelope is both a Desk ask and a wait on Prime, and the web board's Needs Prime added the two lists, so it said six things waited on Prime when three items did; `ashigaru status` listed the same items under WAITING ON PRIME and again under PRIME IS HANDLING. A wait whose item a NEEDS row already lists is dropped on the web board, and a NEEDS row whose item a WAITING group already counts is dropped from `status`.

## [7.5.3] - 2026-12-05

### Fixed

- A seat cleared while its last item's release is in flight starts its new session (a2406). The `/clear` closes the item its CC-DONE asked it for, and the Desk refuses to close an item before its release merges, so that refusal rolled back the whole SessionStart: the seat kept its old session, and the next item Prime assigned it got 409 stale-session on every report and pre-push until a second `/clear` after the release. Now an item the `/clear` may not close yet leaves the seat open, with a note saying why, and settling closes it done once its release merges; the new session starts either way. The same holds for Scott's item and for a release owed or a child still open.

## [7.5.2] - 2026-12-05

### Fixed

- An item reopened after its seat was cleared counts as open again (a2405). Reopening kept the `cleared` wrap, and every open-item query reads a cleared item as closed, so an item reopened as blocked on Scott was missing from WAITING ON SCOTT and NEEDS YOU, and its open PR was listed as "open PR, its items closed". `update_item` now drops a cleared wrap, and the seat the `/clear` emptied unless the patch names one, when a patch moves the item to an open state; a migration repairs the items already reopened that way.

### Changed

- The board says what each kind of waiting means (a2405): the WAITING ON SCOTT and WAITING ON PRIME headings add "Scott has to act" and "Prime has to act", the web board's Needs Prime panel says "Prime has to act", and the queue reads "waiting for a free seat" (`QUEUED, WAITING FOR A FREE SEAT` in `ashigaru queue` and the `work --all` round, the "Waiting for a free seat" station on the web board).

## [7.5.1] - 2026-12-05

### Fixed

- A seat's pane is readable on a phone (a2389). The item sheet's grid had no column template, and a grid item's `min-width` is `auto`, so the column grew to the pane's longest line: the page scrolled sideways, the pane's own scroll never engaged, and its text was cut off at both edges. `.panel` now has one `minmax(0, 1fr)` column, so a long line scrolls inside the pane (still `white-space: pre`) and nothing else scrolls sideways.

## [7.5.0] - 2026-12-05

### Changed

- Scott's own sessions never show under NEEDS YOU or Waiting on Scott (a2382). An idle manual seat whose last words ended in a question mark was listed as `waiting`, aged from the seat's last lease check-in, so a session idle for hours read two minutes old. It now waits on no one; the `waiting` NEEDS YOU kind is gone. A manual item that is blocked, or carries a `question`, shows as before.
- A seat's last words (`waiting_on`, `said`) are transient for every seat (a2382): besides a new turn or `/clear`, seat reconcile wipes them 24 hours (`WORDS_TTL`) after the seat's turn ended, else after they were said, else after its last write.

### Fixed

- A Desk release cut that ships more than one item no longer has its release PR refused (a2365). The cut dispatched `includes` as `Includes: aX, aY`, but sdlc accepts only bare item ids and refused the PR ("includes are not all aN"); it now sends `aX, aY`. The API's `includes` field still reads `Includes: aX, aY`.
- The sweep test of a permission check cut short no longer fails about one run in a hundred (a2327; it failed the 7.4.0 release check). It expected two unlinked PRs flagged by consecutive runs in key order, which holds only when both runs fall in the same second (`store.now()` reads to the second); otherwise the list's oldest-first order puts the first run's PR first. The test now pins each run's clock and asserts that oldest-first order. The code was right.
- Worker seats get `/dev/net/tun` (a2353), so nested podman can run pasta and give its containers a private network namespace. Without it the seat image falls back to `netns=host`, where a nested `podman run -p` is ignored and a nested listener binds every address of the seat's own netns. The claude image's entrypoint (crunchtools/claude#151) turns on `netns="private"` only when the device exists. Prime seats run no nested podman and get no devices.

## [7.4.0] - 2026-12-04

### Changed

- The seal on shipped work is green, not cinnabar red (a2325, Scott 2026-12-04: the red made done items look broken).
- A seat's fence reaches only its gateway (a2171): ssh moves onto the Trentina gateway's ssh egress (`CONNECT host:port` to `SEAT_GATEWAY:8021`, under a per-profile grant with host-key pins), so the fence's ssh set and rule are gone from `seat-fence-load`, `SEAT_SSH_MAX` and `SEAT_SSH_VERTEX` from `seat-fence.conf`, and `seat_fence_ssh` from the inventory, the example and the VM test inventory. `seat_host` now fails while a host still defines `seat_fence_ssh`. `seat_boundary_violations` keeps only the check that `seat_access_targets` names no desktop. Scott's matrix (2026-12-02), now the gateway grants' and `seat-ssh`'s to enforce: every seat reaches gloval and exedore as root; Dolza and breetai seats also reach dolza and breetai; Exedore seats never reach a desktop. This also closes a2167 (the GitLab NLB addresses in the fence ssh lists went with the lists) and a2137 (a Dolza Max seat hopping to breetai through `smccarty@dolza` no longer defeats a rule, since that matrix grants it breetai directly and the direct fence path is gone). Merge only after Josui Prime has proven the gateway ssh path for each seat class, and drop `seat_fence_ssh` from the live inventories in the same change.

## [7.3.1] - 2026-12-04

### Added

- Every seat on the Seats tab opens its own page, where Scott can send it `/cc` or `/clear` and, signed in, on any seat but a Vertex one, watch its terminal live (a2316). The Desk still reaches no seat: each seat container's new `ashigaru pane` asks the Desk for his presses, types them into its own pane, and while his page is open sends a snapshot of the pane every few seconds. Only `/cc`, `/cc seat` and `/clear` are ever typed, never free text. `/cc` on a seat Prime runs is the `/cc seat` wrap, on Scott's own session plain `/cc`; a `/clear` that would end Prime's item mid-flight asks him to confirm, naming it; a press the seat does not take within two minutes expires. Each press is kept on the seat's page and is an event on the item the seat holds. The Desk holds pane text in memory only, while the page is open, and never writes it to disk. A Vertex seat never sends its pane, and the Desk drops anything one does. POST /v1/seats/{name}/pane is the seat's side, and renews no lease.

### Changed

- The board no longer has a "Your sessions" strip (a2317, Scott 2026-12-04: "I don't like it"). Scott's own sessions stay off the board; the Seats tab is where he finds them.

### Fixed

- Seats on a Worker host without a Prime now get josui-skills merges (a2191). Every Worker seat mounts the host's skills checkout read-only and only relinks it, and nothing on the host wrote it, so breetai's seats ran whatever was cloned there once (its `/cc` had no seat mode). The host var `seat_skills_sync: true` makes host.yml install a user oneshot, started by every seat before it runs, that runs the seat image's own `claude-skills-sync` against the checkout in a memory-, CPU- and pid-limited container, fetching from `seat_skills_url` directly; it is off by default so Dolza, whose Josui Prime keeps the checkout, is unchanged.

## [7.3.0] - 2026-12-04

### Changed

- Scott's own sessions stop crowding the board (a2307). A manual item on a Max seat now shows his first prompt as its title, on its card and its Item page; only Vertex (Red Hat) work keeps the private "Manual session" label. His sessions leave the Working station for one compact Your sessions strip above the pipeline (seat, title, idle or active), and the only action a session offers is Won't do.
- The board's top is two blocks with the same heading size (a2309): Needs you, open, and Needs Prime, folded by default. The Waiting on Scott/Prime/a seat/a machine blocks are gone: Scott's waits list under Needs you, Prime's and every open PR whose items closed under Needs Prime, and a wait on a seat or a machine is what the Working column already shows. Prime's own seat session no longer counts as a wait.
- `ashigaru dismiss owner/repo#N --reason "..."` (and the `desk_dismiss` MCP tool) drops an open PR that no open item holds from Needs Prime, for good (a2309). The sweep now also reads back every such stray PR, and forgets any subject the forge answers 404 for instead of reporting it as an error every run.
- A job can no longer be closed (done or won't do) or wrapped while its pull request is still open (a2309): the Desk answers 409 `pr-open` unless the close is forced with a reason, which is kept in the item's note. Covers the API, `ashigaru update`/`wrap --force --reason` and the MCP tools. Closing jobs under open PRs is what left 16 stray PRs waiting on Prime.

## [7.2.2] - 2026-12-03

### Fixed

- Waiting on Scott lists only what waits on him (a2299): a question, a block on him, a held approval, an L for his phone. Every idle seat reports its last words, so each of his own manual sessions at rest showed there as "Manual session". An idle manual session now waits on nobody and leaves the board's WAITING (it still shows in Working and on the Seats page), unless its item carries a question or its last words end in a question mark. NEEDS YOU applies the same rule, so a held seat at rest no longer shows there as "A seat asked you a question".

## [7.2.1] - 2026-12-03

### Fixed

- The Desk reads again with a GitHub App that does not hold Actions (a2294). 7.2.0 asked for Actions: read on the Desk's read token, so GitHub refused to mint it (422) and every sweep read failed. The read token holds no Actions now; a release cut that checks whether a failed dispatch went through mints its own token for Actions: read alone, so an App without it fails that cut alone.

### Changed

- The Desk no longer opens a "Review <PR>" item for a PR a person who writes to the repo opens without naming an item (a2286, Scott 2026-11-28: no second seat on a PR, CI is the merge gate). Intake records it unlinked, whatever the seats are doing, and it is listed as `unlinked` until an item names it (`update aN --pr`). Issues queue as before, the App bot's own PRs (its fixes, and a release PR with no lease in flight) still queue `auto` as work for a seat to land, a stranger's PR is still held for approval, and dependency bots' PRs are unchanged.

## [7.2.0] - 2026-12-03

### Added

- The Desk cuts releases itself, one per repo per batch (a2241, Scott 2026-12-03). With the `release-cuts` mark `on`, once a repo's queue has drained (none of its items queued, in triage, assigned or working) and it holds merged work no release shipped, the Desk rolls every item merged since the repo's latest release into one release: it picks the version `[Unreleased]` calls for, runs `ashigaru release`'s preflight against the default branch, takes the lease listing the batch, and dispatches `ci.yml` with `version`, `item` and `includes`. When the App's bot's release PR (a trusted author by `ASHIGARU_FORGE_AUTHORS_GITHUB`) is green and from `ashigaru/release-<version>` in the repo itself, with every required check passed and nobody flagging it, the Desk merges it, records the commit it merged as, and files one RT ticket in the `Deploy` queue (`service:`, `repo:`, `commit:`) for repos the `deploy-services` mark maps to a container; the deploy robot still deploys. A release PR closed unmerged, a lease two hours with no PR (`stalled`), or three failed dispatches in a row stop that repo's cuts and give Prime an item, until `release-now` names it again; a dispatch that seemed to fail is checked for its PR or run before being sent again. An item in review holds the cut too; the batch is read by GitHub's own merge time; only each repo's newest merged release gets a deploy ticket, and the Deploy queue is searched before filing so a lost answer is never filed twice. `release-now` (a repo list) skips the wait; `release-held` says why a repo was not cut. The GitHub App must hold Actions: write (each dispatch mints its own token with that alone) and Actions: read (the read token sees the release workflow's runs) and Contents: write; the Desk's RT token needs CreateTicket on `Deploy` (REST2 `POST /ticket`).
- Scott approves a change to his rules from his phone, bound to the PR head (a2267, Scott 2026-12-03). sdlc's `scott-rules` check asks the Desk at `GET /api/rule-approvals/{owner}/{repo}/{pr}?sha=` (it returns `approved`, `asked` and `declined`) and `POST`s the same path with `sha` and `summary`, authenticated by the job's GitHub Actions OIDC token (audience `ashigaru`), checked against GitHub's JWKS, whose `repository` must be that repo, in the org in `ASHIGARU_FORGE_ORG_GITHUB`; a Desk API key reads, never asks. The phone pass (a2246) texts him once per head, with the repo, PR, short sha and summary, id `r<n>`; only his own "yes" or "no" there (bare when it is the only ask, or "yes r7") approves or declines it, and no API, CLI, MCP or seat route can. A new head is a new ask, and an unanswered older one is superseded. After his answer the Desk reruns the PR's `scott-rules` check (the Actions job behind it) with a token minted for Actions: write alone, so the GitHub App must hold Actions: write; a refused rerun is kept on the approval and logged, not retried. Migration 23 adds the `rule_approvals` table. The public vhost must forward `/api/rule-approvals/`.
- The Desk merges a seat's small, clean PR itself (a2239, Scott 2026-12-03). With the `automerge` mark `on`, once a seat's PR is green on every check the Desk holds and its base branch requires, the check carrying Gatehouse's verdict (GitHub Actions' run of `sdlc / gate (pull_request_target)`, the one the org's sdlc fleet CI ruleset requires; a2258) succeeded, nobody labelled it `needs-human`, no reviewer's latest review requests changes, its item is not blocked, its author may write to the repo, and it is under 150 changed lines with no binary file (a rename or mode change counts a line), the Desk squash-merges it pinned to that head. Anything else still wakes Prime, with the reason on the item as `extra.automerge.why`; a recorded merge is never written over. Off unless the mark says `on`. Each merge goes with a token minted for that merge alone, Contents: write and nothing else, so the GitHub App must hold Contents: write; a Desk on a plain token never merges, and its read token stays read-only.
- A seat wraps its own landed work, so Prime no longer has to log in to a seat's terminal to finish it (a2233). When an auto item's PR lands while its seat sits idle, the seat's `next` hands it a `/cc seat` brief and marks the item `wrapping`; the seat's CC-DONE moves it to the new wrap stage `clear-requested`; five minutes later `next` answers `clear`, and the hook runs `claude-supervisor clear`, which types `/clear` into the seat's own session when it is safe; the new session closes the item `done` and frees the seat. NEXT reads `landed: wrapping` meanwhile, and `wrap --stage clear-requested` asks the same clear by hand. A person typing on the seat during the five minutes calls the clear off; an item closed meanwhile still holds the seat until its clear; and a refused or lost `/clear` is typed again on the next ask.
- The Desk asks Scott about an L itself and takes his answer back (a2246, follow-up to a2237). With `ASHIGARU_MATRIX_HOMESERVER`, `_ROOM`, `_TOKEN_FILE` (the Desk bot's token, from OpenBao) and `_SCOTT` set, a minute-by-minute pass posts each verdict's `extra.triage.phone` to the room Josui's RCS bridge carries to his phone, records it as `extra.triage.phone_sent`, and applies his "yes" or "no" as triage's `reply`, relayed by the Desk, then says what it did. A bare word counts only when the Desk's last message was that item's ask and no other is waiting (after the Desk's own reply, or with two asks out, it asks which); "yes a1234" names the item. Without the settings Prime relays by hand, as before.
- Prime approves M items itself and Scott answers L items from his phone (a2237, Scott 2026-12-03). Prime's triage verdict queues an M at once, no wait for Scott; an M the Desk's own pass sized waits on Prime, not Scott. An L stays in triage for Scott, and the verdict carries the text Prime sends his phone (`extra.triage.phone`: the size, the repo, the plain summary, "Reply yes or no"); `triage --reply yes|no` (`reply` on `POST /items/{id}/triage` and `desk_triage`) relays his one-word answer, yes queuing it approved by Scott, no closing it `wontdo`.
- Every open item on the Desk says who it is waiting on and since when (a2209): Scott, Prime, a seat, or a machine (CI checks running, a release in flight), with `waiting_on`, `waiting_since` and `waiting_why` on each row of `work`, `GET /check` and `GET /work`. The rules live in one module, `desk/waits.py`: a question or a block on Scott is his; triage, a review to land, work queued with no lane or in Prime's lane, and a block on Prime are Prime's; held work is its seat's; a review whose PR checks are running, or an item whose release is in flight, is the machine's. The board and `status` lead with WAITING, every open item grouped by owner, the owner with the longest wait first, so a block on Scott or an item sitting in triage no longer goes unseen for hours. Open PRs whose linked items are all closed (a follow-up to finished work) wait on Prime too: `stranded_prs` in `work`, and in WAITING.
- Josui Prime can `claim` an item to work it itself (a2209): a queued auto item, or one in triage unless it waits there on Scott (held, or a size he approves), goes to working on no seat, with `extra.claimed` saying since when, and shows as Prime's work under way instead of queued. Prime's own seat keeps its one open item, Scott's manual hold, so a claimed item names no seat; Prime lets go by assigning it, requeuing it or closing it.
- The Desk flags work stuck on a machine (a2210): a release lease in flight 30 minutes with no release PR (one a seat opened by hand, titled with the version and `(aN)`, answers it), or an item's open PR with a required check the forge says is still pending 45 minutes on (`result missed` past 6 hours when the forge cannot be read). NEXT says `machine: ...` after a red PR, and `ashigaru work` lists those rows first, under WAITING ON A MACHINE (`GET /v1/work`'s new `machine`). A refused or stalled deploy is not seen yet: the Desk reads no deploy queue.
- The Worker can give a seat kind `/etc/hosts` entries and pin host keys for every seat of a host (a2134): a `seat_kinds` entry's `add_hosts` (`"name:address"`) become its quadlet's `AddHost=` lines, and the host var `seat_known_hosts` lines are kept in `seat_ssh_config_dir/known_hosts`. Seats have no DNS, so this is how Vertex seats reach Red Hat GitLab over ssh by name.
- The Item page says what the work is and where it stands, in plain words (a2115, crunchtools/ashigaru#317). **About** is the item's new `summary` (migration 21): two or three sentences for a PM, set by `triage --summary` or an admin's `update --summary` (and `desk_triage`, `desk_update`), or else by the seat's first WORKING report. **Where it is** is composed from what the Desk holds: the state, the PR (open, draft, merged, closed unmerged), its checks on the last head seen (not started, running, green, or red with the failing ones named), a release in flight, the health light with its age, and the seat's last report. Private items (manual, and Red Hat work) show neither.
- A seat ending a turn on Josui's auto work wakes Prime through its `next`, whether or not it reported, so finished work never sits waiting for a sweep (Scott, 2026-12-01).
- Josui Prime is woken by what happens on the Desk itself, not only by a seat's or Scott's write (a2221): an item intake or the web UI creates in triage, a PR landing, checks on an item's PR head going green, the stop rule halting an item, and a release lease ending each wake Prime once, naming the item. The hourly round now also names every item that has waited on Prime an hour or more, and fires for them even when no auto work is open.
- Briefs ask for a WORKING report every 10 minutes, which Scott reads on the item page.
- A question for Scott has its own place on an item and stays there until he answers it (a2124). Prime's `update --question` (`desk_update`, admin only) records it with who asked and when (migration 22); no report touches it, so a seat's next WORKING note no longer wipes it. It lists under NEEDS YOU (`question`) while the item is open, the work going on meanwhile, and shows on the Item page with an Answer box, whose note quotes the question and wakes Prime; `--clear question` withdraws it.

### Changed

- Scott's rules are fenced as scott-rules (a2269, Scott 2026-12-03): in the playbook, his dated and attributed decisions (Red Hat routing, his own host sessions, restarting a seat, no second seat on a PR with budget the only escalation, a finding is not work), and in code the second-seat guard (`SECOND_SEAT` through `_next_ready`, its call sites in `_take` and `prime_claim`, the 422 mapping and the checks in `_placed` and `create_item`) with the tests that hold the Desk and the playbook to it. Each fence names the decision it guards; the sdlc gate holds any change inside one for Scott's approval. No rule's wording or behaviour changed.
- The gate job may mint an OIDC token, so sdlc's scott-rules check can ask the Desk whether Scott approved a fenced rule change (a2271).
- No second seat on a PR (a2263, Scott 2026-11-28). CI is the merge gate: the sdlc checks plus answered Gatehouse findings, never another seat's review, so the Desk no longer files a second-seat review (a2231, never released) and the `gatehouse` and `gatehouse+ai` tiers only name which CI review runs. Instead it refuses any item that would put a second seat on a PR. An item works on a PR when its `ref`, `subject_key` or `pr` names it; if that PR is already the `pr` of another item and not this item's own, create (`POST /v1/items` and the MCP and CLI paths), assign (named seat, lane pick, the Desk's own assign), claim (seat and Prime) and a `PATCH /v1/items/{id}` that sets `seat`, `pr`, `ref` or `subject_key` answer 422 `second-seat-prohibited`, and a seat's `next` skips the item and takes the next ready one. The item that owns the PR is always allowed, so its fix rounds and reassignments go through. Size never buys a second look either: the only escalation is budget, an item whose burn passes its points going back to Prime under the stop rule.
- The stop rule respects CI and wakes Prime instead of parking work (a2225). Time an item's PR head has checks running no longer burns its seat's envelope: the stop rule records each spell (`extra.ci_wait`) and `burn` leaves it out. Nothing is sent back to triage while its checks run, and a seat waiting on them is not nudged. An item past 200% of its envelope now stays with its seat and wakes Prime to decide (run on, resize, return), instead of going back to triage held for Scott; only an XL past 300% still goes back. The catalogue's envelopes and rate count only sized items that reached review through a PR, so a question answered or a host checked no longer pulls the medians down.
- Dispatch lets queued work move sooner (a2223). An `after` is satisfied once its predecessor has landed (`landed_at`), not only once it is done, so a follow-up starts while the landed item waits for its wrap; claim, `next`, the Desk's own assign and `waits` all read it the same way. A queued Max item that has waited 20 minutes in its lane is lent to a free seat in the other Max lane (dolza-max and exedore-max bill to the same plan): `next` and the Desk's assign take it after the seat's own lane is empty, and `claim` accepts it by id. The item keeps its lane.
- A trusted author's PR that names a finished item is linked to it instead of queued for triage (a2208). A follow-up whose trailer, branch or title names only closed items belongs to the first of them: the link is recorded in that item's history, the item stays closed and keeps its own PR, and nothing new asks Scott to approve it. An open item it names still wins, a stranger's PR still links nothing, and an id no item has is queued as before.
- Work Prime hands Scott reads as his to act on (a2194). An item Prime filed or triaged and then made manual shows its task, blocked reason and history on the Item page; only the holds the Desk opens from Scott's own typed prompt on a seat, and Vertex work, stay private. Seat time stops when no seat holds an item, so a blocked item nobody holds no longer burns, and only auto work's meter says the Desk will return it to triage, since the stop rule never touches manual work. A blocked manual item that names nobody waits on Scott, as the board already read it, so burn and the page agree. A blocked item's step bar and board card say "Blocked on Scott" (or Prime, or the seat) instead of Working.
- The test suite runs in parallel, in sdlc's check and in the Python 3.15 extra, which cuts its share of every PR's required check from about five minutes to about one (a2173). pytest-xdist is in the dev lock, which is what tells sdlc to pass `-n`. Three tests that only passed serially are fixed: CLI tables no longer inherit xdist's `COLUMNS=80`, a parametrize names its cases instead of collection-time timestamps, and two Desk tests wait on the state they assert instead of guessing with sleeps.
- A seat can finish its wrap-up after Prime closes its item (a2189). Prime marks an item done (or won't-do) after the merge and then sends `/cc seat`, but the Desk refused every seat write to a closed item, so the seat's CC-DONE came back 403 and the wrap waited on `--force`. A seat may now record CC-DONE, and only that, on the item it holds while the item is done or won't-do and being wrapped; any other write to a closed item stays admin-only.
- The Desk no longer queues GitHub issues on its own (Scott, 2026-12-02, a2178). Neither the org webhook nor the sweep makes an item for an issue unless it carries the `desk` label, which Scott adds, or Prime on his word; adding the label later queues the issue on that delivery, and removing it leaves an existing item alone. An issue a seat files under approved work reaches the Desk on its report's `Filed:` line, as a `create`. PRs are tracked as before, and issues already on the Desk are untouched.
- The Board's last station is titled "Shipped Recently (24 Hours)", not "Shipped today": it always held the last 24 hours, not the calendar day (a2170).
- A History line on the Item page whose quoted text was clipped with "…" opens to the whole of it on a tap or Enter, and closes again with "Show less" (a2170).
- A job's budget stops counting while it waits on Scott (a2169). Burn, and the stop rule that reads it, now count the hours a seat held the item, paused only while it is blocked on Scott (or in review, as before); a wait on CI, or a block on Prime or the seat, still counts, since that is what shows a seat hung on a pending check. Before, the stop rule counted every hour since the seat took the item, so a slow answer from Scott tripped the over-budget stop, and the burn meter paused for any block.
- The stop rule lets a seat finish its turn (a2151). Past twice its envelope, an item a seat holds mid-turn stays with it until that turn ends, so the seat can push its branch and report where the work is; then the item goes back to triage, held for Scott, and the session ends, from the Stop hook or the next pass that finds the seat idle. The grace ends at the latest 30 minutes after it began or 50 points of its envelope later, whatever the turn is doing. Before, the session ended at once and a push hook in flight was refused, stranding finished commits. An XL, which had no envelope and so was never stopped, now has its points at the catalogue's rate per point: past twice that it keeps running and lists under NEEDS YOU as `checkpoint`; past three times it goes back like any other, with the same grace, unless Scott raised its size first. A mark whose item falls back under its envelope clears.
- The README's Development commands run the gate image's own checks, so they work on a seat behind the gateway; the old recipe pulled from Docker Hub and its tests lacked the Desk's dependencies and `git` (a2127).
- Work goes amber (`stalled`) after 15 minutes without a word on the item, not 30, and an active turn alone no longer counts as progress (Scott, 2026-12-01).

- Prime is woken, not polled for (Scott, 2026-12-01): `next` for Josui Prime answers `{item: null, brief}` once a seat or Scott writes to an item through the API since the `wake` mark (a report, a note, Ask Prime, a UI button), naming items, writers and fields, never their text, and otherwise once an hour while auto work is open, so a Prime interrupted by mistake is started again. The brief ends with the Prime round.
- `create` is back for Josui and Scott, so a finding reaches the Desk without filing an issue: the item lands in `triage` with no seat or subject; a `subject_key`, `seat` or `assign` in the same call is 422.

### Changed

- Josui's `assign` is delivered by the seat's own `next` hook as the Desk's fixed brief (its standing limits forbid filing any issue or ticket) within `ACK_AFTER`, so no hand-written brief is needed; after that, a quiet seat gets the stall nudge. The skill no longer tells Prime to file an issue to get work onto the Desk.

- The Desk's web UI installs on Android as an app (a2112, crunchtools/ashigaru#315): a manifest ("Ashigaru Desk", short name "Desk", standalone, start_url and scope `/ui`), 192 and 512 icons plus a maskable 512, all the 足軽 mark in the header's accent on the dark ground, which is also the favicon (SVG and 32 px PNG). A service worker scoped to `/ui` caches only the hashed static files and an offline page ("Desk is unreachable; check WireGuard"); pages, fragments and actions stay `no-store` and go to the network. All of it is served through the `/ui/static` allowlist behind the front secret. `tools/desk_icons.py` draws the icons from the pinned Shippori Mincho B1 font, byte for byte.
- A health light on every working card and Item page (a2108, crunchtools/ashigaru#311): `moving` (the turn is active, or the seat gave a sign of life on the work within 30 minutes: a turn start or end, what its stop hook said, its own report or push, the assign), `ci` (the PR's checks are running), `stalled` (amber: an auto item, the seat quiet 30 minutes; Prime's round nudges it), `stuck` (red: stalled 2 more hours) or `quiet` (Scott's manual work, never chased). Blocked work shows none. Board rows carry `health` and `heard_at`.
- `blocked_on` (`scott`, `prime`, `seat`) on items (a2113, crunchtools/ashigaru#316): who a `blocked` item waits on. `ashigaru update --blocked-on`, `PATCH /v1/items/{id}` and `desk_update` set it, a seat on its own item; a move to `blocked` naming nobody records `prime`, leaving `blocked` clears it, and setting it on an item that is not blocked is 409 `not-blocked` (migration 21).
- PRIME IS HANDLING, the `prime` list on `GET /v1/status` and a collapsed section of the web board with Ask Prime on each row: `unlinked`, `closed-upstream`, `reopened-shipped`, `over-envelope`, `silent`, auto `blocked` items not waiting on Scott, and the approval of a writer's own PR that names no item. A row Prime leaves 24 hours moves to NEEDS YOU with `escalated: true`.
- A stall nudge: when an auto item's light turns `stalled`, the seat's next `hook next` poll is answered once per stall with `[aN] stalled Nm: ...` (event source `nudge`). It reaches only a seat whose hook is still polling.
- A health light on every working card and Item page (a2108, crunchtools/ashigaru#311): `moving` (the turn is active, or the seat gave a sign of life on the work within 30 minutes: a turn start or end, what its stop hook said, its own report or push, the assign), `ci` (the PR's checks are running), `stalled` (amber: an auto item, the seat quiet 30 minutes; the Desk nudges it once), `stuck` (red: stalled 2 more hours) or `quiet` (Scott's manual work, never chased). Blocked work shows none. Board rows carry `health` and `heard_at`.
- NEEDS YOU `stuck`: auto work whose seat is stuck, with Requeue, Ask Prime and Won't do.
- A Now line on each working card: the newest of the item's last WORKING or BLOCKED report and what the seat's stop hook last said, its first sentence clipped to 140 characters, with its age (`now`, `now_at`). The web UI hides it for private items, as it hides the task; the API and CLI rows carry it.
- The `stop` hook sends the lead sentence of the seat's last message as `said` (300 characters), retried once without it when an older Desk answers 422. The seat row gains `said`, `said_at` and `turn_ended_at` (migration 19); a `/clear` drops `said`.
- The Desk assigns on its own: each reconcile pass, per lane, the oldest ready auto item queued 10 minutes goes to an unheld, idle, up seat free that long. The seat's `next` hook delivers it even with `autodispatch` off; unacknowledged in 10 minutes it returns to the queue. `ashigaru mark autoassign --set off` turns it off; on by default.
- The Desk's web UI, phase 2 (a2098, crunchtools/ashigaru#305): Scott signs in once per device
  (`/ui/signin`, his own admin key; a session cookie holds a random id stored as its SHA-256 in the new
  `ui_sessions` table, migration 18) and acts from NEEDS YOU rows and the Item page: approve into a lane,
  send back to triage, requeue, reassign, won't do, ask Prime, and ask Prime to release an untagged
  version. Each calls the API's own route as Scott with the page's version as `If-Match`; a stale page is
  409 "It changed since you loaded it." Every POST needs the front header, a same-origin `Origin` and the
  session. Held rows show the subject's title and source, and the poll pauses while a form is open.

### Changed

- The Item page's history keeps state changes, notes, reports and PR events; an event that only changes bookkeeping (`extra`, `check_after`, `verified_by`, `wrap`) is behind "Show all".
- Seat briefs and the ashigaru skill ask for every report to be written for a PM: outcome first, plain words, no ids.
- NEEDS YOU keeps only Scott's rows (a2113, #316): triage approvals and holds, held subjects, outsiders, his own seats and manual work, blocks that wait on him, and `stuck`. The rest of what the board listed there is now Prime's.
- The /ashigaru skill gives Prime the PRIME IS HANDLING rows each round and says the Desk nudges stalled seats itself.
- The Desk name at the top of every web page links back to the board.
- The web UI shows history times in the viewer's own time zone: the page carries each UTC instant, and the browser rewrites it as local time with the zone's name. Without the script, it reads "UTC".
- Needs You lists every blocked item, a seat's included, so Scott can requeue or ask about one a seat holds.
- Every Needs You row on the web board links somewhere: its item, the Seats page, or the subject's source.
- A Needs You card that links is tappable anywhere, with a chevron; its buttons stay their own targets.
- The web UI's stylesheet and script URLs carry a hash of their content, so a deploy reaches a browser that cached the old ones.
- A stranded release version (CHANGELOG heads it, no tag past the hour's grace) now opens an auto item in Prime's lane keyed `owner/repo@version` and closes itself once the tag appears, instead of an `untagged` card on NEEDS YOU (#309). An item whose subject closed at the source while its only wait is a release lease in flight no longer shows as `closed-upstream`: Prime's pipeline finishes it; one waiting on an open child, or on a release owed and not in flight, still does.
- The /ashigaru skill says a seat restart is safe and needs no go-ahead: every seat resumes its conversation (`--resume`). It no longer says a restart ends a seat's conversation.
- The /ashigaru skill says a finding is not work: Prime never files an issue or ticket to turn a finding, a test or its own fix into a Desk item.
- CI: a release dispatch takes optional `item` and `includes` inputs (sdlc 0.23.0), so the release PR's
  title names its item and the Desk settles the lease when it merges; 7.1.0's lease had to be retaken.

### Fixed

- An item Prime handed to Scott reads its task, as auto work does, instead of "Manual session": its board card, its WAITING row, its seat's card on the Seats page and its Item page title; his own typed prompt and Red Hat work stay private. Manual work shows no burn meter on the board or its Item page: his own sessions have no envelope (a2282).
- A re-approval of an item the stop rule marked gives it a fresh envelope (a2273). A triage verdict that queues it again, Prime's `--approve` of an M or Scott's yes from his phone to an L, records in `extra.reapproved` what it had spent (`usd`), how much of its envelope it had burned (`burn`), when and by whom; the stop rule measures its cost from that spend, as its seat's hours already restart with the new hold. An item approved at 275% runs on until it has spent a further 200% of its size, instead of being marked or held again on the next pass.
- The fix round counts the sdlc gate check, not the retired `Gatehouse triage`, as the findings check (a2258). Gatehouse now runs inside sdlc's `gate` job, red while findings are unanswered, so a round read `sdlc / gate (pull_request_target)` (and its re-run on a reply) as a failed check to fix, with a log tail that holds no failure to fix.
- The catalogue counts an escaped defect as Scott-reviewed only when Scott approved it at triage (a2246). Prime's approval of an M, which a2237 made the usual case, counted as Scott's.
- `ashigaru release REPO VERSION ITEM` checks the repo before it takes the lease, and refuses with the fix a release sdlc's gates would refuse later (a2229): nothing under `## [Unreleased]`, a CHANGELOG out of step with the tree's version, a `[tool.sdlc] version-files` entry missing or stale, or a copy of the version the release commit would leave behind because it is not listed (the root Containerfile's version LABEL, `server.json`, a literal `__version__`). It reads a shallow clone of the repo's `chore/release-<version>` branch when there is one, else its default branch. A release like mcp-github 2.3.0, whose Containerfile label was not listed, used to take a lease, dispatch, and fail in a release job nobody watched.
- The bot's release PR ends its release lease even though it names the item it ships (a2229). sdlc titles it `(aN)` and ends its body with `Ashigaru-Item: aN`, so intake linked it to the item as an ordinary PR, sometimes as the item's own `pr`, and the lease never claimed it: sdlc 0.24.0's lease for a2131 had to be ended by hand. Intake now checks for the lease first.
- A seat left idle for a day stays free on the board instead of going missing (a2219). Its wait for work, `hook next`, ends after NEXT_SECONDS under Claude Code's 24-hour hook timeout, and nothing started another until someone touched the seat, so its 10-minute lease lapsed while it was up (Breetai's Vertex seats, idle 39 hours). A wait that runs out now wakes the session with a notice to end its turn, whose Stop starts the next wait. Every `next` holds a shared lock on tmpfs while it waits, so one that runs out while another still waits stays quiet and wakes nothing.
- The Seats page keeps a long unbroken task, such as a test name, inside its own card (a2217): the text wraps instead of spilling into the next seat and carrying its status pill onto the neighbour's title. A seat holding working auto work between turns now reads "waiting" instead of "paused", which looked like the seat had been stopped.
- A seat whose session the Desk ended wakes once, not on every turn (a2181). Every Stop starts another `hook next`, and each one answered stale-session woke the seat again with the notice, so an ended seat left alone looped on "needs a /clear" until Prime cleared it (Dolza 1, Dolza 3 and Breetai 2, 2026-12-02). `next` now keeps the same once-a-session tmpfs mark the Stop hook keeps: whichever tells the session first wakes it, every later Stop and `next` of it stays quiet, and a session without an id is not woken at all.
- An item Scott holds from triage stays his when its PR merges (a2172). Settling exempted a triage hold only when the stop rule had made it, so one held by triage's own verdict counted as parked and closed done on the merge, taking the call out of his hands. Any item triage holds for Scott is now only marked landed, merged or not.
- An item the stop rule sends back stays held for Scott when its PR has merged (a2156). The halted item sits in triage with no seat, so settling a merged PR took it for parked work nobody held and closed it done, as it did an XL that ran past three times its envelope after its PR merged. Settling now only marks such an item landed, as it does one a seat or Scott holds; it closes on its merge only once Scott has ruled on it.
- The bot's release PR ends its release lease (a2150). Intake opened a new triage item for it ("Review owner/repo#N") and the lease never learned its PR, so a merged release stayed in flight and its item could not close done. The app's own bot's PR on exactly `ashigaru/release-<version>`, naming no item, for the version of its repo's lease in flight now opens no item: it is linked to the lease's item (never as its `pr`) and recorded as the lease's `pr`, which is never replaced, and its merge ends the lease as released, closing the item. `release REPO --end merged` (`DELETE /v1/releases/{repo}?merged=true`, `desk_release` `end` merged) ends a lease as released by hand, for one whose PR merged unseen.
- `.sdlc/bin/sdlc` is sdlc's current bootstrap again: cosign comes from Red Hat's hardened image on registry.access.redhat.com, never ghcr.io (a2130). `SDLC_IMAGE=main` is now refused, since `:main` stopped at 0.15.8; use `latest`, a release `X.Y.Z` or `@sha256:<digest>`, or a python-sdlc clone's `bin/sdlc` with `SDLC_IMAGE=localhost/sdlc:dev` to try unreleased sdlc.
- Every wake from `ashigaru hook next` and `hook stop` opens with the line `Claude-Supervisor-Wake: 1`, so claude-supervisor's wake loop can deliver only text the Desk sent and log any other exit 2, such as a usage error, instead of typing it into the session (a2125).
- A seat restarted into a session the Desk ended is told it is stale by its Stop hook once, not on every turn (a2126). The Stop that tells it leaves a mark on tmpfs (`told-<session>`, dropped after a day like the hooks' other state), so later Stops of that session go idle quietly, and the seat shows missing on the board until a /clear starts a new session.
- The web board reads again as soon as its tab is visible, since a phone freezes background tabs and the page came back with data from half an hour earlier. The live dot turns amber once the data is more than a minute old.
- The el10 RPM build stage pins CentOS Stream 10's current index digest. Quay no longer serves the old one, so every PR's `check` failed creating the build container.
- The web board's pipeline wraps its stations to a second row instead of clipping the last one on a narrow screen.
- The web board no longer settles every subject on each load and 15-second refresh (`status(settle=False)`); the sweep and webhooks still do. A board render on production data went from about 500 ms to 20 ms.
- NEEDS YOU flags an untagged CHANGELOG version only above the repo's newest tagged release: a gap
  below one is history. About 135 hand-cut versions across the fleet buried the board's real rows.
- The web UI labels Scott's manual work "Manual" (not "Your session"), tags it manual on the Working
  station, and leaves its reminders (a seat's question, a quiet hold) off Needs you: he works those as he
  has time. The stage after Working reads "Finished", not "Review". A Red Hat item Prime runs reads
  "Red Hat work".
- RT intake skips a ticket RT's own scheduler opened (creator root or RT_System), from the scrip and the
  sweep: Scott's recurring Weekly Checklist was held on the board as an outsider's ticket.
- Scott's /clear on a seat he was driving by hand closes that item done (a2227). It was marked
  cleared but kept its working state and no close time, so it never counted as finished.

## [7.1.0] - 2026-11-30

### Added

- The Desk's web UI, phase 1 (a2094, #300): read-only Board (`GET /ui`), Item (`/ui/items/{id}`)
  and Seats (`/ui/seats`) pages for Scott's browser and phone, with `/ui/fragment/{page}` polled
  every 15 s. Jinja2 templates and one CSS file; the board is NEEDS YOU and six stations with burn
  meters, the item page its phase, facts and history, the seats page every seat by host. Only a
  request carrying `X-Ashigaru-Front` equal to the new `ASHIGARU_UI_FRONT_SECRET`, which the
  WireGuard-only vhost sets, sees `/ui`; anything else is 404. A seat Scott holds, and manual or
  Vertex-lane work, shows as "Your session", never its text. The `desk` extra takes `jinja2`.

### Changed

- RT write-back is immediate: when the Desk closes an item `done`, its ticket is resolved right after
  the commit (the Desk's `Finisher`, woken by `writeback.kick` from item writes, new webhook deliveries
  and the settling `status` and `work`), not at the next hourly sweep, which stays the retry.

### Fixed

- An item's burn counts only the hours a seat held it (its spells in `assigned` or `working`, summed),
  not the time it waits in review on Prime's merge or release; a fix-up after review counts again. A
  merged item awaiting release showed four times its size.

## [7.0.0] - 2026-11-30

### Added

- tests/rt-scrip.t runs the RT scrip and its condition under perl against stand-ins for RT's objects (events, fields,
  signature, failure logging), as two sdlc ci checks: `perl-image` (ci/perl.Containerfile) and `rt-scrip`.
- Triage goes live (plan Phase 6): `POST /v1/items/{id}/triage` (admin; `ashigaru triage aN ...`,
  `desk_triage`) is the one door from intake to the queue. A duplicate closes `wontdo`; otherwise
  the item needs its own task (422 while it has intake's placeholder) and a size of 1, 2, 3, 5 or 8
  points (409 `too-big` from 13: split it), floored at 5 when it touches releases, CI, seat images,
  the Desk or a host (`--touches`, or its repo). A hold keeps it in triage, manual, for Scott
  (`triage-held`); an M or L waits there for his approval (`triage-approval`, then `--approve`);
  anything else is queued in its lane. Triage prescribes the review tier: gatehouse below M,
  gatehouse+ai from M and for a dependency bot's PR. The verdict is kept in `extra.triage`.
  `GET /v1/triage` (`ashigaru triage`) lists what waits.
- The Desk triages the obvious case itself: a dependency bot's PR is XS, gatehouse+ai, in its lane
  (M, waiting for Scott, in a floor repo), on the reconcile timer.
- The catalogue (`catalogue.py`, `GET /v1/catalogue`, `ashigaru catalogue`, `desk_catalogue`):
  Josui's 34 reference items (`catalogue.toml`, sized by hand from the Desk's history) and every
  sized item done since give each size an envelope, the median hours from assigned to review, and the
  median cost once five sized actuals have one; recalibrated live. Escaped defects are counted by
  size, repo, seat and whether Scott approved the item.
- The stop rule, on the reconcile timer: Josui's work a seat holds past its size's envelope (floored
  at half an hour) is flagged under NEEDS YOU (`over-envelope`) with a note telling the seat to
  report BLOCKED or return it; past twice it, the seat's session ends and the item goes back to
  triage, held for Scott.
- `fixes`: an item may name the shipped item it fixes (`ashigaru triage aN --fixes aM`). Its brief
  carries that item's PR and Learned line, its hours and cost count against that item in the
  catalogue, and that item's `reopened-shipped` flag clears. Schema 17 adds `items.fixes`, additive.
- SIZE (`S·3`) and BURN (`2/3`: the points an item has burned, its hours since a seat took it and its
  seat cost at the catalogue's rate per point) on `work`, `status`, `list`, `get` and their Markdown,
  and `size` and `burn` on the MCP views' rows (`Item.burn`, `CheckRow`, `BoardRow`, `NeedsYou`).
- `GET /v1/items/{id}/pushes` (`ashigaru pushes aN`, `desk_pushes`): an item's push rows, a seat's
  own or every seat's for an admin, so a seat can check its evidence before its DONE.
- `ASHIGARU_FORGE_LINK_URL_RT`: the RT host ticket links point at, when the Desk reaches RT's API at
  another address (behind Cloudflare Access); the API URL by default.

- RT intake: RT is a forge adapter (`forges/rt.py`) on the same `/webhook/<forge>` route, intake,
  linking and sweep as GitHub. A scrip on the Professional queue (`deploy/rt-scrip.pl`) POSTs each
  ticket On Create, On Status Change and On Correspond to `/webhook/rt`, signed with
  `ASHIGARU_WEBHOOK_SECRET_RT` (`X-RT-Signature-256`, HMAC-SHA256 as GitHub's). A ticket is an
  outcome keyed `RT#N`, taken only from `ASHIGARU_FORGE_ORG_RT`; one whose creator is in
  `ASHIGARU_FORGE_AUTHORS_RT` is a writer's, anyone else's is held for Scott. Resolved, rejected and
  deleted close it. The hourly sweep now runs over every configured forge, each from its own mark,
  and reads the queue back through REST2 (`ASHIGARU_FORGE_URL_RT`, `ASHIGARU_FORGE_TOKEN_RT`).
- Writing back (`writeback.py`), the one exception to "the Desk only reads a forge", for RT alone:
  a trusted ticket's subject gets " (aN)", and a ticket whose item the Desk closed done is resolved
  (once: one reopened after that is left alone). Both go through one adapter call and repeat harmlessly.

- A work tree, one level deep: `POST /v1/items/{id}/split` (admin; `ashigaru split aN --child T
  [--size N]...`, `desk_split`) turns the item into an outcome, keeping its id and subject, and mints
  its children in one transaction: stories in `triage`, each with its own id, task and size, in the
  item's repo and lane. 409 `unsplittable` for an item closed, held by a seat, a child itself, or with
  a release in flight. Takes `If-Match`.
- A parent closes only when its children have: any write that would close or clear an item with an
  open child is 409 `children-open`, from every caller, admins included, and `close_finished` still
  closes an auto outcome once its last child closes. A child that opens again opens its closed parent.
  Settling never closes a parent early: one whose subject closes at the source while a child is open
  stays open, marked `source_closed_at`, under NEEDS YOU as `closed-upstream`; it settles once the last
  child closes, and its subject reopening clears the mark.
- One release in flight per repo: `POST /v1/releases {repo, version, item}` (admin; `ashigaru release
  REPO VERSION aN`, `desk_release`) takes the repo's lease, 409 `release-in-flight` while it has one and
  409 `children-open` while the item has an open child. The lease ends when the release PR (in that
  repo, titled with the version and `(aN)`, linked to the item or a trusted author's) merges or closes,
  through the same settling as any subject, or by `ashigaru release REPO --end` (`DELETE
  /v1/releases/{repo}`). `GET /v1/releases` (`ashigaru release`) lists the leases. A lease records
  the children it ships in its repo, and `includes` is the `Includes: aX, aY` line the dispatcher
  passes into the release PR's body as plain text (sdlc never calls the Desk). A parent whose work
  spans repos takes one lease per repo, all carrying its id: no close while one is in flight (409
  `release-in-flight`), and no close as done (409 `unreleased`) until each repo it owes has a merged
  release, which for a split parent is every repo a done child's PR shipped in; settling holds it the
  same way. A release refuses an item in triage (`unready`) and a parent closed with its children
  (`closed`). The workflow_dispatch stays outside the Desk while CI is off; `releases.take` takes it
  as a `dispatch` that ends the lease when the forge refuses, the seam for the Desk's own dispatch
  next.
- Shipped is sealed: an item shipped in a merged release (the parent it carries, or a child it lists)
  never leaves its closed state, 409 `sealed` ("shipped in <repo> <version>; file a new issue that
  links to it") for every caller, admins included. Its subject reopening at the source, GitHub or RT
  through the same recording, never requeues it: NEEDS YOU shows it as `reopened-shipped` with the
  release while the subject stays open. An item closed with no merged release opens again as before.
- Schema 16, additive only so the Desk on schema 15 still runs on it: `items.source_closed_at` and the
  `releases` table (with the `children` each ships), `repo` unique while a lease is in flight.

- The Desk reads GitHub as the Ashigaru App when `ASHIGARU_FORGE_APP_ID_GITHUB`,
  `ASHIGARU_FORGE_APP_KEY_GITHUB_FILE` and `ASHIGARU_FORGE_ORG_GITHUB` are set: the sweep, the
  intake permission check and the required-check gate all use the org installation's token, minted
  in-process as sdlc mints it (PyJWT, RS256) with read-only permissions, reused until five minutes
  before it expires. A fine-grained PAT limited to selected repos got 403 on every new private repo;
  the App's installation covers them. Without the App settings, `ASHIGARU_FORGE_TOKEN_GITHUB` is
  used exactly as before. `pyjwt[crypto]` joins the `desk` extra.

- `ashigaru hook pre-push before|after`: the Desk's step around sdlc's hook in a seat's git pre-push
  chain, so sdlc never calls the Desk. `before` asks `GET /v1/items/{id}/holder` and exits 1 on a
  409 (`not-holder`, `stale-session`): a seat that no longer holds the item at its session cannot
  push for it. `after`, reached only once sdlc passed, posts the pass row to
  `POST /v1/items/{id}/pushes`. The item is the newest pushed `Ashigaru-Item:` trailer, else the
  branch (`fix/aN-...`). No `ASHIGARU_URL`, key, Claude Code session or item: a no-op; a Desk that
  cannot answer warns and never blocks a push.
- `GET /v1/items/{id}/holder` (seats only): whether this session may push for the item, refused as
  a push row would be, writing nothing.
- The sweep's release invariant: once an hour it reads each active repo's CHANGELOG and tags, and a
  version heading with no tag for an hour shows under NEEDS YOU as `untagged`. Read-only.
- `POST /v1/items/{id}/pushes` (seats only) records a push, `{sha, result}`, for the item the seat
  holds, at its session's epoch: the evidence a DONE needs. 409 `not-holder` unless the seat holds
  the item, open; 409 `stale-session` from a session the Desk ended or one that did not take it.
- Items carry `size` (points, set at triage with `ashigaru update --size`) and `cost_usd`: each
  seat's usage report books its cost delta to the item the seat holds, in the same transaction,
  without an item write.
- Schema 15, additive only so a 6.1 Desk still runs on it: the `item_subjects` link table (each
  subject owned by one item, backfilled from `pr`, then `subject_key`), `items.size`,
  `items.cost_usd` and `push_evidence`.

### Changed

- The Worker bounds seat ssh by the server a seat runs on, not by its billing (a2070, #292). The inventory names the desktop hosts in `seat_desktops`. `host.yml` fails when a desktop's `seat_fence_ssh` max or vertex list misses a desktop, when any other host's names one, or when `seat_access_targets` names one. The seat role no longer writes or removes a seat key in a desktop's `authorized_keys`: `seat-ssh` in crunchtools/josui is the only writer there. Every other host stays the Worker's to manage. Inventories must add `seat_desktops`; the seat and seat_host roles refuse to run without it.
- `ashigaru hook pre-push after` says `ashigaru: recorded pass for aN at <sha7>` on stderr when the
  Desk records the push, so a step that ran is told from one that never did.
- Seat reconcile's timer runs triage's pass after each run (`reconcile.triage_pass`): the obvious
  cases, then the stop rule.
- An issue or ticket closed at the source no longer closes its item while one of its stories is
  open: the item waits and closes with its last story.
- The sweep runs every hour, not every 10 minutes (`ASHIGARU_SWEEP_EVERY` now defaults to 3600):
  webhooks are the fast path, and the sweep only catches what they missed. It still runs at startup
  and on `ashigaru sweep --run`, and the hourly release check still runs on each.
- **Breaking:** every new intake item, and the sweep's stuck Dependabot or Renovate PR, enters a new
  `triage` state. Assign, claim and `next` refuse an item in `triage` or `proposed` (409 `unready`)
  until triage moves it to `queued`. It settles when its subject closes, like a queued item, and a
  held one still shows under NEEDS YOU.
- **Breaking:** `POST /v1/items` is retired: always 410 `retired`, recording nothing, so an id comes
  only from intake. `ashigaru create`, `ashigaru assign --task` and `desk_create` get the refusal.
- **Breaking:** filing a proposed child (`ashigaru file`, `desk_file`, `POST /v1/items/{id}/file`) is
  retired: always 410 `retired`, recording nothing, so a work tree grows only by a split. A seat's
  findings go to Prime in its report. Proposed children filed before stay, and still expire.
- **Breaking:** a seat's DONE report, or its patch to `review`, moves the item only when its PR head,
  as the forge last reported it, has a passing push from that seat in the session that took the
  item; otherwise 409 `unproven`, saying why, and the item stays `working`. An item with no PR
  ships no code and goes to review on the seat's word, for Prime to verify. An admin's move to review
  is Josui's override.
- Linking: a writer's or trusted author's subject (the app's bot included) that names an open item
  by `Ashigaru-Item: aN`, its head branch or `(aN)` is linked to it in any repo, even when the item
  already has a PR, and on every delivery, not just the first. A subject with an intake item nobody
  has touched, edited to name another item, is linked there and its own item folded in (closed
  `abandoned`); the sweep folds the same way when it reads a subject back. A link to an item in another repo
  counts only when the forge says the author writes there too (or the author is trusted), so a
  writer of one repo cannot close another repo's item by merging its own PR. An item leaves
  `triage` for `queued` only with a `size` (409 `unsized`). Settling follows every
  linked subject as it does `pr`. These caused the nine duplicate items of 2026-11-29.

- The seat brief, in the Desk and in the skill's hand-brief template, is rewritten for the
  rebooted pipeline. Seats never file or touch issues or tickets: what they notice goes to Josui
  Prime as a `Findings:` line, which replaces `Filed:`. Work stays inside the brief, and work
  bigger than its size is reported `BLOCKED ... bigger than sized` and goes back to triage. PR titles
  end with `(aN)`. Commits and pushes go only through the sdlc hooks, and code is done only as a PR
  whose head passed the push hook. Gatehouse findings are fixed or answered "Not a bug", never
  deferred. The brief shows the item's size in points when triage has set one.

### Fixed

- `--markdown` reads on a phone (a2074, RT#1679): the Claude app over Remote Control stacked the
  board's nine-column tables into cards. Every item view (`work`, `status`, `changes`, `list`,
  `get`, `queue`, `agents`) now prints one list entry per item, `**aN** · seat · mode · state ·
  size · burned: N/M · outcome — task — next: step`, task and next clipped to 100 characters; views
  without a task stay tables. The plain terminal tables are unchanged.
- The board's WORK column was blank on the seat and NEEDS YOU rows: it read `id`, and those rows
  carry `work`.
- The catalogue's 34 references are rewritten, not copied from the Desk (constitution P4): ids `r01`-`r34`
  and generic descriptions; their measured points and hours are unchanged.
- The `desk` extra takes `pyjwt>=2.8` and `cryptography` instead of `pyjwt[crypto]>=2.10`, so the EL10 RPM
  builds: EPEL 10 ships python3-jwt 2.8.0 without the crypto extra, and RS256 signing needs nothing newer.
- The Worker installs its root-owned seat-host tools to `/var/lib/ashigaru/libexec` instead of `/usr/local/libexec` (a2068, #290). These are the fence hook and loader, `ashigaru-seats`, `-kv`, `-grant` and `-seat-attach`, `check_seat_audit`, `seat-audit-report` and `openbao-configure`, plus `seats.tsv`. On an image-mode host `/usr/local` is read-only image content, so the copies only landed under `bootc usr-overlay` and were lost at the next boot, leaving `seat-audit-check.service` failing and the host degraded. A local fcontext rule labels the new directory `bin_t` so systemd and the OCI runtime can run what is there. The OCI hook file, the audit unit, the loader's pinned hook path and sha, and the seat, gateway, openbao and adopt tasks all use the new path. `host.yml` removes the old copies last.
- RT's trusted authors match a creator's address without case or the quotes RT keeps around an
  address entered quoted (RT user 30 stores `"scott.mccarty@gmail.com"`), on both sides.
- A finished outcome is closed once when several reads find it due at the same time; each used to
  close it again, one event apiece.
- A re-cut moves the item's `pr`: when its `pr` closes unmerged while another PR the open item owns
  is open, or a new PR links to an item whose `pr` already closed unmerged, the newest open one
  becomes its `pr` (actor `desk`). The `pr` used to stay on the closed PR.
- Every new link is in the item's history: a subject intake links to an item that already has a
  `pr` (a second PR, a cross-repo PR, an issue) writes the event `{"linked": "<subject>"}`; one that
  becomes the `pr` is named by that event, as before. A repeat delivery writes nothing.
- Folding an untouched duplicate is one event: the delivery's refresh of the duplicate's `extra`
  (title, labels, source state) used to be written alone, an event with nothing a reader acts on,
  just before the fold.

### Removed

- `ASHIGARU_MD_COLUMNS` and the tmux-pane width `--markdown` fitted its tables to: a list needs no
  width.

## [6.1.0] - 2026-11-29

### Added

- `DELETE /v1/identities/{name}` retires an identity (admin): disabled, every API key and MCP code revoked, and its seat off the board, so a seat its host removed stops showing as missing forever. Its items and events keep its name. 409 while its seat holds open work. A later `POST /v1/identities` of the same name brings it back enabled with no keys. The Ashigaru Worker's seat removal now retires the seat's identity after revoking its keys, and passes over a Desk before 6.1.0, which answers 405.

### Changed

- Pull requests build and smoke-test the RPMs in `sdlc ci` (a1790): the `rpm-fc43`, `rpm-fc45` and `rpm-el10` checks build `packaging/rpm.Containerfile`, which runs `rpmbuild-in-container.sh` on the target and `smoke-in-container.sh` in a fresh one. `rpm.yml` no longer runs on pull requests; it keeps the release attach, which has no sdlc route yet (crunchtools/sdlc#263).

### Fixed

- The Worker's fresh-host bootstrap and the fixes found proving it on a VM (#283), recorded here for the release: per-profile egress placeholders so the gateway restarts after a kind's last seat is removed, seat secrets cleared from tmpfs on removal, Desk keys revoked under the seat's recorded name, and `check_seat_fence` for hosts other than Dolza and breetai.

## [6.0.2] - 2026-11-26

### Fixed

- A seat whose `session-start` hook ran out of its 2 seconds is registered by its `next` hook instead of going dark (a1709). The Desk never got the new session, so it still named the old one, and every request of the new session was 409 `stale-session`. `next` took that answer for a newer session taking over and stopped silently, so nothing checked in and the seat went missing until someone noticed. A later restart that resumed the unregistered session was refused as stale too, and `wrap` stayed 409 "the /clear has not landed", `--force` included, while the old session's `next` hook kept the seat live. Now `session-start` marks each session it registers on tmpfs, and so does `next` once any answer that is not `stale-session` shows the Desk has the session. Until then, a startup or `/clear` session's `next` that hears `stale-session` naming another session, with no mark for its own, registers it with `rejoin: true` and asks again, but only while it is still the latest session `session-start` recorded in the container (written to tmpfs before its POST), since only the container knows which session started last. The Desk records every session a seat registers or leaves (schema 14, `seat_sessions`), refuses a rejoin of a session the seat has had (its SessionStart landed late and a newer session followed) as `stale-session`, and takes a rejoin of the current session as a no-op, so a retry never moves the epoch. `next` treats any 4xx but 408 and 429 as refused: logged as an error on a rejoin and asked again at the check-in cadence, never with backoff forever. A tmpfs error is logged and never stops `next`; that session just does not rejoin.
- A seat without `ASHIGARU_SEAT` asks the Desk who its key is once and keeps the answer on tmpfs, so `session-start` spends its 2 seconds on one round trip instead of two (a1716). Dolza 3 - Max's `/clear` at 03:43:57Z got its `GET /v1/me` answered, and its `POST /session` never reached the proxy before the hook's alarm. Every hook paid that extra trip through Cloudflare, about 150 ms warm, and so did the Desk: `GET /v1/me` was the third most frequent request. A name kept in a directory another user could write is ignored and asked again.

Upgrade note: deploy the Desk before the clients. A 6.0 Desk answers a rejoin 422, which the hook logs and asks again every 3 minutes.

## [6.0.1] - 2026-11-25

### Fixed

- `scripts/common.py` annotates `_uv_moved`'s `sides`, which mypy in sdlc 0.16.4 refused as untyped, so the gate passes and the release can be cut (a1416).

## [6.0.0] - 2026-11-25

### Changed

- The hourly GitHub sweep is gone: `sweep.yml`, `scripts/sweep.py`, `scripts/review_publish.py`, their tests and `docs/sweep.md`/`docs/review.md`. The Ashigaru Desk reads GitHub itself every ten minutes, so the workflow only duplicated it. `scripts/release.py` keeps the four helpers it borrowed from the sweep.
- The workflows the fleet `ci.yml` replaced are gone: `router.yml`, `triage.yml`, `code.yml`, `fix.yml`, `review.yml`, `release.yml`, `release-tag.yml` and `major-tag.yml`, with the caller `examples/ashigaru.yml` and the router's tests. Triage, code, fix and release tagging run in `ci.yml`'s `ai` and `write` jobs from the scripts the sdlc image carries, which stay. The docs describe that wiring: no per-repository inputs (the models, limits and tools are sdlc's), no major tag for callers, and no pre-commit retry loop in the code agent, which sdlc dropped because it ran repository code next to the Claude token. `tests/test_workflows.py` now checks `sweep.yml` and that the retired files stay gone.

- CI is the fleet's one `ci.yml` (sdlc 0.15). The Python 3.15 pytest run that `ci.yml`'s `py315` job did is now declared in `[tool.sdlc.ci]`: an `image-build` of `ci/py315.Containerfile` (Fedora 45, its python3, uv 0.13.7) and a `command` running the locked pytest in it. The image's build and boot gate moved from `container.yml` to `[tool.sdlc.image]`. The contract test (`packaging/container-test.sh`) did not: sdlc does not run `contract-test` until sdlc#118 (sdlc#168), so the image ships without it until then. The key stays in `[tool.sdlc.image]` so the gate returns with that release. The tests that read `container.yml` now check that contract and that a tag push builds nothing. Dependabot is dropped with its auto-merge workflow; Renovate keeps the pins current, as across the fleet.

- The `assign` brief's Scope line says "One PR per repo; one commit per step." (a872): a change ships as one pull request in each repo it touches, never a PR per part.

### Removed

- The inbox's "Red on the default branch" part no longer watches the constitution's `fleet-drift.yml` and `validate-cascade.yml` (a1542). crunchtools/constitution#227 deletes both with constitution v1, and every sweep would then list two unreadable workflows. The part is the one GraphQL query over default branches; the two REST requests are gone.

### Fixed

- Auto-merge is armed only where the base branch requires status checks, read from its rulesets and its classic protection (#257). On a base with none, auto-merge would merge an agent's pull request at once, unreviewed: `publish.py` and the fix round now leave it open for a person and say why on the pull request.

- A publish now refuses a staged `.python-version`, `.python-versions` or `uv.toml` at any depth, any change of a file's mode, and a change to `tool.uv` in any `pyproject.toml`, the rule set sdlc's relock already refuses (sdlc#195), so a patch can no longer slip them past `staged_refusal` (#263).

- The app's bot is trusted under its real login, `ashigaru-crunchtools-com[bot]` (GitHub id 340727104; a1409). The image set `ASHIGARU_FORGE_AUTHORS_GITHUB` to `ashigaru-crunchtools[bot]`, a login GitHub does not have, so the Desk sweep listed the app's own release PRs as outsiders in NEEDS YOU instead of queuing them. The scripts' defaults carried the same wrong name: commits now go out as `ashigaru-crunchtools-com[bot]` with its `340727104+` noreply address, a review result finds its earlier comment to update, and the `--bot` defaults of `findings.py`, `release.py`, `release_publish.py` and `sweep.py` name the app `ashigaru-crunchtools-com`.

- A closed subject drops off the sweep's outsiders (a1409). A run no longer lists an outsider's subject the search finds closed, and removes it from the earlier runs' lists, so NEEDS YOU stops showing PRs and issues already closed.

- `ashigaru wrap` (and `desk_wrap`) no longer records `cleared` when the /clear never reached the seat's pane (a1385, #261). The `cleared` stage now requires the item's seat to have started a session since it took the item, which every landed /clear does through its SessionStart hook (the seat's epoch is past the item's and it names a session). Until then it is 409 `not-ready` ("the /clear has not landed") and the item stays `wrapping`, `--force` included: `--force` still skips the CC-DONE and idle checks, and passes the clear check only for a seat that cannot show it, one that is missing or never registered a session, or an item recorded before 5.0. An item `POST /v1/items` records on a seat now takes that seat's epoch, as a `PATCH` move to one already did, so it is not left in that last case. A forced close without the clear ends the seat's session, so a seat back from a lapse in its old context is fenced out (`stale-session`) instead of taking new work that the late /clear would then block. Before, a wrap after a /clear that never fired, or a forced one, closed the item and freed a seat that still held the old context. The skill's wrap step says so; its pane recipe already falls back from the claude-agent socket to the default `dev` session, which is where every Dolza and Exedore Max seat runs today.

- A fix round pushes with `git push --force-with-lease=<branch>:<head> origin HEAD:<branch>`, where `<head>` is the pull request head the round collected its findings and checks on (a1109). A branch that moved since then is refused: the round pushes nothing and answers nothing, and the push that moved it starts a fresh round on the new head. The round also yields, before applying anything, when the branch it checked out is no longer that head, so a patch that conflicts with code the agent never saw no longer hands the PR to a person; and a round with no patch checks the remote head before it answers a finding. Before, a plain push could land a fix written against code the agent never saw. The fleet CI design (sdlc `docs/marketplace-free-ci.md`) requires the leased push, and sdlc's write step calls this script.

### Security

- The code and fix publish jobs refuse a patch that touches CI or gate configuration, not only `.github/` (a1072). The check runs after `git apply --index` on what git staged against HEAD, so a quoted path, a rename, a binary diff or a diff prefix setting hides nothing. Refused: `.sdlc/`, `.semgrep/`, `.gourmand-exceptions.d/`, `.specify/memory/constitution.md`, the root `AGENTS.md`, `CLAUDE.md` and `.gemini/styleguide.md`; any file named `gatehouse.toml`, `gatehouse-findings.toml`, `.gatehouse-ignore`, `gourmand.toml`, `gourmand-exceptions.toml`, `gourmand-patterns.toml`, `gourmand-audit-ledger.toml`, `sdlc.toml`, `lychee.toml`, `.semgrepignore`, `.hadolint.y*ml`, `.markdownlint*`, `.gitignore`, `.ignore` or `.gitattributes`; a symlink onto any of them or out of the tree; and any change to `pyproject.toml`'s parsed `tool.sdlc`, or a pyproject that no longer parses. The refusal names what it hit. `[tool.ruff]` per-file-ignores and coverage `fail_under` stay open by design (docs/authority.md).

- `examples/ashigaru.yml` audits clean under zizmor (a860). Its `issue_comment`, `workflow_run` and `pull_request_target` triggers were dangerous-triggers highs in every enrolled repo once constitution 1.58.0 began running zizmor; each now carries an inline `zizmor: ignore[dangerous-triggers]` with the reason it is safe: the router checks out nothing, and the only jobs that check out code act on this repository's own `ashigaru/` branches. The events are unchanged. This repo's Gatehouse callers carry the same.

## [5.3.0] - 2026-11-21

### Added

- A Fedora 45 RPM. Each release now attaches `ashigaru-X.Y.Z-1.fc45.noarch.rpm` (Python 3.15) next to the fc43 and el10 ones, with the `ashigaru-desk` and `ashigaru+desk` subpackages and the source RPM. CI runs the test suite on Fedora 45's Python 3.15 against `uv.lock`; it passed with no code change.
- The Desk treats Renovate's PRs (`renovate[bot]`) as it does Dependabot's
  (a852): not queued on first sight, never listed under NEEDS YOU as an
  outsider, and one still open `ASHIGARU_DEPENDABOT_AFTER` (a day) after it was
  opened is queued `auto` on exedore-max: "Land or close Renovate <key>".
  Renovate opens a PR a week after a release and automerges it when green, so
  one still open is stuck. The backfill mark is now `sweep-bot-backfill`, so the
  first run reads old runs' outsiders back once more and records any Renovate PR
  they listed.

## [5.2.0] - 2026-11-21

Upgrade note: deploy the Desk before the clients. `ashigaru assign --task` now
sends `assign` with the create, which a 5.1.0 Desk answers 422, recording
nothing. There is no fallback to the old two requests: it would bring the race
back.

### Fixed
- `assign` no longer writes over a claim it did not read (#245, a843):
  `POST /items/{id}/assign` is 409 `taken` for an item another seat holds unless
  the caller names the version it read (`If-Match`, `--if-version`,
  `if_version`), and no version takes Scott's held item (409 `held`) or one
  being wrapped (409 `wrapping`); with the version the item moves and, if it
  was `assigned` or `working`, the losing seat's session is ended, so its next
  request is 409 stale-session.
  `POST /items` takes `assign: {seat}|{lane}|{}` and records and assigns in one
  transaction, so the item is never seen `queued` and a refused assign records
  nothing; `ashigaru assign --task` and MCP `desk_assign` with `record` use it
  (`desk_assign` refuses `if_version` with a record), and the "recorded aN, not
  assigned" outcome is gone.
- The `stop` hook, answered 409 stale-session, prints the stale notice on stderr
  and exits 2, which tells the model before it stops, except on a Stop with
  `stop_hook_active` or when the Desk names a newer session.

## [5.1.0] - 2026-11-20

### Changed
- The seat-side CLI keeps no local state (a837): `~/.local/state/ashigaru/epoch`
  and `task-session` are gone, so a seat whose `~/.local` it cannot write (podman
  makes it root's as the parent of a bind mount) no longer goes `missing`. Every
  request names its Claude Code session as `X-Ashigaru-Session`, a hook's from
  its event, the CLI's from `CLAUDE_CODE_SESSION_ID`, and the Desk fences on that
  alone, taking the epoch from the seat's row; `X-Ashigaru-Epoch` from a 5.0
  client is still honoured. The Desk keeps a seat's task from its session's
  first typed prompt (startup now drops the last one's, as /clear did), and
  `hook next` tells a newer session taking over from an ended one by the
  `session` a stale-session 409 now carries.
  Deploy the Desk before any 5.1 client: a 5.1 client sends no epoch, which a
  5.0.1 Desk refuses as a stale session.

### Fixed
- A session the Desk ended after its lease lapsed is fenced out by its session
  id too: ending it clears the seat's `session_id` as well as moving the epoch,
  and migration 13 clears the id of every session a 5.0 Desk ended.
- A usage report no longer writes a registered seat's `session_id`: one naming
  another session than the seat's is 409 `stale-session` from anyone, and a
  seat's own whose header and body sessions differ is refused.
- `ashigaru` outside a seat's session (no `CLAUDE_CODE_SESSION_ID`) says so on a
  stale-session refusal.
- A sweep test no longer fails once its fixed timestamp is a day old.

## [5.0.1] - 2026-11-20

### Fixed
- An idle seat, and Josui Prime while it works, stay on the board instead of
  showing `missing` (a831). `ashigaru hook next` no longer exits when the Desk
  says the seat cannot take work (a seat outside autodispatch, no lane, a
  refused key): it checks in every 3 minutes, inside the 10-minute idle lease,
  and exits only to hand over a brief or on a stale session. The Desk renews a
  seat's lease on any authenticated request from the identity the seat is named
  for, so Prime's CLI calls on its admin key count, where only a `seat` key's
  own reports did; a request from an ended session still renews nothing.

## [5.0.0] - 2026-11-20

### BREAKING
- Seats have sessions, epochs and leases. A seat registers each session with
  `POST /v1/seats/{name}/session`, and every request it makes carries
  `X-Ashigaru-Epoch`, and each hook its Claude Code session as
  `X-Ashigaru-Session`; one from a session the Desk has ended, or another
  session's hook on the seat, is 409 `stale-session` and changes nothing. A
  seat is `missing` (never picked or assigned) when its lease is not live (10
  minutes idle, 60 mid-turn), where it was "no write for 24 hours"; that alone
  keeps its session and its work. A seat that never registered a session (a 4.x
  seat, epoch 0) is still served without an epoch, and its first resume adopts
  its session and keeps its work; once it has registered one, a REST request
  without an epoch is 409 `stale-session`. MCP tool calls name no session and
  are not fenced.
- Rollout: the Desk and Prime's skill together, then the seat images
  immediately; a seat on a 4.x image is refused once its first 5.0 session
  registers. Rolling back to 4.3 keeps migration 12's unique index, so a 4.3
  reopen or seat change onto an occupied seat is a 409; leases recorded under
  5.0 are stale on the roll forward, so every seat is `missing` until its next
  request.
- Seat occupancy is derived. A seat holds at most one open item, and its row's
  `status`, `item` and `owner` are recomputed from that item on every item
  write. An admin `PATCH /v1/seats/{name}` that would change one of them is 409
  `derived`: assign, claim, update or wrap the item instead.
- `desk_wrap` and `desk_report` take their body as `fields` (a WrapUp or a
  Report object), not as loose arguments.
- Migration 12 changes stored rows: it drops the seat of queued and proposed
  items, and where a seat held several open items keeps the one its row named
  (else the newest) and requeues or unseats the others, each with an event from
  source `migration`: Josui's `assigned` or `working` item goes back to the
  queue, any other goes `blocked` with the reason, under NEEDS YOU.

### Added
- PRs are linked by construction. A brief now tells the seat to branch
  `fix/aN-<short-slug>` (the gateways take only typed prefixes) and end the PR
  body with `Ashigaru-Item: aN`. Intake, webhook and sweep alike, links a
  writer's PR to the open, pr-less item in its repo that it names (trailer, else
  a head branch `aN-` or `aN/` after one type prefix or none, else `(aN)` in the
  title or body) and inserts no item. A PR an item already names never queues
  another. A writer's PR that names nothing while a seat holds an open pr-less
  item in its repo is recorded with `unlinked_at` and listed under NEEDS YOU as
  `unlinked` until `ashigaru update aN --pr <url>` names it.
- Versioned writes. Items carry `version` (their last event's seq), and PATCH,
  report, file, wrap, assign and claim take `If-Match: <version>`, answering
  412 `version` when the item moved. The CLI takes `--if-version N` on update,
  report, wrap, assign, claim and file, prints the Desk's reason and the item
  as it now stands, and exits 1; item tables show VERSION. The MCP tools take
  `if_version`.
- 409 and 412 bodies carry a `code`: `stale-session`, `busy`, `held`, `unseen`,
  `no-lane`, `missing`, `derived`, `not-ready`, `version`.
- A seat's turn starting on Josui's item still `assigned` moves it to
  `working`. When that turn is Scott's first typed prompt instead, the item goes
  back to the queue and the seat becomes his, with a new manual item.
- NEEDS YOU lists blocked items no seat holds, such as one cleared before its
  wrap.

### Changed
- `session-start` registers the session and writes the epoch to
  `~/.local/state/ashigaru/epoch`; on a 4.x Desk it falls back to the old PATCH,
  and on a stale resume it prints a notice on stdout. `next` retries `busy` and
  `held` with backoff instead of stopping, wakes the seat on `stale-session`
  (silently stops when a newer session superseded it), and stops on any other
  409 as before.
- Startup and `/clear` end the seat's previous session: Josui's `assigned` or
  `working` item leaves the seat `blocked`, any other state as it stands; a
  wrapping item stays for `wrap`; Scott's manual item is wrap-cleared on clear
  and left open and seatless on startup. A resume of the seat's current
  session keeps its epoch and its work however long it was idle. Reconcile ends
  a session whose lease ran out a day ago (`STALE_SEAT`, counting no silence
  from before the Desk came up) and requeues Josui's `assigned` and `working`
  items.
- Assign never picks a missing, held, busy or mid-turn seat; naming a missing
  one is 409 `missing`. Moving an item to another seat takes that seat (409
  `busy`, 409 `unseen`) and frees the old; a move to queued or proposed frees
  the seat, and giving a queued item a seat makes it `assigned`.
- An item `next` handed a seat that is still `assigned` after 10 minutes goes
  back to the queue. An item Josui assigned is never handed back.
- Intake judges a delivery against the row as it was; one that moved before it
  applied is rolled back and judged again, up to 3 times, instead of dropping an
  approval. An older delivery by the forge's `updated_at` no longer rewrites the
  item's source title, labels, state or ref.
- The ledger importer keeps a seat on one open item; a later line that would seat
  a second leaves the name in `extra.ledger_seat`.

### Removed
- The sweep's `(aN)` LINK block; intake links PRs for the sweep and the webhook.

## [4.3.2] - 2026-11-20

### Fixed
- A brief the Desk hands a seat on autodispatch now ends with the standing
  limits a hand-written brief carries: don't merge, tag, release or deploy;
  don't message other seats; fan out with Sonnet subagents; report DONE or
  BLOCKED to Josui Prime with Filed and Learned lines; run /cc seat when
  asked; answer Gatehouse findings in the triage format. Before, a seat given
  a Desk item merged and released it itself.

## [4.3.1] - 2026-11-20

### Fixed
- A seat cleared at the end of an auto wrap now gets its next item. The /clear
  lands before `ashigaru wrap` closes the item, so the seat's `next` hook found
  it busy, took the 409 as final and never asked again. The Desk now answers
  204 while the seat is idle and busy only with an item at wrap stage
  `wrapping`, and the hook claims once the item closes; a wrapping seat still
  mid-turn gets the 409 as before.

## [4.3.0] - 2026-11-19

### Changed
- The sweep no longer lists Dependabot PRs under NEEDS YOU as outsiders. It
  records them as subjects, reads them back every run while open, and queues
  one still open `ASHIGARU_DEPENDABOT_AFTER` seconds (a day) after it was
  opened as an `auto` exedore-max item: "Land or close Dependabot <key>". Old
  runs' Dependabot outsiders are read back once and dropped from NEEDS YOU.
- A brief handed to a seat carries the item's `done_when`, `ref`, `repo` and
  `note` when set, not only its task.

### Fixed
- A seatless item nobody has started (`manual` and still `queued` or
  `proposed`, such as a held PR) now closes when its subject or PR merges or
  closes, as a seatless `auto` one did; before, it stayed queued.
- A typed prompt on a free seat that still carries an open `manual` item (an
  imported one, or one left `blocked`) takes that item back instead of opening
  a second one.
- The prompt-submit hook no longer takes a scheduled task's prompt (CronCreate,
  `/loop`, a routine) for the session's first typed prompt. Claude Code submits
  those bare, so the hook looks for the `scheduled_task_fire` entry it writes
  to the transcript.

## [4.2.0] - 2026-11-19

### Added
- `ashigaru work` with no flags is the seat board: one GET of `/v1/status`,
  three sections (On the seats, Needs you, Changed since you looked) in one
  column layout, one line per row. `--markdown` prints Markdown tables fitted
  to the terminal, with state marks and OUTCOME linked to GitHub or RT;
  `--wide` shows every column. `--all`, `--since` and `--advance` run the
  round as before. Board rows carry pr, done_when, check_after and step;
  NEEDS YOU rows carry task, outcome and since.
- `POST /v1/changes` takes `{"until": N}` and acks no further than that
  event, so the board acks only the changes it printed.
- The Desk hands out work itself. `POST /v1/seats/{name}/next` claims the
  oldest queued auto item in a free seat's lane whose `after` items are done,
  long-polling up to 90 seconds, and returns the item and its brief.
  `ashigaru hook next`, on SessionStart (startup, clear) as an async
  `asyncRewake` hook, waits on it and wakes the idle seat with the brief by
  exiting 2. The Desk claims only for an idle seat, and the hook rides out a
  Desk restart with backoff, waiting up to a day. The `autodispatch` mark is
  the switch: nothing flows until an admin sets it to `on`.
- The Desk flags a busy seat that has gone silent (migration 11, `silent_since`):
  seat reconcile marks one with no write for `ASHIGARU_SILENT_AFTER` (an hour),
  after the Desk has been up that long, and the board lists it under NEEDS YOU as
  `silent`. Any write to the seat clears the flag.

## [4.1.0] - 2026-11-19

### Added
- Seat reconcile (migration 10): at startup and every 5 minutes, `serve` ends a
  seat turn active past `ASHIGARU_TURN_MAX` (3 hours) with no write for 10
  minutes (counted from no earlier than the Desk's own start, so a restart after
  an outage spares live turns), marking `turn_reconciled_at`, and drops the task
  of a seat idle a day with no hold of Scott's. A hold of Scott's on a seat
  silent for a day shows under NEEDS YOU as `stale`; it is never closed for him.
- `ashigaru changes [--since T] [--ack]` (`GET`/`POST /v1/changes`,
  `desk_changes`): what others changed since you last looked, each item once,
  last changed first, with who wrote it, the fields that moved and its NEXT.
  Each identity keeps its own `seen:<identity>` mark; `--ack` moves it, only
  forward. `status` lists the same under CHANGED SINCE YOU LOOKED without
  moving it.
- Outcomes: `create`, `update` and `assign` take `--outcome <id, RT#N or issue>`
  (found or recorded as an outcome) or `--outcome-text "<instruction>"` for
  Scott's one-off instruction with no ticket (MCP and REST: `outcome`,
  `outcome_text`); either sets `parent`. A review or fix-up of a story's PR
  inherits the story's outcome. An outcome is never a work row: it closes
  itself once all its stories have. A PR or blank instruction text is refused.
- `ashigaru work` shows exactly WORK, TIME, SEAT, STATE, OUTCOME, TASK, NEXT,
  grouped by outcome with groups needing Scott first and work serving none
  (`-`) last. STATE carries the mode (`manual · blocked`; auto bare); NEXT is the
  one next step, folding in the blocker, `landed: wrap it`, `overdue since
  HH:MM` and a PR's red CI. `ashigaru status` leads with OUTCOME, then MODE.
- A task, never cut, now word-wraps inside its own column to fit the terminal
  (120 columns when there is none); the other cells stay on the row's first
  line. NEXT takes the width left and is clipped only when the row overflows.

- Server-side sweep: with `ASHIGARU_FORGE_TOKEN_GITHUB` and
  `ASHIGARU_FORGE_ORG_GITHUB`, `serve` re-reads every open item's subject and
  PR, searches the org for updated subjects (queuing only members' and trusted
  authors', listing others' as outsiders for Scott), links a writer's PR that
  names `(a676)`, and settles items, at startup, every `ASHIGARU_SWEEP_EVERY`
  seconds (600) and on request. It never writes to GitHub; the token now also
  needs issues and pull requests read access and the search API. Runs are
  recorded in `sweeps` (migration 9). One runs at a time under a renewed
  60-second lease, so a run killed by a restart frees it within a minute; a run
  that finds a live lease is recorded as skipped, and the timer retries.
- `GET /v1/sweep`, `POST /v1/sweep` (admin), `ashigaru sweep [--run]`, MCP
  `desk_sweep`, and a sweep line on the `ashigaru status` board.
- Subjects (migration 8, `GET /v1/subjects/{key}`): the forge's own state of
  each issue and PR, from the webhook, now also `pull_request_review`.
- Items carry `pr` (`--pr`, `--clear pr`; a seat may set it) and server-set
  `landed_at`.
- The Desk settles items on delivery (and in `work`/`status`): seatless auto
  items close when their subject merges or closes and requeue on reopen; seat
  and manual items only get `landed_at`.
- `ashigaru status` (`GET /v1/status`, MCP `desk_status`): the board a person
  reads. Busy seats with their whole task, free and missing seats, `X of Y up,
  Z open`, and NEEDS YOU: idle manual seats with their question, Scott's
  blocked manual work and subjects held for approval.
- Seats carry `waiting_on`, the last thing they asked, captured by the `stop`
  hook and dropped on a new turn or `/clear` (migration 7; a seat may PATCH it).
- In `agents` and `work`, ITEM is now WORK and FOR is now TIME, TASK is never
  clipped, and the tally reads `N of M up, K open`.

### Changed

- The `/ashigaru` skill's round reads the Desk instead of panes and GitHub:
  an overdue item is judged by its seat's TURN and SEEN, `landed: wrap it` is
  wrapped, `changes --ack` gives the deltas between rounds, and `queue` no
  longer re-reads issues the Desk already closed (only an RT ticket is checked).
- Intake (webhook and sweep) no longer queues a subject authored by a bot
  that is not a trusted author (dependabot, say); it used to be held.
- Promote signs the image with the fleet cosign key (`sign: true`), because
  bootc hosts are moving to trust only signed `quay.io/crunchtools` images
  (crunchtools/rhel10-bootc-server#47).

### Changed
- Gatehouse triage gets `review_result` from the review job, so a pull request
  whose review died before posting anything is held instead of passing.
- The constitution's workflows are called at `@v1`, the major tag each release
  moves (XV rule 5, constitution 1.45.0), and `Inherits:` is v1.51.0: that tag
  alone is the version this repo is judged by, so the repo stops sitting
  releases behind. `container-release.yml` was pinned at v1.41.0 and the other
  three at v1.46.0. The container job also grants `issues: write`, so a failed
  weekly rebuild opens an issue (constitution 1.51.0) instead of only warning.
  A `v*` promote now also refuses an image whose `version` label names a
  different release of this repo (constitution 1.50.0); this image sets no
  `version` label, so the check is inert here.

### Fixed
- Publishing a release no longer leaves a red Container run. `major-tag.yml`
  moves `v4` on every release, `container.yml` ran on it, and promote refused
  it with "tag 'v4' is not vX.Y.Z" (most recently run 44427128848). The push
  trigger is now `v*.*.*`, which the major tag does not match.
- Every timed sweep failed with HTTP 422: GitHub's issue search refuses a query
  without `is:issue` or `is:pull-request`. The sweep now searches `is:issue`
  and `is:pr` separately, merges the hits, and when either is cut at the cap
  moves the mark only to the lower point the two reached.

## [4.0.2] - 2026-11-19

### Fixed
- `ashigaru wait <repo> <sha>` (and `desk_wait`) no longer says `success` while
  a check the target branch requires has not reported (crunchtools/ashigaru#215).
  The Desk reads the branch's required checks from GitHub (repo and org
  rulesets, and classic protection) and the commit's check runs and statuses;
  one that never started keeps the commit `pending`, one that failed fails it,
  and when they cannot be read the result is never `success`. Names match
  exactly, and a check required from an App (`integration_id`, `app_id`) counts
  only that App's runs. At its timeout,
  `wait` prints `pending: <names>` and exits 1. New `--branch` (default the
  repo's). The Desk's GitHub token now also needs read access to metadata,
  checks and commit statuses.

## [4.0.1] - 2026-11-18

### Fixed
- Usage cost reported before billing was known is no longer lost (a355). The
  Desk keeps `session_booked_usd`, the part of the session's cost already in
  spend, and books the rest on the first report that carries billing; a late,
  lower report never rewinds it. Billing now comes from the seat's lane, else
  the report, else the row (an admin's report outranks the lane); the client no
  longer hardcodes a lane table or looks up its own seat on every post.
- The documented status-line wiring skips starting Python (~75 ms) while the
  session's throttle state file is under 30 seconds old (and runs it
  when the file's age is unknown or negative), and the docs say
  session tokens include cache reads, so they read in the millions.
- The catch-up's `reopened` is the delivery that took a subject from closed to
  open at the source, not every later delivery on an item closed on the Desk
  and open there (a374).
- `--advance` only moves the `sweep` mark forward, so a round that lost a race
  to a newer one never moves it back; `advanced` says whether it moved.
  `--since` with `--advance` is refused, since that round could move the mark
  past events it never read (a374).
- The record issues the sweep keeps (`ashigaru-inbox`, `ashigaru-releases`,
  `ashigaru-red`, `ashigaru-observe`) are never queued: the inbox and the red
  issue carry strangers' text and arrived trusted and `auto` as the bot's own
  issues; one queued before is held on its next delivery (a374).
- The CLI-to-MCP drift test compares choices on either side, required-ness of
  carried fields, nullability and defaults, and checks `docs/desk-api.md`'s
  tool names (a374).

## [4.0.0] - 2026-11-18

### BREAKING
- The hosted MCP tools are renamed to `desk_<command>` for each `ashigaru`
  command: `usage`, `agents`, `work`, `queue`, `outcomes`, `assign`, `auto`,
  `manual` and `wrap` are now `desk_usage` ... `desk_wrap`. The old names are
  gone; an MCP client calling them gets an unknown tool.
- `desk_wait` returns `{"result": ...}` around the item or the CI result, so a
  client reading `structuredContent` unwraps it.

### Added
- `ashigaru work` runs the whole check round in one call (a335): `GET /v1/work`
  returns the open items, every seat with `N of M up, K items open`, the queue
  with `waits_on`, and a GitHub catch-up from the org webhook's intake after
  the `sweep` mark (`new`, queued or held, and `reopened`), so Prime runs no
  `gh` sweep. `--advance` (admin, `POST /v1/work`) moves the mark to the last
  event the round covered: events are numbered in commit order, so a round cut
  at 1000 reads on next time and a delivery committed mid-round is the next
  round's. `--since` reads from a time. The check table stops at 1000 rows
  (`truncated`).
- `ashigaru claim` and `ashigaru file`, the CLI side of the seats' MCP tools.
- `tests/test_skill.py` fails when an MCP tool drifts from its CLI command: in
  name, in arguments (a carried model's fields too), their types, choices and
  whether each is required; or when a doc names a tool that does not exist.

### Changed
- `desk_work` returns the round; `desk_get` takes `subject_key` or `ref`;
  `desk_assign` takes a `record` (`assign --task` and its fields) to record
  the item first; `desk_wait` takes an `item_id` as well as a `repo` and `sha`.
- Desk intake trusts the accounts in `ASHIGARU_FORGE_AUTHORS_<FORGE>` as
  authors of their own issues and PRs (the image sets
  `ashigaru-crunchtools[bot]`), so Ashigaru's own issues are queued, not held,
  as the old `gh` sweep recorded them; their lane labels approve nothing.
- `ashigaru work` and `GET /v1/check` list only open items: `done` rows that
  were never wrapped (old imports) no longer show without `--all`.

## [3.4.0] - 2026-11-18

### Added
- `ashigaru --version` prints the installed package version and exits 0 (#206).
- `ashigaru hook statusline` (a328): run from a seat's status line, it posts
  the model, context, session tokens and running cost to
  `POST /v1/seats/{name}/usage`, so `ashigaru usage` and its billing table show
  real numbers. Billing follows the seat's lane. At most one post per 30
  seconds per session, state on tmpfs, never any output.

### Fixed
- A narrow `single_use_helpers` exception for `CIWaiter._ask`, `_poll`'s twin.
  The existing `_poll` entry only covered `_ask` because Gourmand ignored its
  `pattern` and suppressed the whole file; Gourmand is about to honour `pattern`
  (crunchtools/gourmand#43).

## [3.3.0] - 2026-11-18

### Fixed

- Desk intake: a PR trusted because its author writes now records `approved_head` too, so a push by anyone who may not write (a collaborator on the writer's fork) holds it like an approved PR; once held, only a maintainer's approval restores it, not the author check. A writer-authored PR queued before this release has no head on file and is held on its next delivery.
- Desk intake: a held PR records `held_head`, moved only by a writer's push from it, and the author-check retry trusts the PR only at that head. A non-writer's push to a held PR, or a delivery without a head, no longer lets a later successful author check trust content nobody vouched for.

### Changed

- Desk intake approval (#196): a PR's approval is tied to its head commit, and any delivery at another head holds it again unless it is a writer's push from the approved head; a judgment made against a row that changed before it was applied grants nothing; a writer removing the approved `lane:` label holds it again; a held item's author is asked about again on each delivery, so a timed-out permission check is retried; and a hold or lane Josui set wins over a maintainer's label, which is then recorded only. Withdrawals are recorded under `extra` as `held_by`, `held_at` and `held_for`.

## [3.2.0] - 2026-11-18

### Added

- The `/ashigaru` Claude Code skill (a261) moves here from josui-skills, rewritten for the 3.1.0 CLI: the stopgaps for its old gaps are now `create`, `update`, `report`, `get`, `list` and `mark` calls, and it has a section for every CLI command, `hook` included. The `ashigaru` RPM installs it at `/usr/share/ashigaru/skills/ashigaru/SKILL.md`, and a user links that directory into `~/.claude/skills` (`docs/desk-cli.md`); `packaging/smoke.sh` checks it is installed. `tests/test_skill.py` fails if the skill's commands (headings, argument-hint, description, mcp actions) differ from the CLI's in either direction, or if any command line in the skill does not parse.

## [3.1.0] - 2026-11-18

### Added

- The `ashigaru` CLI closes the gaps the `/ashigaru` skill hit (a253): `create` records an item without assigning it, with `subject_key`, and on a taken key or id prints the item holding it; `assign --task` takes `--subject-key` and prints the item it recorded when the assign is refused; `get` finds an item by id, `subject_key` or ref; `list` filters by several states, `subject_key`, `ref`, `learned` and `memorized`; `update` sets and clears fields; `report` is the CLI's `desk_report`; `wait <repo> <sha>` long-polls `GET /v1/ci/wait`. Desk: `GET /v1/items` takes those filters, `GET /v1/queue` and `POST /v1/items/{id}/wrap` move `queue`'s `waits_on` and `wrap`'s CC-DONE and idle checks to the server so the CLI and MCP give one answer, the MCP gains `desk_create`, an admin may set `filed_by`, a 409 on a taken `subject_key` names the item holding it, and `GET /v1/seats` marks `missing` seats, including seat identities that never checked in. A `learned` of `none` is no Learned line on every route, and the queue view says when it was `truncated`. `ashigaru mark <name> [--set VALUE]` (MCP `desk_mark`, `GET`/`PUT /v1/marks/{name}`) keeps a named watermark on the Desk, such as how far the sweep reached, replacing the ledger's `{"swept": ...}` line; migration 5 adds its table.
- The Desk's webhook receiver (a236): `POST /webhook/<forge>` (`/webhook/github`), the one path the internet reaches. Each forge adapter (`src/ashigaru/desk/forges/`, GitHub first) verifies its own signature against that forge's secrets, timing-safe; anything else is 401 with nothing echoed. Deliveries dedupe on a digest of the forge, event and signed body (not the unsigned delivery id), in the same transaction as what they change, so a replay is a no-op. CI events (`workflow_run`, and `check_suite` from Apps other than Actions) become one normalized result per (repo, commit): status plus each check's name and verdict, a newer run always winning and, within one run, the newest forge time, so a late `in_progress` never undoes a `completed`. Issue and PR events upsert queue items on `subject_key` (`owner/name#N`): an issue a queued outcome, a PR a story, the task in the Desk's words and never the source's title. An item is claimable only when its author may write to the repo (GitHub's collaborator permission API, token `ASHIGARU_FORGE_TOKEN_GITHUB`), with `lane:<lane>` the lane hint, or once a writer approves it by adding a `lane:` label (recorded as `approved_by` and `approved_at`); anything else, including a writer's edit or reopen of an outsider's issue, is held, no lane and mode manual, for Josui; later deliveries refresh only the ref and `extra`, never Josui's task, lane or state. `GET /v1/ci/wait` and the MCP tool `desk_wait` long-poll a commit's result and return the moment its delivery lands, up to 90 seconds a call. Secrets come from `ASHIGARU_WEBHOOK_SECRET_<FORGE>` or its `_FILE` (one per line, for rotation), with the bare `ASHIGARU_WEBHOOK_SECRET` counting for GitHub; never the database or a log.

### Changed

- `wrap` means one thing in the CLI and MCP: `--stage wrapping` (MCP `stage: wrapping`) records that `/cc seat` was sent, and `cleared`, now the default on both, checks CC-DONE and an idle turn before it clears and closes, and refuses for a seat that never reported. The MCP `wrap` tool no longer clears without those checks unless `force` is passed, and the MCP `queue` returns `{queued, proposed}` with `waits_on`, as the CLI's does.

### Fixed

- `ashigaru-desk import` sets `subject_key` from each item's `ref`, so the Desk's 409 dedupe covers work the JSONL ledger already tracks and the first sweep after cutover does not queue it again. Only an open item gets the key, the newest where several share one ref; closed items stay unkeyed, and a key already set or held elsewhere is never touched. Every import runs this pass, so re-importing a Desk filled before this fix backfills it. `POST /v1/items` and `PATCH` store a ref sent as `subject_key` in the Desk's key form, through the same helper (`ashigaru.desk.model.subject_key`): a GitHub issue or PR URL or `owner/repo#N`, in any case, becomes `owner/repo#N` in lowercase; an RT URL or `RT #N` becomes `RT#N`. Any other key is stored as given.

## [3.0.0] - 2026-11-18

### Changed

- BREAKING: Ashigaru 3.0 adds the Desk, Josui's system of record for seat work, and moves the service's web stack (FastAPI, uvicorn) out of the base package into the `desk` extra. Anything that imported the web stack through a plain `ashigaru` install now installs `ashigaru[desk]` or the `ashigaru-desk` RPM. The reusable workflows move to `@v3`: `router.yml` and the workflows it calls name each other at `v3` and fetch their scripts there, and publishing 3.0.0 moves `v3`. The `v2` tag stays at 2.15.0, so an existing caller keeps running 2.15.0 until it is re-copied; re-copy `examples/ashigaru.yml` to follow 3.x.
- Desk `claim` fails closed on an item with no lane: no seat can claim it, and Josui sets its lane or assigns it directly (a232).
- `ci.yml`'s `sdlc ci` job no longer stops at `ASHIGARU_ENABLED`. It runs no model, and as a required check a skipped run counted as passed, which constitution v1.46.0 rejects. Its step now runs `.sdlc/bin/sdlc ci` alone.

### Added

- The Desk infers Scott's hold (a238): a seat with no item that reports its session's first typed prompt (turn active with a task) becomes busy and held, on a new manual item carrying that task, the way /agents ledgered untracked manual work; `/clear` or a wrap releases it, and the hold follows the item's mode. Seats still write only `turn` and `task`, so none can claim or drop a hold. Seats carry a computed `hold` (`free`, `busy-auto`, `busy-manual`), which `ashigaru agents` shows.
- The Desk core (3.x, `src/ashigaru/desk`): the item and seat models with every ledger field and state plus wrap-up, SQLite with numbered migrations, a REST API over items, the report contract, `desk_file`, seats, the `/agents check` view and identities, per-identity API keys (bearer header, SHA-256 at rest, minted by an admin, revoked by an admin or the owner) scoped so a seat writes only its own items, and an idempotent import of Josui's JSONL ledger. Dispatch: `assign` with seat-pick by lane, an atomic `claim` (desk_claim), seat usage and spend by billing source against limits, and the outcomes rollup. A seat cannot reopen or file under a closed item, nor change its seat row's lane, status, owner or item. Contract: `docs/desk-api.md` and `docs/desk-api.json` (a218).
- RPMs, built on GitHub (a231): `ashigaru` (the CLI and the Python package, no web stack) and `ashigaru-desk` (the service, with FastAPI and uvicorn), for Fedora 43 and EL10 (EPEL). `.github/workflows/rpm.yml` builds each target in a fresh container from `packaging/ashigaru.spec`, installs the RPMs in another and runs every command with `--help`, then attaches them to the release; pull requests that touch the package build and test without publishing. The service's web stack moved to the `desk` extra, and the package version is now `VERSION`'s.
- The Desk image, `quay.io/crunchtools/ashigaru` (a231): a Hummingbird Python base, uid 65532, read-only root, the SQLite file on the `/data` volume, `ashigaru-desk health` as its HEALTHCHECK. `.github/workflows/container.yml` builds, gates and promotes it through the constitution's `container-release.yml` (`:main` on the default branch, `:latest` and `:X.Y.Z` on 3.x tags); `packaging/container-test.sh` is the contract test. `ashigaru-desk serve` reads `ASHIGARU_DESK_DB`, `ASHIGARU_BIND`, `ASHIGARU_PORT` and `ASHIGARU_TRUSTED_PROXIES`; forwarded client address and scheme are believed only from a trusted proxy.
- The `ashigaru` CLI (`src/ashigaru/cli`), a client of the Desk API with the command set the `/ashigaru` skill and the MCP tools share: views `usage`, `agents`, `work`, `queue`, `outcomes`; actions `assign`, `auto`, `manual`, `wait`, `wrap`; tables by default, `--json`. Config from `~/.config/ashigaru/config.toml` (0600, refused when looser) or `ASHIGARU_URL` / `ASHIGARU_API_KEY` / `ASHIGARU_API_KEY_FILE`, which win; never a key in argv, https only (http to loopback), redirects not followed. `ashigaru hook session-start|prompt-submit|stop` replace the seat-state.json hooks: bounded at 2s, silent on stdout, exit 0 on any failure. `wait` polls the item with 30-60s backoff until the Desk has its CI callback. `httpx` is now a runtime dependency of the base package, so the `ashigaru` RPM carries it. Docs: `docs/desk-cli.md` (a229).

## [2.15.0] - 2026-11-17

### Changed

- Release tagging no longer stops when `ASHIGARU_ENABLED` is `false`. Switching Ashigaru off skipped `release.yml` and `major-tag.yml` too, so a release pull request that merged afterwards was never tagged, and because a tag pushed with `GITHUB_TOKEN` starts nothing, `container.yml` and `publish.yml` would have stopped without an error (a194). The tagging now lives in a new reusable `release-tag.yml` with the gate `release.yml` carried, minus the switch; it mints the app token with `actions/checkout` and `actions/create-github-app-token` pinned by commit. `router.yml`'s release route calls it ungated, `release.yml` is now a thin call to it for callers copied at 2.13.1, and `major-tag.yml` moves `v2` with the switch off. No caller changes. Triage, code, fix, review and the sweep still stop at the switch.

## [2.14.0] - 2026-11-17

### Added

- A caller is now a thin router: `examples/ashigaru.yml` has one job that calls the new reusable `router.yml@v2`, passing Ashigaru's three secrets by name (not `inherit`, which would hand a moved `v2` every secret in the repository), subscribed to a superset of the events Ashigaru acts on (issues opened, labeled, reopened; issue comments; Gatehouse `workflow_run`; `pull_request_target` opened, synchronize, closed; `workflow_dispatch`). The router picks triage, code, fix or release with the same gates the caller carried, and anything else ends in a `Nothing to do` job with no permissions and no secrets. Ashigaru gaining a job no longer reaches nobody until every repository re-copies its caller, which is how 2.13.1's `release` job missed the fleet (a167). Re-copy `examples/ashigaru.yml` once, after 2.14.0 is out: before `v2` carries `router.yml` a re-copied caller fails to start. An old caller keeps working as before. Each ignored event (a comment, a push) costs one short runner job. The concurrency group now carries the event name, so a burst of ignored comments or pushes cannot replace a routed run that is waiting its turn.

## [2.13.1] - 2026-11-17

### Fixed

- A release pull request is published the moment it merges, not at the next hourly sweep. Only the sweep published, so in auto mode the release pull request merged itself minutes after the sweep opened it and the tag waited up to an hour. Gatehouse 0.26.0 merged at 09:07 and was tagged by hand at 09:35 (developer 1.14.0 the same), and in between every Gatehouse review failed because master already pinned the 0.26.0 image (#166). The caller now runs a new reusable `release.yml` on `pull_request_target: closed`; it tags the merge commit with the app token, so `container.yml` and `publish.yml` start. Re-copy `examples/ashigaru.yml` to get it; until then the sweep still publishes.

## [2.13.0] - 2026-11-12

### Changed

- The code agent can report a fix as `partial`. Its commit and pull request then say `Refs #N` instead of `Closes #N`, and the issue is labeled needs-human with what is left, so a merge no longer closes an issue the fix itself says is unresolved (mcp-systemd#59).

### Fixed

- Ashigaru formats the Python files a patch touched with the repository's ruff (pinned to python-sdlc's 0.17.1) before it commits, in both the first publish and fix rounds. It commits on a runner where no hook runs, and CI's `sdlc ci` has no ruff step, so constitution#130 merged unformatted.

## [2.12.0] - 2026-11-10

### Changed

- The reusable workflows no longer declare or pass the `ASHIGARU_APP_ID` secret. It was dead plumbing: every token is minted from the `ASHIGARU_CLIENT_ID` variable and the `ASHIGARU_APP_KEY` secret, and nothing read the App ID. `code.yml`, `review.yml` and `fix.yml` drop its `required: true` declaration, so a caller may stop passing it; passing it stays a harmless warning until the fleet is swept. `ASHIGARU_APP_KEY` is unchanged (RT#1555).

## [2.11.3] - 2026-11-08

### Fixed

- A fix run no longer goes red when its pull request merged while the findings step was waiting for checks. The step looks at the pull request again after the wait and, if it is merged or closed, reports `none` instead of letting the checkout fail on the deleted branch (#152).

## [2.11.2] - 2026-11-08

### Fixed

- A conflicted pull request keeps its fix rounds. The publish job rebuilt `ashigaru/issue-N` from the first patch alone, dropping every fix-round commit while keeping the description and round count, so the pull request described code it no longer held and arrived at needs-human with its rounds spent (acquacotta#222, #226; #147). It now rebases the branch's own commits onto the default branch first, and rebuilds from the fresh patch only when that conflicts. A rebuild rewrites the title and description to match and resets the round count.

## [2.11.1] - 2026-11-08

### Fixed

- A release GitHub refuses to tag says why in the record. The app cannot create a tag at a commit whose workflow files differ from the default branch's (that needs the `workflows` permission, which it does not hold, on purpose), so a release pull request that merged before a workflow change landed was listed as "the release step failed; the sweep log has the error" every hour (openclaw 1.1.3). It now names the tag and commit and says to publish it by hand.
- `VERSION` says 2.11.0. 2.10.0 through 2.11.0 were cut by hand without moving it, so the sweep's own release of this repository was refused: version 2.11.0 was stated in no tracked file.

- The code agent's hook run skips python-sdlc's `hooks-installed` check (`SDLC_SKIP=hooks-installed`). It asks whether a developer's clone has its git hooks, which a runner checkout never does, so it failed on every repository using python-sdlc ≥ 0.5. Both hook-failure passes went to the agent with nothing it could fix, and every pull request body ended with a note about a missing pre-push hook (acquacotta#221, #227).

## [2.11.0] - 2026-11-06

### Fixed

- The relock runs `uv lock --no-build` with a scrubbed environment. Resolution is not inert: `uv lock` builds the metadata of any requirement it cannot read statically — a source distribution, or a path or VCS requirement with `dynamic` fields — by calling that package's PEP 517 backend, which runs its `setup.py`. The patch being resolved is a model's work on text a stranger may have influenced, and the publish job holds the app token. `--no-build` makes uv refuse such a requirement instead of building it, and the lock command no longer inherits the token. A dependency with no wheel now hands over to a person, which is the right way round. Gatehouse raised this CRITICAL on #138, correctly, against a claim in #132 that resolution does not run build backends.

### Added

- A patch that changes `pyproject.toml` in a repository with a `uv.lock` gets the lockfile regenerated on the publish side (`uv lock` only, no agent shell) before the commit, in both the code and fix publish steps. A failed resolution, a missing `uv`, or a relock that changes any other file hands over instead of pushing. The code prompt tells the agent not to hand-edit the lockfile.

## [2.10.1] - 2026-11-06

### Fixed

- The publish job resolves its `uv` action again. 2.10.0 called `astral-sh/setup-uv@v10`, and that action publishes major alias tags only up to `v7` — `v10.3.3` exists, `v10` does not — so every `Code / Open pull request` job failed at "Unable to resolve action", which is the job that pushes the branch and opens the pull request. Now `@v7`, which is resolvable and is what the organization already calls elsewhere.

## [2.10.0] - 2026-11-06

### Added

- The fix agent collects a second kind of finding: unanswered inline comments, review bodies (including `changes-requested`) and pull-request comments from accounts with write access, plus comments added to the linked issue since the last round (as context). They get `fixed in <sha>` or a single question, never `not a bug`; a question sets `needs-human`. Accounts without write access, bots and Ashigaru itself are not findings.

- A repository with the topic `ashigaru-observe` is watch-only. Triage, code, fix, review, the sweep and release record what they would have done in one issue in that repository ("Ashigaru is watching", labeled `ashigaru-observe`) instead of labelling, commenting, pushing, opening a pull request or releasing. The inbox lists the records under `## Watching`, and the sweep closes the issue when the topic is removed.

### Fixed

- The fix agent is shown the lines around every failure marker in the whole failed-job log (`FAILED`, `error:`, `##[error]`, tracebacks and the like), with omitted lines counted inline, instead of only the last 150 lines. A log with no marker still gets its tail.

- A job the workflow author marked best effort no longer counts as a failure. `continue-on-error: true` still records the job's check run as `failure`; only the check suite concludes `success`, and the listings return that field as null. Both places that read it now ask for it: the fix agent's failed checks, and the red-branch sweep over the GraphQL rollup. A suite that cannot be read, a rollup with checks past the first page, and a `FAILURE` rollup with no contexts read all still count. `developer#7` was held open for a GHCR mirror push that cannot create an org package and had been made non-blocking on purpose, which is how a fleet learns to ignore its own alert.

- `uv` is on the publish runner of `code.yml` and `fix.yml`, pinned to the version inside the python-sdlc image so a regenerated lockfile and `uv sync --locked` use one resolver. The code agent still has no `Bash`: a relock belongs to the job that runs no model and already holds the write credential. Nothing relocks yet — this is the part of #132 that cannot be written from `scripts/`.

### Behaviour

- On existing enrolled repositories, with no opt-in, a maintainer's comments on an Ashigaru pull request are now answered by the fix agent in the next round. Previously they were ignored. Rounds still count against `max_rounds`.

## [2.9.0] - 2026-10-31

### Added

- A repository whose default branch is red gets one issue, labeled `ashigaru-red` and titled "Default branch is red", once the red head is more than an hour old. The sweep rewrites it when the failing checks change and closes it when the branch is green. openclaw was red for four days with only a line in the inbox to show for it.
- The inbox lists dependency-scan alerts (issues by `github-actions[bot]` labeled `security` and `dependencies`) open more than three days. The scan files them with the workflow token, which starts no workflow, and triage reads only what people wrote, so gatehouse#96 sat five days after its fix with nothing looking at it.

### Changed

- A release pull request with auto-merge on whose head has a failed check is listed in the inbox under "Pull requests Ashigaru handed over", and the releases record says "Blocked:" with the check named, where it said "Merges when its checks pass." mcp-metsuke#66 sat four days on one unanswered Gatehouse finding while the record said it would merge on its own.
- Failing checks are judged by the newest run of each check name, as a required check is, so a check that failed and passed on a later run is not reported as failing.

### Fixed

- A run that was still in flight when Ashigaru's own pull request merged no longer marks the already-closed issue `needs-human` ("fix no longer applies"); it does nothing.
- The documented lint-and-test command runs in `python:3.12` rather than `-slim`, which has no `git`, so four release tests no longer fail locally while passing in CI.
- The inbox and releases issues stay one issue each. A label listing that came back empty for an hour-old issue made the sweep open #114 and #115 beside #94 and #90, and every later run edited the newest, so #90 and #94 went stale under the weekend report. An empty listing is now asked again before an issue is created, the oldest open issue is the one edited, and any newer duplicate is closed pointing at it.

## [2.8.0] - 2026-10-20

### Added

- The inbox issue lists what Ashigaru fixed in the past seven days (issues labeled `ready-to-code` that closed as completed) and what it triaged in that time that is still open, so a fix and a verdict nobody acted on both reach the weekend report.
- The inbox issue has a last part, "Red on the default branch": each public repository whose default branch head has a failed or errored check rollup, with links to the failed checks, plus the constitution's `fleet-drift.yml` and `validate-cascade.yml` when their latest completed run failed. One paginated GraphQL query and two REST requests per sweep. It replaces the one check factory.crunchtools.com made that nothing else did. With nothing red it says "Nothing red."
- A fix commit and its pull request say "Reported by @login." when the issue came from someone without write access to the repository, so outside reporters get credit (mcp-trove#52 fixed mcp-trove#7 without naming its reporter). Bots and maintainers are not credited.

### Changed

- Only one sweep runs at a time. Kagetora now dispatches the sweep hourly from a Hermes monitor-mode job, because GitHub throttles the hourly schedule to every few hours; two overlapping sweeps would each start a full hour of fixes.
- The sweep has no GitHub `schedule` any more; Kagetora's Hermes job is its only trigger.

## [2.7.3] - 2026-10-16

### Fixed

- A fix round turns auto-merge back on after it pushes. GitHub turns auto-merge off when the branch is pushed, so every pull request that needed a fix round sat green and unmerged (mcp-gitlab#39).

## [2.7.2] - 2026-10-16

### Fixed

- The hourly sweep runs again. 2.7.1 checked `--retriage-before` as a date but left its default as an empty string, and argparse checks a string default too, so every scheduled run without the flag exited with "invalid cutoff value: ''".

## [2.7.1] - 2026-10-16

### Fixed

- Every triage verdict creates `ready-for-triage` and `ready-to-code` before its comment tells the reader to add one. Labels were created only on first use, so 43 of 62 enrolled repositories lacked `ready-for-triage` and 54 lacked `ready-to-code`, and the next step a triage comment gave failed with "label not found".
- Verdicts given before a triage fix can be revisited. A manual sweep run with `retriage_before` set to a date also queues issues Ashigaru labeled `triaged` or `needs-info` before it. Before, the label hid them from the sweep for good: mcp-pcloud#40, a bug labeled a feature before 2.7.0, never reached the code agent.

## [2.7.0] - 2026-10-16

### Changed

- Triage separates what an issue is from whether Ashigaru can fix it alone. The verdict has a new field, `needs_decision`, set when a maintainer must choose before code is written: several reasonable fixes, a change to an API, schema or visible behaviour, or production systems the agent cannot reach. Such an issue keeps its real category, is labeled `triaged`, and its comment says to answer the question and add `ready-to-code`. Before, the prompt told the agent to call anything involving a design choice a feature, so bugs were relabeled `enhancement` (rotv#770: a stale database flag on 612 places, filed as a bug, came back as "feature (60%)").
- A type label a person put on an issue wins. Ashigaru no longer adds `enhancement` next to a reporter's `bug`; it removes a type label it added itself when a person's disagrees, and replaces its own earlier label on re-triage.

## [2.6.0] - 2026-10-11

### Changed

- Repositories call the workflows at the major tag, `@v2`, and no longer at an exact release. Publishing a release runs the new `major-tag.yml`, which moves `v2` to it when it is the newest release of its major, and every enrolled repository runs that release from then on with no change of its own. Before, each release had to be re-pinned in every repository by a Dependabot pull request; three releases in one day left repositories one and two releases behind. Every release still has its own `vX.Y.Z` tag, so a release is undone by moving `v2` back. The reusable workflows fetch their scripts at `v2` as well. A repository on an exact pin keeps working until it copies the new caller file.
- Releasing Ashigaru no longer edits any pin: `VERSION` and the CHANGELOG are the whole release commit.

### Fixed

- A feature request with an open question was labeled `needs-info`, which took it off the list of work waiting for a maintainer's decision. After the fleet backlog was triaged, 44 of 48 `needs-info` issues were features. `needs_info` now holds back only bug-class work that Ashigaru would otherwise start; a feature is labeled `triaged` and its question stays in the summary.

## [2.5.0] - 2026-10-10

### Added

- Releases. A repository asks for them with a topic: `ashigaru-release-pr` or `ashigaru-release-auto`. Each hour the sweep finds enrolled repositories whose `CHANGELOG.md` has entries under `[Unreleased]`, no Ashigaru pull request open, and a default branch that has been quiet for 20 minutes. It reads the bump from the entries (`BREAKING` or `### Removed` is major; `### Added`, `### Changed` or `### Deprecated` is minor; anything else is patch) and opens `ashigaru/release-X.Y.Z`, which moves the entries under the new version and rewrites the old version on every line that states it. Once that pull request has merged, the next sweep tags `vX.Y.Z` and publishes the GitHub Release with the changelog entry as its notes. With `-pr` a maintainer merges the pull request; with `-auto` GitHub merges it when the required checks pass, unless the bump is above the repository's limit (`ashigaru-release-max-patch`, `-minor` or `-major`; minor by default). No model runs and no repository code runs. See [docs/release.md](docs/release.md).
- A releases record. The sweep keeps one issue in the Ashigaru repository, labeled `ashigaru-releases`: releases published in the last seven days across every enrolled repository, release pull requests that are open, repositories with merged work and no release (whatever their release mode), and repositories it could not release, with the reason.
- The inbox lists release pull requests that wait on a maintainer.

### Changed

- The fix agent does not run on `ashigaru/release-*` pull requests. A release pull request that fails its checks, or that stops merging, is a person's to look at; one that conflicts is closed and reopened from the current default branch.

## [2.4.0] - 2026-10-10

### Added

- The triage and code agents see the screenshots in an issue. Before the agent runs, `scripts/prompt.py` downloads the images from the issue body and from maintainers' comments to the runner and lists the files in the prompt; the agent opens them with `Read`. Until now an image reached the agent as a URL it had no way to open, so a report whose evidence was a screenshot came back `needs-info`. Up to five images of 5 MB each are kept, only from URLs GitHub serves, and only PNG, JPEG, GIF or WebP as judged by the bytes. An image in a comment from someone without write access is not downloaded. The agents get no new tool and no network.

## [2.3.0] - 2026-10-10

### Added

- Issues from people without write access are triaged. They get the same labels and summary as any other issue, but a bug-class verdict is labeled `triaged`, not `ready-to-code`: the fix starts only when a maintainer adds that label. The sweep queues outside issues from the backlog as well.
- First-pass review of outside pull requests. Each hour the sweep sends up to five open pull requests from outside contributors to the new `review.yml`, which leaves one comment for the maintainers: what the change does, a recommendation (merge, request changes, close), whether the base branch already has it, and whether it merges and passes its checks. The comment is updated when the contributor pushes. The fork's code is never checked out or run, no event a fork can fire starts the workflow, and nothing is labeled, merged or closed.
- An inbox. The sweep keeps one issue in the Ashigaru repository, labeled `ashigaru-inbox`, listing what waits on a maintainer across the organization: outside pull requests with Ashigaru's recommendation, outside issues with their category, pull requests labeled `needs-human`, and a count of `needs-info` issues per repository. It is edited only when the list changes.
- Type labels for every category with a meaning: `performance` and `question` join `bug`, `documentation` and `enhancement`, and a repository that lacks one gets it created.

### Changed

- `scripts/guard.py` returns a trust level (`maintainer`, `outside`, `none`) and takes `--stage`. Triage runs for `maintainer` and `outside`; the code agent runs for `maintainer` only. On an issue someone without write access wrote, only a maintainer adding `ready-to-code` vouches for it; before, any label from a maintainer did. When the sweep re-adds `ready-to-code` to an outside issue, the guard reads the label history and proceeds only if a person with write access added that label before.
- The caller file's header says where the switch, the author check and the branch check are enforced. Its jobs are unchanged apart from the pins.

### Security

- No agent can read its own environment. With `Read,Glob,Grep` allowed, `Grep` on `/proc/self/environ` returned the process environment, which holds the Claude token. Every agent step now passes settings that deny `/proc` and `/sys` to the file tools, and a test requires it.
- Agent-written text is cleaned before it is posted as a comment: anything shaped like a Claude or GitHub token is blanked, and mentions, HTML and Markdown links are made inert, since an agent that read a stranger's words may repeat them.

## [2.2.0] - 2026-10-10

### Changed

- The sweep runs hourly instead of nightly and has two limits instead of one. It queues up to 20 issues for triage per run, and starts up to five fixes per hour across the organization, less the pull requests Ashigaru opened in the past hour.
- Only a newly opened issue goes from triage straight to the code agent. An issue triaged from the backlog is labeled `ready-to-code` and waits for the sweep to start it, which is what holds coding to the hourly budget.

## [2.1.0] - 2026-10-10

### Added

- Conflict recovery. When two Ashigaru pull requests in one repository touch the same file, the second can no longer merge once the first lands, and nothing used to bring it back. The nightly sweep now finds Ashigaru's open pull requests that conflict with the default branch and sends their issues back to the code agent; the publish job rebuilds a conflicting pull request's branch in place instead of doing nothing. Rebuilds count against the sweep limit and skip pull requests labeled `needs-human`.

### Changed

- The sweep's app token now also asks for `pull-requests: read`.

## [2.0.1] - 2026-10-10

### Security

- The caller's `fix` job now requires the pull request branch to live in the same repository before any secret is passed to `fix.yml`. `fix.yml` already refused forks; the caller now shows it too, so a reviewer reading only the caller can see the boundary.

### Documentation

- Enrollment: say that permissions added after installation must be accepted by an organization owner, how to check, and that the sweep reaches only repositories the app is installed on.

## [2.0.0] - 2026-10-10

Ashigaru is rebuilt from scratch. Version 1 was an MCP server on a host that
worked a ticket when an operator told another agent to dispatch it; it opened
its last pull request in June. Version 2 is a set of reusable GitHub Actions
workflows that watch a repository's issues and fix the bug-class ones without
being asked. Nothing from version 1 is kept: no server, no container image, no
MCP tools.

### Added
- `triage.yml`: classifies a new issue. Bug, documentation and performance
  issues are labeled `ready-to-code`; features are labeled `triaged` and left
  for a maintainer; unclear ones get `needs-info`.
- `code.yml`: fixes a `ready-to-code` issue. The agent edits a checkout with a
  read-only token, the repository's pre-commit hooks run over the result on the
  same runner and failures go back to the same session (at most twice), then a
  second job on a fresh runner pushes `ashigaru/issue-N`, opens the pull
  request and turns on auto-merge.
- `fix.yml`: after each Gatehouse review of an Ashigaru pull request, answers
  every finding in its thread (`fixed in <sha>` or `not a bug: <reason>`) and
  fixes failed checks, for at most five rounds; then labels the pull request
  `needs-human`, turns auto-merge off and stops.
- `sweep.yml`: each night queues the five oldest untriaged issues across
  enrolled repos.
- `examples/ashigaru.yml`: the one file that enrolls a repository.
- Organization variable `ASHIGARU_ENABLED`: every workflow stops at its first
  step unless it is `true`.

### Removed
- The MCP server and all of its tools (`create_run`, `dispatch_worker`,
  `status`, `promote` and the rest), the worker container image, the preview
  deployer, the Matrix and webhook notifications and the Cockpit plugin.
- The `quay.io/crunchtools/mcp-ashigaru` and `mcp-ashigaru-agent-claude`
  images are no longer built.

### Changed
- The repository is renamed from `mcp-ashigaru` to `ashigaru` and moves from
  the MCP Server profile to Workflow Automation (constitution v1.23.0).

## [1.1.0] - 2026-10-10

### Added

- The four tools that only read (`status`, `list_runs`, `run_activity`,
  `run_log`) publish `readOnlyHint: true`. A gateway uses it to decide whether
  an invalid optional argument may be dropped or must refuse the call
  (crunchtools/constitution#35).
- Tests pin every registered tool into `READ_ONLY` or `WRITES`, and check that
  a read-only tool changes no file under the state directory and starts no
  subprocess. `run_build` is the control that trips both checks.

### Fixed

- `run_log` and `GET /api/runs/{run_id}/log` took the log name as a path:
  an absolute path or `../` read any file the server could. The name now has
  to resolve to a file directly inside the run directory.

### Changed

- Inherits constitution v1.22.0; the workflow pins and the pre-commit hook rev
  move with it.

- Constitution is now a v1.18.0 manifest: it holds only what is specific to
  this repo; fleet and profile rules apply by reference.
- Constitution validation is pinned to the inherited release via
  `.github/workflows/constitution.yml`.
- Dependabot auto-merges GitHub Actions minor and patch updates.

## [1.0.0] - 2026-09-20

First tagged release. This image has been running in production since
before it had version control; this release marks the current state as
the baseline going forward.
