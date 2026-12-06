"""Human tables for the views and actions. `--json` bypasses all of this."""

import re
import shutil
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from ashigaru.desk.model import size_label

Column = tuple[str, Callable[[dict[str, Any]], Any]]
TEXT_WIDTH = 60
# The check table has three free-text columns side by side.
NARROW = 40
NARROWER = 30
HOURS_A_DAY = 24
WIDTH = 120
"""A table's width when there is no terminal to measure."""
NO_TERMINAL = (WIDTH, 24)
"""shutil's fallback size, columns and lines, when stdout is no terminal and COLUMNS is unset."""
WRAP_MIN = 24
"""The narrowest a wrapped column gets, however wide the rest."""
CLIP_MIN = 12
"""The narrowest a clipped column gets to make room for a wrapped one."""


MARKDOWN = False
"""Tables as Markdown (`--markdown`), for a chat that renders them."""
WIDE_VIEW = False
"""`work --wide`: every column."""
CHANGED_SHOWN = 10
"""How many changed items the board shows."""
WAITING_SHOWN = 5
"""How many items each WAITING group shows."""
ACTS = {"scott": "Scott has to act", "prime": "Prime has to act"}
"""What a WAITING group's owner has to do, said in its heading: waiting on Prime means Prime has to
act, which the queue's waiting for a free seat is not (a2405)."""
QUEUE_TITLE = "QUEUED, WAITING FOR A FREE SEAT"

GITHUB_KEY = re.compile(r"^([\w.-]+)/([\w.-]+)#(\d+)$")
RT_KEY = re.compile(r"^RT#(\d+)$")
RT_TICKET = "https://rt.fatherlinux.com/Ticket/Display.html?id="


def outcome(row: dict[str, Any]) -> str:
    """OUTCOME: `python-sdlc#66` or `RT#1652`, a link in Markdown; a one-off outcome's name as is."""
    return linked(row.get("outcome_label"), "issues") or "-"


def pr(row: dict[str, Any]) -> str:
    """PR: `python-sdlc#67`, a link in Markdown."""
    return linked(row.get("pr"), "pull")


def linked(label: str | None, kind: str) -> str:
    """`owner/repo#N` as `repo#N` and `RT#N` as is, each a link in Markdown; anything else as is."""
    if not label:
        return ""
    if found := GITHUB_KEY.match(label):
        owner, repo, number = found.groups()
        short, url = f"{repo}#{number}", f"https://github.com/{owner}/{repo}/{kind}/{number}"
    elif found := RT_KEY.match(label):
        short, url = label, RT_TICKET + found.group(1)
    else:
        return label
    return f"[{short}]({url})" if MARKDOWN else short


SEAT_NAME = re.compile(r"^(.*\S) (\d+) - (.+)$")
"""A seat's name, `Dolza 2 - Vertex`: host, number, lane."""


class Whole(str):
    """A cell table() clips last: a task keeps the room the others leave, on one line."""


class Tail(str):
    """A cell table() keeps on one line and clips only when its row overflows: NEXT."""


def clip(value: Any, width: int = TEXT_WIDTH) -> str:
    text = "" if value is None else " ".join(str(value).split())
    return text if isinstance(value, Whole | Tail) or len(text) <= width else text[: width - 1] + "…"


def age(stamp: str | None, now: datetime | None = None) -> str:
    """How long ago a Desk time (`YYYY-MM-DDTHH:MM:SSZ`) was, as 45s, 12m, 3h05m or 2d04h."""
    if not stamp:
        return ""
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return stamp
    return duration((now or datetime.now(UTC)) - then)


def duration(span: Any) -> str:
    seconds = int(span if isinstance(span, int | float) else span.total_seconds())
    minutes, _ = divmod(max(seconds, 0), 60)
    hours, minute = divmod(minutes, 60)
    days, hour = divmod(hours, HOURS_A_DAY)
    if not minutes:
        return f"{max(seconds, 0)}s"
    if not hours:
        return f"{minutes}m"
    return f"{days}d{hour:02d}h" if days else f"{hours}h{minute:02d}m"


def seen(stamp: str | None) -> str:
    """How long ago a check-in was: `now` inside a minute, else `12m ago`; `never` without one."""
    if not stamp:
        return "never"
    ago = age(stamp)
    return "now" if ago.endswith("s") and ago[:-1].isdigit() else f"{ago} ago"


def seat_names(names: Sequence[str]) -> str:
    """Seats by name, those on one host in one lane run together: `Dolza 1/2/4 - Max`."""
    groups: dict[tuple[str, str], list[str]] = {}
    for name in names:
        parts = SEAT_NAME.match(name)
        host, number, lane = parts.groups() if parts else (name, "", "")
        groups.setdefault((host, lane), []).append(number)
    return ", ".join(
        f"{host} {'/'.join(numbers)} - {lane}" if lane else host for (host, lane), numbers in groups.items()
    )


def money(value: float | None) -> str:
    return "" if value is None else f"${value:,.2f}"


def table(rows: Sequence[dict[str, Any]], columns: Sequence[Column], width: int | None = None) -> str:
    """Rows under their headers, each column as wide as its widest cell. When the table is wider than
    `width` (the terminal's, else 120), a Whole column is clipped to the room the others leave
    (WRAP_MIN at least); then, while the row still overflows, a Tail column and then the widest
    others are clipped, none below CLIP_MIN and none widened. Every row is one line; `get` shows a
    task in full."""
    raw = [[get(row) for _, get in columns] for row in rows]
    if MARKDOWN and any(isinstance(value, Whole) for line in raw for value in line):
        return _md_list(raw, columns)
    if MARKDOWN:
        return _markdown(raw, columns)
    whole, tail = (
        {i for i in range(len(columns)) if any(isinstance(line[i], kind) for line in raw)}
        for kind in (Whole, Tail)
    )
    cells = [[h for h, _ in columns]] + [[clip(value) for value in line] for line in raw]
    widths = [max(len(line[i]) for line in cells) for i in range(len(columns))]
    room = (width or shutil.get_terminal_size(NO_TERMINAL).columns) - 2 * (len(columns) - 1)
    if whole and sum(widths) > room:
        free = room - sum(w for i, w in enumerate(widths) if i not in whole)
        for i in whole:
            widths[i] = min(widths[i], max(WRAP_MIN, free // len(whole)))
    others = sorted(
        (i for i in range(len(columns)) if i not in whole), key=lambda i: (i not in tail, -widths[i])
    )
    for i in others:
        if (over := sum(widths) - room) <= 0:
            break
        widths[i] = max(min(CLIP_MIN, widths[i]), widths[i] - over)
    lines: list[str] = []
    for line in cells:
        parts = [
            [cell if len(cell) <= widths[i] else cell[: widths[i] - 1] + "…"]
            if i in whole
            else [clip(cell, widths[i])]
            for i, cell in enumerate(line)
        ]
        for depth in range(max(len(part) for part in parts)):
            row = [part[depth] if depth < len(part) else "" for part in parts]
            lines.append("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())
    return "\n".join(lines)


STATE_MARK = {
    "working": "🟢", "assigned": "🔵", "review": "👀", "blocked": "🛑", "queued": "⏳", "done": "✅",
}  # fmt: skip
"""Before the state in a Markdown STATE cell."""
WIDE_CHAR = 0x2600
"""Above this, a character (an emoji) takes two terminal columns."""
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|#~])")
"""What Markdown would read as markup in a cell; seat and forge text is escaped, never rendered."""


def _md_cell(value: Any, header: str, width: int | None = None) -> str:
    """A value as Markdown: escaped unless it is a link, a mark before a state, and clipped with "…"
    to `width` (a fixed column's CAP when none is given)."""
    text = " ".join(("" if value is None else str(value)).split())
    if not LINK.fullmatch(text):
        text = MD_SPECIAL.sub(r"\\\1", text)
    if header == "STATE" and text:
        text = f"{STATE_MARK.get(text.split('/')[0], '⚪')} {text}"
    width = width or CAP.get(header)
    if width and _shown(text) > width:
        if found := LINK.fullmatch(text):
            label = found.group(1)
            return text.replace(f"[{label}]", f"[{label[: width - 1]}…]", 1)
        text = text[: width - 1] + "…"
    return text


def _shown(text: str) -> int:
    """How wide a cell renders: a link shows only its label, an emoji takes two columns."""
    plain = re.sub(r"\\(.)", r"\1", LINK.sub(r"\1", text))
    return len(plain) + sum(1 for ch in plain if ord(ch) > WIDE_CHAR)


CAP = {"SEAT": 18, "OUTCOME": 20}
"""The most a fixed column takes before its text is clipped with "…"."""
PROSE = ("TASK", "TEXT", "DONE WHEN", "NEXT")
"""The free-text columns a Markdown list puts after its short fields, each clipped to PROSE_WIDTH."""
PROSE_WIDTH = 100
"""How much of a task or next step a Markdown list keeps; `get` shows the rest."""
LEAD = ("WORK", "QUEUED", "PROPOSED")
"""The column whose value leads a Markdown list entry, in bold, when the row has one."""
LABEL = {
    "BURN": "burned", "BY": "by", "CHANGED": "changed", "CHECK": "check", "DONE WHEN": "done when",
    "EXPIRES": "expires", "FILED BY": "filed by", "NEXT": "next", "UNDER": "under", "WAITS ON": "waits on",
}  # fmt: skip
"""Fields a Markdown list names, where the value alone would not say what it is."""


def _md_list(raw: list[list[Any]], columns: Sequence[Column]) -> str:
    """An item table as a Markdown list, one entry per row, for a chat at phone width (the Claude app
    turns a wide table into stacked cards): the id in bold, the short fields joined by " · ", then the
    task and the next step after " — ". Empty and `-` fields are left out."""
    headers = [h for h, _ in columns]
    entries = []
    for line in raw:
        cells = dict(zip(headers, line, strict=True))
        lead = next((h for h in LEAD if h in cells and cells[h]), headers[0])
        short: list[str] = []
        prose: list[str] = []
        for header in headers:
            if header == lead:
                continue
            text = _md_cell(cells[header], header, PROSE_WIDTH if header in PROSE else None)
            if text in ("", "-"):
                continue
            named = f"{LABEL[header]}: {text}" if header in LABEL else text
            (prose if header in PROSE else short).append(named)
        head = f"**{_md_cell(cells[lead], lead)}**"
        entries.append("- " + " — ".join([" · ".join([head, *short]), *prose]))
    return "\n".join(entries)


def _markdown(raw: list[list[Any]], columns: Sequence[Column]) -> str:
    lines = ["| " + " | ".join(h for h, _ in columns) + " |", "|" + "---|" * len(columns)]
    lines += [
        "| " + " | ".join(_md_cell(v, h) or " " for v, (h, _) in zip(line, columns, strict=True)) + " |"
        for line in raw
    ]
    return "\n".join(lines)


def _context(seat: dict[str, Any]) -> str:
    used, window = seat.get("context_used"), seat.get("context_window")
    if used is None:
        return ""
    return f"{used:,}" + (f" ({100 * used // window}%)" if window else "")


def usage(report: dict[str, Any]) -> str:
    return f"{table(report['seats'], USAGE)}\n\n{table(report['spend'], SPEND)}"


def tally(summary: dict[str, Any]) -> str:
    return f"{summary['up']} of {summary['seats']} up, {summary['open']} open"


def agents(roster: list[dict[str, Any]]) -> str:
    """The seats, then how many are up."""
    up = sum(not seat.get("missing") for seat in roster)
    return f"{table(roster, AGENTS)}\n\n{up} of {len(roster)} up"


def _rows(rows: Sequence[dict[str, Any]], columns: Sequence[Column]) -> str:
    """A table without its header line."""
    return table(rows, columns).partition("\n")[2]


def swept(run: dict[str, Any] | None) -> str:
    """The last sweep in a line: `swept 4m ago (31 subjects, 2 new, 2 closed)`, or its error, or
    `sweep skipped 1m ago: run 41 holds the lease, …` when another run's lease kept it from running."""
    if not run:
        return "no sweep yet"
    if run.get("skipped"):
        return f"sweep skipped {seen(run['finished_at'])}: {run['skipped']}"
    if not run.get("finished_at"):
        return f"sweep running for {age(run['started_at'])}"
    said = f"swept {seen(run['finished_at'])}"
    counts = f"({run['subjects']} subjects, {run['new']} new, {run['closed']} closed)"
    return f"{said}: {run['error']} {counts}" if run.get("error") else f"{said} {counts}"


def sweep(state: dict[str, Any]) -> str:
    """Whether a timer runs, how often, and the last run."""
    if not state["configured"]:
        return "no sweep runs here: the Desk has no forge token and org"
    every = duration(state["every"])
    asked = "run requested; " if state.get("requested") else ""
    running = "running now; " if state.get("running") else ""
    return f"{asked}{running}every {every}; {swept(state.get('last'))}"


def waiting_line(item: dict[str, Any]) -> str:
    """One waiting item: its id, how long, why and its task or PR title."""
    since = age(item.get("waiting_since")) or "-"
    return f"  {item['id']}  {since}  {item.get('waiting_why') or '-'}  {clip(item.get('task'))}"


def stranded(rows: list[dict[str, Any]] | None) -> str:
    """OPEN PRS, ITEMS CLOSED (2): each PR still open after its item closed, longest wait first."""
    if not rows:
        return ""
    return "\n".join([f"OPEN PRS, ITEMS CLOSED ({len(rows)})", *map(waiting_line, rows)])


def waiting(groups: list[dict[str, Any]] | None) -> str:
    """WAITING ON SCOTT (3): Scott has to act: each owner's longest waits first, five lines and
    `… N more`."""
    parts = []
    for group in groups or ():
        items, acts = group["items"], ACTS.get(group["owner"])
        lines = [f"WAITING ON {group['owner'].upper()} ({len(items)})" + (f": {acts}" if acts else "")]
        lines += map(waiting_line, items[:WAITING_SHOWN])
        if len(items) > WAITING_SHOWN:
            lines.append(f"  … {len(items) - WAITING_SHOWN} more")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def carried(busy: list[dict[str, Any]]) -> set[str]:
    """The items the busy seats' rows show, whose BURN and ACTIVE carry a wait on Prime, save a blocked
    item's, whose row under PRIME IS HANDLING says what it is blocked on."""
    return {row["work"] for row in busy if row.get("work") and row.get("state") != "blocked"}


def unshown(groups: list[dict[str, Any]] | None, shown: set[str]) -> list[dict[str, Any]]:
    """The WAITING groups less each wait on Prime whose item `shown` names, and a group left empty."""
    kept = []
    for group in groups or ():
        prime = group["owner"] == "prime"
        if items := [item for item in group["items"] if not prime or item["id"] not in shown]:
            kept.append({**group, "items": items})
    return kept


def status(board: dict[str, Any]) -> str:
    """WAITING first, then the busy seats, one line for the free and missing ones and the tally, then
    NEEDS YOU and PRIME IS HANDLING."""
    seats = [f"{len(board['free'])} free" + (f": {seat_names(board['free'])}" if board["free"] else "")]
    if board["missing"]:
        seats.append(f"{len(board['missing'])} missing: {seat_names(board['missing'])}")
    seats += [tally(board["summary"]), swept(board.get("sweep"))]
    parts = [table(board["busy"], BOARD) if board["busy"] else "no seat is busy", "   ".join(seats)]
    # Every item once: a wait on Prime, or a PRIME IS HANDLING row, whose item a busy seat's row shows
    # is not listed again (a2425); nor is a NEEDS row whose item a WAITING group already counts.
    busy = carried(board["busy"])
    if lead := waiting(unshown(board.get("waiting"), busy)):
        parts.insert(0, lead)
    counted = {item["id"] for group in board.get("waiting") or () for item in group["items"]}
    if needs := [row for row in board["needs_you"] if row.get("work") not in counted]:
        parts.append(f"NEEDS YOU\n{_rows(needs, NEEDS)}")
    counted |= busy
    if prime := [row for row in board.get("prime") or () if row.get("work") not in counted]:
        parts.append(f"PRIME IS HANDLING\n{_rows(prime, NEEDS)}")
    if (found := board.get("changes")) and found["items"]:
        when = seen(found["seen_at"]) if found.get("seen_at") else "a first look: the last day"
        parts.append(f"CHANGED SINCE YOU LOOKED ({when})\n{_rows(found['items'], CHANGES)}")
    return "\n\n".join(parts)


def looked(found: dict[str, Any]) -> str:
    """Where a look began: `since you looked 3h05m ago`, `since <time>`, or the default day."""
    if found.get("since"):
        return f"since {found['since']}"
    return f"since you looked {seen(found['seen_at'])}" if found.get("seen_at") else "in the last day"


def changes(found: dict[str, Any]) -> str:
    """What others changed, last first, then the window and whether the mark moved."""
    window = f"{len(found['items'])} changed {looked(found)}; events {found['after']} to {found['until']}"
    if found.get("truncated"):
        window += ", cut at 1000: the next --ack reads on"
    if found.get("acked"):
        window += " (seen mark moved)"
    return f"{table(found['items'], CHANGES)}\n{window}" if found["items"] else window


def queue(lists: dict[str, Any]) -> str:
    """The queue, under a title that says what it waits for, then the proposed children."""
    return f"{QUEUE_TITLE}\n{table(lists['queued'], QUEUED)}\n\n{table(lists['proposed'], PROPOSED)}"


def state(row: dict[str, Any]) -> str:
    """STATE: `review`, `manual · blocked`; auto, the default, shows bare; a wrap stage follows."""
    shown = (row.get("state") or "-") + (f"/{row['wrap']}" if row.get("wrap") else "")
    return shown


def seat_board(board: dict[str, Any]) -> str:
    """Bare `work`: WAITING first, then each busy seat's work, one line of free and missing seats, then
    NEEDS YOU, with the subjects held for a lane label folded into one line."""
    columns = WIDE if WIDE_VIEW else WORK
    rows = [{**row, "state": row.get("state") or "working"} for row in board["busy"]]
    changed = (board.get("changes") or {}).get("items") or []
    more = (
        f"{len(changed) - CHANGED_SHOWN} more, left unseen until you look: ashigaru changes"
        if len(changed) > CHANGED_SHOWN
        else ""
    )
    seats = [f"{len(board['free'])} free" + (f": {seat_names(board['free'])}" if board["free"] else "")]
    if board["missing"]:
        seats.append(f"{len(board['missing'])} missing: {seat_names(board['missing'])}")
    needs = [n for n in board["needs_you"] if n["why"] not in ("held", "outsider")]
    held = len(board["needs_you"]) - len(needs)
    labels = f"{held} PRs and issues wait for a lane label or a close: ashigaru queue" if held else ""
    prime = len(board.get("prime") or [])
    handling = f"Prime is handling {prime}: ashigaru status lists them" if prime else ""
    sections = [
        ("On the seats", table(rows, columns) if rows else "no seat is busy", ""),
        ("Needs you", table(needs, columns) if needs else "", "\n".join(x for x in (labels, handling) if x)),
        ("Changed since you looked", table(changed[:CHANGED_SHOWN], columns) if changed else "", more),
    ]
    free = "   ".join([*seats, tally(board["summary"])])
    parts: list[str] = []
    for i, (title, body, after) in enumerate(sections):
        if not body and not after:
            continue
        head = f"### {title}\n" if MARKDOWN else f"{title.upper()}\n"
        parts.append(head + ("\n" if MARKDOWN else "") + "\n\n".join(x for x in (body, after) if x))
        if i == 0:
            parts.append("**" + " · ".join([*seats, tally(board["summary"])]) + "**" if MARKDOWN else free)
    if lead := waiting(board.get("waiting")):
        parts.insert(0, lead)
    return "\n\n".join(parts)


def work(round_: dict[str, Any]) -> str:
    """What waits on a machine, the check table, the seats and their tally, the queue, then what the
    forge brought in."""
    if round_.get("board"):
        return seat_board(round_)
    caught = round_["catch_up"]
    window = f"events {caught['after']} to {caught['until']}"
    if caught.get("truncated"):
        window += ", cut at 1000: the next --advance reads on"
    if caught.get("advanced"):
        window += " (sweep mark moved)"
    cut = "\n(the first 1000; ashigaru list pages the rest)" if round_.get("truncated") else ""
    parts = [
        *([f"WAITING ON A MACHINE\n{table(round_['machine'], ROW)}"] if round_.get("machine") else []),
        table(round_["items"], ROW) + cut,
        *([lead] if (lead := stranded(round_.get("stranded_prs"))) else []),
        table(round_["seats"], AGENTS),
        tally(round_["summary"]),
        queue(round_["queue"]),
        f"{table(caught['new'], NEW)}\n{window}",
    ]
    if caught["reopened"]:
        parts.append(table(caught["reopened"], REOPENED))
    return "\n\n".join(parts)


def minted(result: dict[str, Any]) -> str:
    """The URL alone, so `$(ashigaru mcp mint ...)` captures it; or where --out wrote it."""
    if "url" in result:
        return str(result["url"])
    return f"wrote the MCP URL for {result['identity']} (code {result['code_id']}) to {result['out']}"


def _row(item: dict[str, Any]) -> dict[str, Any]:
    """An item as a check-table row."""
    return {**item, "result_or_blocker": item.get("blocked_reason") or item.get("result")}


def waited(result: dict[str, Any]) -> str:
    """A settled item's row, or a commit's CI: its status, what it still waits on, then each check."""
    if "status" not in result:
        return table([_row(result)], ROW)
    head = f"{result['repo']}@{result['sha'][:12]}  {result['status']}"
    if result.get("pending"):
        head += f"\npending: {', '.join(result['pending'])}"
    if result.get("unverified"):
        head += f"\n{result['unverified']}"
    return f"{head}\n\n{table(result['checks'], CHECKS)}" if result.get("checks") else head


def view(command: str, result: Any) -> str:
    """The table for a command's result: a view's own, or one work row for an action's item."""
    if command in VIEWS:
        return VIEWS[command](result)
    if command in LISTS:
        return table(result, LISTS[command])
    return table([_row(result)], ROW + [("VERSION", lambda r: r.get("version"))])


USAGE: list[Column] = [
    ("SEAT", lambda s: s["name"]),
    ("MODEL", lambda s: s.get("model")),
    ("CONTEXT", _context),
    ("TOKENS", lambda s: "" if s.get("session_tokens") is None else f"{s['session_tokens']:,}"),
    ("COST", lambda s: money(s.get("session_cost_usd"))),
    ("TURN", lambda s: s.get("turn")),
    ("IN TURN", lambda s: "" if s.get("turn_seconds") is None else duration(s["turn_seconds"])),
]
SPEND: list[Column] = [
    ("BILLING", lambda b: b["billing"]),
    ("TODAY", lambda b: money(b["today_usd"])),
    ("DAILY LIMIT", lambda b: money(b.get("daily_limit_usd"))),
    ("MONTH", lambda b: money(b["month_usd"])),
    ("MONTHLY LIMIT", lambda b: money(b.get("monthly_limit_usd"))),
]
AGENTS: list[Column] = [
    ("SEAT", lambda s: s["name"]),
    ("STATUS", lambda s: "missing" if s.get("missing") else s.get("hold") or s["status"]),
    ("WORK", lambda s: s.get("item")),
    ("TIME", lambda s: age(s.get("since"))),
    ("TURN", lambda s: s["turn"]),
    ("SEEN", lambda s: age(s.get("updated_at")) or "never"),
    ("TASK", lambda s: Whole(s.get("task") or "")),
]
BOARD: list[Column] = [
    ("OUTCOME", outcome),
    ("MODE", lambda r: r["mode"]),
    ("SEAT", lambda r: r["seat"]),
    ("WORK", lambda r: r.get("work")),
    ("SIZE", lambda r: size(r)),
    ("BURN", lambda r: burn(r)),
    ("TIME", lambda r: age(r.get("since"))),
    ("ACTIVE", lambda r: "missing" if r.get("missing") else seen(r.get("active"))),
    ("TASK", lambda r: Whole(r.get("task") or "")),
]
NEEDS: list[Column] = [
    ("WORK", lambda n: n.get("work")),
    ("MODE", lambda n: n.get("mode")),
    ("WHY", lambda n: n["why"] if n["why"] != "blocked" else n["state"]),
    ("TEXT", lambda n: Whole(f"{n['seat']}: {n['text']}" if n.get("seat") else n.get("text") or "")),
]
CHANGES: list[Column] = [
    ("WORK", lambda r: r["id"]),
    ("WHEN", lambda r: seen(r["at"])),
    ("MODE", lambda r: r.get("mode")),
    ("STATE", lambda r: state(r)),
    ("BY", lambda r: ", ".join(r["by"])),
    ("CHANGED", lambda r: "new" if r["new"] else ", ".join(r["fields"])),
    ("TASK", lambda r: Whole(r["task"])),
    ("NEXT", lambda r: Tail(r.get("step") or "")),
]


def size(row: dict[str, Any]) -> str:
    """SIZE: its label and points, `S·3`; `-` before triage sized it."""
    points = row.get("size")
    if points is None:
        return "-"
    return f"{size_label(points)}·{points}"


def wait(row: dict[str, Any]) -> str:
    """WAIT: who the item waits on and for how long, `scott 11h02m`; `-` when nobody."""
    owner = row.get("waiting_on")
    return f"{owner} {age(row.get('waiting_since'))}".strip() if owner else "-"


def burn(row: dict[str, Any]) -> str:
    """BURN: the points burned of its size, `2/3`; `-` before a seat took it or before calibration."""
    burned, points = row.get("burn"), row.get("size")
    return "-" if burned is None or points is None else f"{round(burned)}/{points}"


BOARD_COLUMN: dict[str, Callable[[dict[str, Any]], Any]] = {
    "WORK": lambda r: r.get("id") or r.get("work"),
    "TIME": lambda r: age(r.get("since") or r.get("updated_at")),
    "SEAT": lambda r: r.get("seat"),
    "MODE": lambda r: r.get("mode"),
    "STATE": lambda r: state(r),
    "WAIT": wait,
    "SIZE": size,
    "BURN": burn,
    "OUTCOME": outcome,
    "PR": pr,
    "TASK": lambda r: Whole(r.get("task") or ""),
    "DONE WHEN": lambda r: r.get("done_when"),
    "NEXT": lambda r: Tail(
        " ".join(str(r.get("step") or r.get("next") or r.get("result_or_blocker") or "").split())
    ),
    "CHECK": lambda r: r.get("check_after"),
}
"""Every column the board and the round draw from, by header, so each view names its own order."""


def _columns(*headers: str) -> list[Column]:
    return [(header, BOARD_COLUMN[header]) for header in headers]


WORK = _columns("SEAT", "MODE", "STATE", "SIZE", "BURN", "OUTCOME", "WORK", "TASK", "NEXT")
"""Scott's `work` columns; NEXT is the one next step."""
ROW = _columns("WORK", "TIME", "SEAT", "MODE", "STATE", "WAIT", "SIZE", "BURN", "OUTCOME", "TASK", "NEXT")
"""One item an action returned, and the round's rows: the id first."""
WIDE = _columns(
    "TIME",
    "SEAT",
    "MODE",
    "STATE",
    "WAIT",
    "SIZE",
    "BURN",
    "OUTCOME",
    "PR",
    "WORK",
    "TASK",
    "DONE WHEN",
    "NEXT",
    "CHECK",
)
"""`work --wide`: every field, time first."""
QUEUED: list[Column] = [
    ("QUEUED", lambda i: i["id"]),
    ("LANE", lambda i: i.get("lane")),
    ("MODE", lambda i: i["mode"]),
    ("TASK", lambda i: Whole(i["task"])),
    ("WAITS ON", lambda i: ", ".join(f"{w['id']} {w['state']}" for w in i["waits_on"])),
]
PROPOSED: list[Column] = [
    ("PROPOSED", lambda i: i["id"]),
    ("UNDER", lambda i: i.get("parent")),
    ("FILED BY", lambda i: i.get("filed_by")),
    ("TASK", lambda i: Whole(i["task"])),
    ("EXPIRES", lambda i: i.get("expires_at")),
]
OUTCOMES: list[Column] = [
    ("ID", lambda o: o["id"]),
    ("STATE", lambda o: o["state"]),
    ("REF", lambda o: o.get("ref")),
    ("TASK", lambda o: clip(o["task"], NARROW)),
    ("DONE", lambda o: f"{o['done']}/{o['total']}"),
    ("BLOCKED", lambda o: o["blocked"]),
    ("OPEN", lambda o: o["open"]),
]
NEW: list[Column] = [
    ("NEW", lambda c: c["id"]),
    ("REF", lambda c: c.get("ref")),
    ("TITLE", lambda c: clip(c.get("title"), NARROW)),
    ("LANE", lambda c: "held" if c["held"] else c.get("lane") or "no lane"),
    ("FILED BY", lambda c: c.get("filed_by")),
]
REOPENED: list[Column] = [
    ("REOPENED", lambda c: c["id"]),
    ("REF", lambda c: c.get("ref")),
    ("TITLE", lambda c: clip(c.get("title"), NARROW)),
    ("STATE", lambda c: c["state"]),
]
CODES: list[Column] = [
    ("ID", lambda c: c["code_id"]),
    ("IDENTITY", lambda c: c["identity"]),
    ("LABEL", lambda c: c.get("label")),
    ("CREATED", lambda c: c["created_at"]),
    ("LAST USED", lambda c: c.get("last_used_at")),
    ("REVOKED", lambda c: c.get("revoked_at")),
]
CHECKS: list[Column] = [
    ("CHECK", lambda c: c["name"]),
    ("VERDICT", lambda c: c["verdict"]),
    ("URL", lambda c: c.get("url")),
]
MARK: list[Column] = [
    ("MARK", lambda m: m["name"]),
    ("VALUE", lambda m: m["value"]),
    ("UPDATED", lambda m: m["updated_at"]),
    ("BY", lambda m: m["updated_by"]),
]
RELEASES: list[Column] = [
    ("REPO", lambda r: r["repo"]),
    ("VERSION", lambda r: r["version"]),
    ("ITEM", lambda r: r["item"]),
    ("STARTED", lambda r: r["started_at"]),
    ("ENDED", lambda r: r.get("ended_at") or "in flight"),
    ("WHY", lambda r: r.get("ended_why")),
    ("PR", lambda r: r.get("pr")),
    ("INCLUDES", lambda r: ", ".join(r.get("children") or ())),
]
DISMISSED: list[Column] = [
    ("PR", lambda d: d["subject_key"]),
    ("REASON", lambda d: d["reason"]),
    ("BY", lambda d: d["by"]),
    ("AT", lambda d: d["at"]),
]
ENVELOPES: list[Column] = [
    ("SIZE", lambda e: e["size"]),
    ("POINTS", lambda e: "-".join(map(str, e["points"]))),
    ("HOURS", lambda e: e.get("hours")),
    ("USD", lambda e: e.get("usd")),
    ("REFS", lambda e: e["references"]),
    ("ACTUALS", lambda e: e["actuals"]),
]
ESCAPED: list[Column] = [
    ("BY", lambda e: e["by"]),
    ("KEY", lambda e: e["key"]),
    ("FIXED", lambda e: e["count"]),
]


def catalogue(found: dict[str, Any]) -> str:
    """The envelopes, then the escaped defects when there are any."""
    shown = table(found["envelopes"], ENVELOPES)
    if found["escaped"]:
        shown += "\n\n" + table(found["escaped"], ESCAPED)
    return shown


PUSHES: list[Column] = [
    ("SEQ", lambda p: p["seq"]),
    ("SEAT", lambda p: p["seat"]),
    ("EPOCH", lambda p: p["epoch"]),
    ("SHA", lambda p: p["sha"][:12]),
    ("RESULT", lambda p: p["result"]),
    ("AT", lambda p: p["at"]),
]
LISTS = {"outcomes": OUTCOMES, "mcp_list": CODES, "pushes": PUSHES}
VIEWS: dict[str, Callable[[Any], str]] = {
    "list": lambda items: table([_row(item) for item in items], WORK),
    "wait": waited,
    "mark": lambda m: table([m], MARK),
    "usage": usage,
    "agents": agents,
    "status": status,
    "changes": changes,
    "sweep": sweep,
    "queue": queue,
    "work": work,
    "mcp_mint": minted,
    "mcp_revoke": lambda code: table([code], CODES),
    "split": lambda made: table([_row(made["outcome"]), *map(_row, made["children"])], ROW),
    "release": lambda leases: table(leases if isinstance(leases, list) else [leases], RELEASES),
    "dismiss": lambda dropped: table([dropped], DISMISSED),
    "triage": lambda found: table(
        [_row(item) for item in (found if isinstance(found, list) else [found])], ROW
    ),
    "catalogue": catalogue,
}
