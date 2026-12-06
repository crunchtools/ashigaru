"""The Desk installs on a phone: its manifest, icons and service worker are served behind the front
secret like the rest of /ui, the worker's scope holds the board, and nothing that holds data is cached."""

import json
import math
import re
import sqlite3
import struct
import zlib
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ashigaru.desk import ui as ui_module
from ashigaru.desk.api import create_app

FRONT = "front-secret-for-the-wg-vhost"
STATIC = ui_module.HERE / "static"
GROUND = (0x10, 0x15, 0x1C)
"""desk.css's dark --paper: the icons' ground and the installed app's colours."""
DEPTH, RGB, RGBA = 8, 2, 6
"""The PNG bit depth and colour types the icons use."""
FUZZ = 2
"""How far a resampled ground pixel may drift from GROUND."""


@pytest.fixture
def ui(db: Path, conn: sqlite3.Connection) -> Iterator[TestClient]:
    app = create_app(db)
    app.state.ui_front = FRONT
    with TestClient(app) as client:
        client.headers["X-Ashigaru-Front"] = FRONT
        yield client


def manifest(ui: TestClient) -> dict[str, object]:
    response = ui.get("/ui/static/manifest.webmanifest")
    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"].startswith("application/manifest+json")
    assert response.headers["cache-control"] == "no-cache"
    found: dict[str, object] = json.loads(response.content)
    return found


def pixels(data: bytes) -> tuple[int, int, list[list[tuple[int, ...]]]]:
    """A non-interlaced 8-bit RGB or RGBA PNG's width, height and rows of pixels."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, chunks, header = 8, [], b""
    while at < len(data):
        (length,), kind = struct.unpack(">I", data[at : at + 4]), data[at + 4 : at + 8]
        payload = data[at + 8 : at + 8 + length]
        header = payload if kind == b"IHDR" else header
        chunks += [payload] if kind == b"IDAT" else []
        at += 12 + length
    width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", header)
    assert depth == DEPTH and colour in (RGB, RGBA) and not interlace, "the icons are 8-bit RGB(A)"
    step = 4 if colour == RGBA else 3
    raw, stride, rows, prev = zlib.decompress(b"".join(chunks)), width * step, [], bytearray(width * step)
    for y in range(height):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a, b, c = line[i - step] if i >= step else 0, prev[i], prev[i - step] if i >= step else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            paeth = a if pa <= pb and pa <= pc else b if pb <= pc else c
            line[i] = (line[i] + (0, a, b, (a + b) // 2, paeth)[kind]) & 0xFF
        rows.append([tuple(line[x : x + 3]) for x in range(0, stride, step)])
        prev = line
    return width, height, rows


def test_the_manifest_installs_the_board(ui: TestClient) -> None:
    found = manifest(ui)
    assert found["name"] == "Ashigaru Desk" and found["short_name"] == "Desk"
    assert found["display"] == "standalone"
    assert found["start_url"] == found["id"] == "/ui"
    assert found["scope"] == ui_module.SCOPE, "the same scope as the service worker's"
    assert str(found["start_url"]).startswith(str(found["scope"])), "Chrome ignores a scope without start_url"
    css = (STATIC / "desk.css").read_text()
    dark = re.search(r"prefers-color-scheme: dark\)[^}]*--paper: (#[0-9a-f]{6})", css)
    ground = "#" + bytes(GROUND).hex()
    assert dark and found["background_color"] == found["theme_color"] == dark.group(1) == ground


def test_every_icon_the_manifest_names_is_served_at_its_size(ui: TestClient) -> None:
    icons = manifest(ui)["icons"]
    assert isinstance(icons, list)
    purposes = {(icon["sizes"], icon["purpose"]) for icon in icons}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes
    for icon in icons:
        response = ui.get(icon["src"])
        assert response.status_code == HTTPStatus.OK, icon["src"]
        assert response.headers["content-type"] == icon["type"]
        if icon["type"] == "image/png":
            width, height, _ = pixels(response.content)
            assert f"{width}x{height}" == icon["sizes"]


def test_the_maskable_icon_is_full_bleed_with_its_mark_inside_the_safe_zone() -> None:
    """A launcher may crop the maskable icon to the circle of 40% of its size: everything outside it
    is the ground, and the corners show no transparency."""
    width, height, rows = pixels((STATIC / "icon-maskable-512.png").read_bytes())
    centre, safe = (width - 1) / 2, 0.40 * width
    outside = [
        rows[y][x] for y in range(height) for x in range(width) if math.hypot(x - centre, y - centre) > safe
    ]
    assert outside and all(max(abs(c - g) for c, g in zip(p, GROUND, strict=True)) <= FUZZ for p in outside)


def test_the_head_links_the_manifest_the_favicon_and_the_worker(ui: TestClient) -> None:
    page = ui.get("/ui").text
    stamp = ui_module.STAMP
    assert (
        '<link rel="manifest" href="/ui/static/manifest.webmanifest" crossorigin="use-credentials">' in page
    )
    assert f'<link rel="icon" href="/ui/static/icon.svg?v={stamp}" type="image/svg+xml">' in page
    assert f'data-sw="/ui/static/sw.js?v={stamp}"' in page
    assert ui.get("/ui/static/icon.svg").headers["content-type"].startswith("image/svg+xml")


def test_the_worker_may_claim_the_board_and_is_never_cached(ui: TestClient) -> None:
    response = ui.get("/ui/static/sw.js")
    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["service-worker-allowed"] == ui_module.SCOPE == "/ui"
    assert response.headers["cache-control"] == "no-cache"
    js = (STATIC / "desk.js").read_text()
    assert 'register(sw, { scope: "/ui" })' in js, "desk.js registers it for the whole UI"


def test_the_worker_caches_only_hashed_static_files_and_the_offline_page() -> None:
    """Navigations go to the network, falling back to the offline page; only /ui/static/...?v= is put
    in the cache. Fragments, pages and actions are never matched, so they stay live."""
    sw = (STATIC / "sw.js").read_text()
    assert sw.count("c.put(") == 1 and sw.count("c.add(") == 1
    put_branch = sw[sw.index('url.pathname.indexOf("/ui/static/") === 0 && url.searchParams.has("v")') :]
    assert "c.put(" in put_branch, "the only put is under the hashed-static branch"
    assert 'req.method !== "GET"' in sw, "a POST never reaches the cache"
    assert "return caches.match(OFFLINE); })" in sw[sw.index("fetch(req).catch(") :]


@pytest.mark.parametrize("path", ["/ui", "/ui/seats", "/ui/fragment/board", "/ui/signin"])
def test_the_pages_the_installed_app_opens_stay_no_store(ui: TestClient, path: str) -> None:
    assert ui.get(path).headers["cache-control"] == "no-store"


def test_the_offline_page_says_check_wireguard(ui: TestClient) -> None:
    response = ui.get("/ui/static/offline.html")
    assert response.headers["content-type"].startswith("text/html")
    assert "Desk is unreachable; check WireGuard" in response.text
