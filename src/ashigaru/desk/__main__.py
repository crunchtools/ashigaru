"""ashigaru-desk: run the service and do what has to happen on its host.

`mint-key` is the bootstrap: the first admin key cannot come from the API,
because every API call needs a key. It writes the token to a new file, mode
0600, the form a podman secret or a mounted key file takes; it never prints it.

`serve` and `health` read their settings from the flags, else from SETTINGS'
environment variables, which is how the container image configures them.
"""

import argparse
import json
import os
import sqlite3
import sys
import urllib.request
from collections.abc import Mapping
from datetime import timedelta
from http import HTTPStatus

from . import auth, importer, phone, reconcile, rules, store, sweep
from .forges import APPS, DEFAULT, FORGES, HOSTED, Forge, Token, account, app_token, bound
from .model import Role

SETTINGS = {
    "ASHIGARU_DESK_DB": "the SQLite file (serve, health); the image sets /data/desk.db",
    "ASHIGARU_BIND": "the address serve listens on; 127.0.0.1 by default, 0.0.0.0 in the image",
    "ASHIGARU_PORT": "the port serve listens on; 8080 by default",
    "ASHIGARU_SWEEP_EVERY": "seconds between sweeps of the forge (serve); 3600 by default",
    "ASHIGARU_DEPENDABOT_AFTER": "seconds a Dependabot or Renovate PR may stay open before the sweep queues "
    "it for an exedore-max seat to land or close (serve); 86400 by default",
    "ASHIGARU_TURN_MAX": "seconds a silent seat turn may stay active before seat reconcile ends it (serve); "
    "10800 by default",
    "ASHIGARU_SILENT_AFTER": "seconds a busy seat may go without a write before seat reconcile flags it "
    "silent (serve); 3600 by default",
    "ASHIGARU_TRUSTED_PROXIES": (
        "comma-separated proxy addresses or CIDRs whose X-Forwarded-For and X-Forwarded-Proto are"
        " believed; none by default, so a direct client cannot forge its address or scheme"
    ),
}
SETTINGS["ASHIGARU_UI_FRONT_SECRET"] = (
    "the secret the WireGuard vhost sets in X-Ashigaru-Front; only a request carrying it sees /ui, "
    "and with it unset /ui is 404 (serve)"
)
SETTINGS["ASHIGARU_ACCESS_TEAM"] = (
    "the Cloudflare Access team domain in front of /ui on the public name; with the audience and the host, "
    "a /ui request to that name, or carrying Cf-Access-Jwt-Assertion, needs a valid Access token, else 403; "
    "set all three or none (serve)"
)
SETTINGS["ASHIGARU_ACCESS_AUD"] = "the Cloudflare Access application's audience tag for /ui (serve)"
SETTINGS["ASHIGARU_ACCESS_HOST"] = (
    "the public host name whose /ui requests must carry an Access token; the WireGuard name is not it (serve)"
)
SETTINGS["ASHIGARU_WEBHOOK_SECRET"] = f"the {DEFAULT} webhook secret, kept for the first deploy (serve)"
SETTINGS["ASHIGARU_WEBHOOK_SECRET_FILE"] = f"a file of {DEFAULT} webhook secrets, one per line (serve)"
for _forge in FORGES:
    SETTINGS[f"ASHIGARU_FORGE_TOKEN_{_forge.upper()}"] = (
        f"a {_forge} API token that can read collaborator permissions (serve); without it, intake is held"
    )
    SETTINGS[f"ASHIGARU_FORGE_TOKEN_{_forge.upper()}_FILE"] = f"a file holding that {_forge} token (serve)"
    SETTINGS[f"ASHIGARU_FORGE_AUTHORS_{_forge.upper()}"] = (
        f"comma-separated {_forge} accounts, such as the app's bot, whose own issues and PRs are "
        "trusted as a writer's, so auto-claimable: a lane label on one sets its lane and mode auto (serve)"
    )
    if _forge in APPS:
        SETTINGS[f"ASHIGARU_FORGE_APP_ID_{_forge.upper()}"] = (
            f"the {_forge} App's Client ID (or App ID) the Desk reads as (serve); with the key file "
            "and the org, it replaces the token for every read"
        )
        SETTINGS[f"ASHIGARU_FORGE_APP_KEY_{_forge.upper()}_FILE"] = (
            f"a file holding that {_forge} App's private key, PEM (serve)"
        )
    if _forge in HOSTED:
        SETTINGS[f"ASHIGARU_FORGE_URL_{_forge.upper()}"] = (
            f"the {_forge} web root (serve): the API the sweep reads and the Desk writes, and ticket links"
            " unless the link URL is set"
        )
        SETTINGS[f"ASHIGARU_FORGE_LINK_URL_{_forge.upper()}"] = (
            f"the {_forge} web root people open (serve), for ticket links, when the API is reached at "
            "another address; the URL above by default"
        )
        SETTINGS[f"ASHIGARU_FORGE_ORG_{_forge.upper()}"] = (
            f"the one {_forge} queue the Desk takes (serve): deliveries from any other are dropped, and "
            "with the URL and token the sweep reads it back on a timer"
        )
    else:
        SETTINGS[f"ASHIGARU_FORGE_ORG_{_forge.upper()}"] = (
            f"the {_forge} org the sweep searches (serve); with the token, the Desk reads it back on a timer;"
            " for the default forge, also the org whose CI jobs may ask Scott about a rule change"
        )
    SETTINGS[f"ASHIGARU_WEBHOOK_SECRET_{_forge.upper()}"] = f"the {_forge} webhook secret (serve)"
    SETTINGS[f"ASHIGARU_WEBHOOK_SECRET_{_forge.upper()}_FILE"] = (
        f"a file of {_forge} webhook secrets, one per line, for rotation (serve)"
    )
SETTINGS["ASHIGARU_MATRIX_HOMESERVER"] = (
    "the Matrix homeserver whose room the RCS bridge carries to Scott's phone (serve); with the room, "
    "the token file and Scott's ID, the Desk sends an L's approval ask and takes his answer back"
)
SETTINGS["ASHIGARU_MATRIX_ROOM"] = "the room ID the Desk asks Scott in (serve)"
SETTINGS["ASHIGARU_MATRIX_TOKEN_FILE"] = "a file holding the Desk bot's access token, from OpenBao (serve)"
SETTINGS["ASHIGARU_MATRIX_SCOTT"] = "Scott's ID in that room, the bridge's stand-in for his number (serve)"
"""Every environment variable the service reads, documented in docs/desk-api.md under Deploy."""


def setting(name: str, fallback: str = "") -> str:
    if name not in SETTINGS:
        raise KeyError(f"{name} is not a documented setting")
    return os.environ.get(name, fallback)


def proxies(value: str) -> list[str]:
    return [entry.strip() for entry in value.split(",") if entry.strip()]


def _secrets_in(variable: str) -> list[str]:
    """The secret in `variable` and those in the file `<variable>_FILE` names, one per line."""
    values = [setting(variable)]
    path = setting(f"{variable}_FILE")
    if path:
        with open(path, encoding="utf-8") as secrets:
            values += secrets.read().splitlines()
    return values


def webhook_secrets() -> dict[str, list[bytes]]:
    """Each forge's secrets from ASHIGARU_WEBHOOK_SECRET_<FORGE> and its file; the bare
    ASHIGARU_WEBHOOK_SECRET and its file count for DEFAULT. Never from the database or a flag."""
    found: dict[str, list[bytes]] = {}
    for forge in FORGES:
        values = _secrets_in(f"ASHIGARU_WEBHOOK_SECRET_{forge.upper()}")
        if forge == DEFAULT:
            values += _secrets_in("ASHIGARU_WEBHOOK_SECRET")
        found[forge] = [value.strip().encode() for value in values if value.strip()]
    return found


def forge_tokens() -> dict[str, Token]:
    """Each forge's API credential. For a forge in APPS with ASHIGARU_FORGE_APP_ID_<FORGE>,
    ASHIGARU_FORGE_APP_KEY_<FORGE>_FILE and ASHIGARU_FORGE_ORG_<FORGE> all set, its App's installation
    token (a key that cannot be read or is not an RSA key raises, so serve stops rather than every
    read failing); else the token in ASHIGARU_FORGE_TOKEN_<FORGE>, else the first line of its file."""
    found: dict[str, Token] = {}
    for forge in FORGES:
        name = forge.upper()
        app_id = setting(f"ASHIGARU_FORGE_APP_ID_{name}").strip() if forge in APPS else ""
        key_file = setting(f"ASHIGARU_FORGE_APP_KEY_{name}_FILE") if forge in APPS else ""
        org = setting(f"ASHIGARU_FORGE_ORG_{name}").strip()
        if app_id and key_file and org:
            with open(key_file, encoding="utf-8") as held:
                found[forge] = app_token(forge, app_id, held.read(), org)
            continue
        values = [value.strip() for value in _secrets_in(f"ASHIGARU_FORGE_TOKEN_{name}")]
        found[forge] = next((value for value in values if value), "")
    return found


def forge_authors() -> dict[str, list[str]]:
    """Each forge's trusted authors from ASHIGARU_FORGE_AUTHORS_<FORGE>, as its adapter compares them."""
    return {
        forge: [account(forge, name) for name in proxies(setting(f"ASHIGARU_FORGE_AUTHORS_{forge.upper()}"))]
        for forge in FORGES
    }


def forge_adapters() -> dict[str, Forge]:
    """Every forge's adapter, each hosted one bound to ASHIGARU_FORGE_URL_<FORGE> and the one scope
    in ASHIGARU_FORGE_ORG_<FORGE> it takes (forges.bound)."""
    urls = {forge: setting(f"ASHIGARU_FORGE_URL_{forge.upper()}").strip() for forge in HOSTED}
    scopes = {forge: setting(f"ASHIGARU_FORGE_ORG_{forge.upper()}").strip() for forge in HOSTED}
    links = {forge: setting(f"ASHIGARU_FORGE_LINK_URL_{forge.upper()}").strip() for forge in HOSTED}
    return bound(urls, scopes, links)


def sweeper(
    db: str, tokens: Mapping[str, Token] | None = None, adapters: Mapping[str, Forge] | None = None
) -> sweep.Sweeper | None:
    """One sweep over every forge with both a token (or an App) and an org or queue
    (ASHIGARU_FORGE_ORG_<FORGE>), the default forge first, every ASHIGARU_SWEEP_EVERY seconds; None,
    and nothing is swept, when no forge has both. `tokens` is forge_tokens() and `adapters`
    forge_adapters(), passed by serve so the sweep and the app share one App token and one binding."""
    tokens = forge_tokens() if tokens is None else tokens
    adapters = forge_adapters() if adapters is None else adapters
    every = float(setting("ASHIGARU_SWEEP_EVERY", str(sweep.EVERY)))
    after = float(setting("ASHIGARU_DEPENDABOT_AFTER", str(sweep.BOT_AFTER.total_seconds())))
    authors = forge_authors()
    sources = []
    for forge in sorted(FORGES, key=lambda name: name != DEFAULT):
        token, org = tokens.get(forge, ""), setting(f"ASHIGARU_FORGE_ORG_{forge.upper()}").strip()
        if token and org:
            sources.append(
                sweep.Settings(
                    adapters[forge],
                    token,
                    org,
                    frozenset(authors[forge]),
                    every,
                    bot_after=timedelta(seconds=after),
                )
            )
    return sweep.Sweeper(db, sources) if sources else None


def reconciler(db: str) -> reconcile.Reconciler:
    """Seat reconcile, which needs no forge: it ends a turn active past ASHIGARU_TURN_MAX seconds
    (default 3 hours) that no write has touched for 10 minutes, and flags a busy seat with no write for
    ASHIGARU_SILENT_AFTER seconds (default an hour)."""
    turn_max = float(setting("ASHIGARU_TURN_MAX", str(reconcile.TURN_MAX.total_seconds())))
    silent = float(setting("ASHIGARU_SILENT_AFTER", str(reconcile.SILENT.total_seconds())))
    return reconcile.Reconciler(
        db, reconcile.Settings(turn_max=timedelta(seconds=turn_max), silent=timedelta(seconds=silent))
    )


def phoner(db: str, tokens: Mapping[str, Token] | None = None) -> phone.Phone | None:
    """The phone pass, when ASHIGARU_MATRIX_HOMESERVER, _ROOM, _TOKEN_FILE and _SCOTT are all set; None,
    and Prime relays Scott's answer by hand, when any is not. A token file that cannot be read stops
    serve, rather than every pass failing. With the default forge's App in `tokens`, it reruns the
    scott-rules check of each rule change Scott answers."""
    found = {
        name: setting(f"ASHIGARU_MATRIX_{name.upper()}").strip()
        for name in ("homeserver", "room", "token_file", "scott")
    }
    if not all(found.values()):
        return None
    with open(found.pop("token_file"), encoding="utf-8") as held:
        token = held.readline().strip()
    if not token:
        return None
    settings = phone.Settings(
        homeserver=found["homeserver"], room=found["room"], token=token, scott=found["scott"]
    )
    minted = (tokens or {}).get(DEFAULT, "")
    again = None
    if DEFAULT in APPS and callable(getattr(minted, "actions_token", None)):

        def again(repo: str, sha: str) -> None:
            APPS[DEFAULT].rerun_check(repo, sha, rules.CHECK, minted)

    return phone.Phone(db, settings, phone.Matrix(settings), again)


def _open(path: str) -> sqlite3.Connection:
    conn = store.connect(path)
    store.migrate(conn)
    return conn


def serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app
    from .ui import access as ui_access

    tokens, adapters = forge_tokens(), forge_adapters()
    app = create_app(
        args.db,
        trusted_proxies=proxies(args.trusted_proxies),
        webhook_secrets=webhook_secrets(),
        forge_tokens=tokens,
        forge_authors=forge_authors(),
    )
    app.state.ui_front = setting("ASHIGARU_UI_FRONT_SECRET").strip() or None
    app.state.ui_access = ui_access.configured(
        setting("ASHIGARU_ACCESS_TEAM"), setting("ASHIGARU_ACCESS_AUD"), setting("ASHIGARU_ACCESS_HOST")
    )
    app.state.forges = adapters
    app.state.sweeper = sweeper(args.db, tokens, adapters)
    app.state.reconciler = reconciler(args.db)
    app.state.phone = phoner(args.db, tokens)
    org = setting(f"ASHIGARU_FORGE_ORG_{DEFAULT.upper()}").strip()
    app.state.rule_oidc = (
        APPS[DEFAULT].workflow_token(org, rules.AUDIENCE) if org and DEFAULT in APPS else None
    )
    # The app applies the proxy headers itself, and only from trusted_proxies; uvicorn's own
    # handling would trust 127.0.0.1 by default.
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, server_header=False)
    return 0


def health(args: argparse.Namespace) -> int:
    """The image's HEALTHCHECK: 0 when the local /healthz answers 200."""
    host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    url = f"http://{'[' + host + ']' if ':' in host else host}:{args.port}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return 0 if response.status == HTTPStatus.OK else 1
    except OSError as error:
        print(f"{url}: {error}", file=sys.stderr)
        return 1


def import_ledger(args: argparse.Namespace) -> int:
    with open(args.ledger, encoding="utf-8") as ledger:
        summary = importer.import_ledger(_open(args.db), ledger)
    print(
        f"{summary.lines} lines: {summary.applied} applied, {summary.skipped} already imported; "
        f"{len(summary.created)} items created, {len(summary.updated)} updated, {len(summary.keyed)} keyed"
    )
    return 0


def mint_key(args: argparse.Namespace) -> int:
    conn = _open(args.db)
    existing = store.get_identity(conn, args.identity)
    if existing and existing["role"] != args.role and not args.change_role:
        print(
            f"{args.identity} is {existing['role']}, not {args.role}; pass --change-role to change it",
            file=sys.stderr,
        )
        return 1
    try:
        descriptor = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"{args.out} exists; mint-key writes only a new file", file=sys.stderr)
        return 1
    with os.fdopen(descriptor, "w", encoding="utf-8") as out, store.transaction(conn):
        if existing is None:
            store.create_identity(conn, args.identity, args.role)
        elif existing["role"] != args.role:
            store.set_role(conn, args.identity, args.role)
        key_id, token = auth.mint(conn, args.identity, args.label)
        out.write(token + "\n")
    print(f"key {key_id} for {args.identity} written to {args.out}")
    return 0


def openapi(args: argparse.Namespace) -> int:
    from .api import create_app

    json.dump(create_app(":memory:").openapi(), sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ashigaru-desk")
    commands = parser.add_subparsers(required=True)

    db = setting("ASHIGARU_DESK_DB")
    listen = argparse.ArgumentParser(add_help=False)
    listen.add_argument("--host", default=setting("ASHIGARU_BIND", "127.0.0.1"), help="env ASHIGARU_BIND")
    listen.add_argument(
        "--port", type=int, default=int(setting("ASHIGARU_PORT", "8080")), help="env ASHIGARU_PORT"
    )

    run = commands.add_parser("serve", parents=[listen], help="run the REST API")
    run.add_argument(
        "--db", default=db or None, required=not db, help="the SQLite file; env ASHIGARU_DESK_DB"
    )
    run.add_argument(
        "--trusted-proxies",
        default=setting("ASHIGARU_TRUSTED_PROXIES"),
        help="comma-separated addresses or CIDRs; env ASHIGARU_TRUSTED_PROXIES",
    )
    run.set_defaults(func=serve)

    commands.add_parser(
        "health", parents=[listen], help="exit 0 when the local /healthz answers"
    ).set_defaults(func=health)

    load = commands.add_parser("import", help="fold a JSONL agents ledger in; safe to re-run")
    load.add_argument("ledger")
    load.add_argument("--db", required=True, help="the SQLite file; created and migrated if new")
    load.set_defaults(func=import_ledger)

    key = commands.add_parser("mint-key", help="create the identity if missing and write a new key to --out")
    key.add_argument("identity")
    key.add_argument("--role", choices=[role.value for role in Role], required=True)
    key.add_argument("--label")
    key.add_argument("--change-role", action="store_true", help="change an existing identity's role")
    key.add_argument("--out", required=True, help="a new file to write the token to, mode 0600")
    key.add_argument("--db", required=True, help="the SQLite file; created and migrated if new")
    key.set_defaults(func=mint_key)

    commands.add_parser("openapi", help="print the API contract").set_defaults(func=openapi)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
