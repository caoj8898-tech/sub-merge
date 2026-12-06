#!/usr/bin/env python3
"""sub-merge v3.0 — merge several sing-box v1.0.40 subscriptions into one.

v3.0 is registration-based (see README "v3.0 自动版"):
  - No source URL is hand-written on the merger any more. Every
    sing-box server runs agent/register.sh every 5 minutes; it reads
    its own /etc/sing-box/install.env, builds its CURRENT subscription
    URL (tunnel domain if Argo is on, else direct IP:port), and POSTs
    it to POST /<REGISTER_TOKEN>/register. The merger verifies the
    URL really serves nodes before accepting it.
  - A tunnel-domain change, UUID change or reinstall is picked up
    at the next report — no config edit on the merger, no client
    re-sync. A server that stops reporting for 15 minutes drops out
    of the merge automatically (shown as stale in /status).
  - Manual sources still work (config "sources"): they never expire,
    for servers that cannot run the agent (e.g. no SSH access).
  - Installing the merger on ANY server: install.sh auto-generates
    TOKEN + REGISTER_TOKEN and auto-registers the local server.


Each 40版 server serves its admin subscription as base64 of a plain-text
list, one node link per line:
    http(s)://<host>:<port>/<UUID>/sub/v2rayn
e.g. https://sub.example.com/<UUID>/sub/v2rayn  (via the fixed Argo tunnel)
or   http://<server-IP>:8080/<UUID>/sub/v2rayn (direct)

This service fetches those source subscriptions live on every request
(cached 60s), renames every node with its server prefix so identically
named "<J> ..." nodes stay distinguishable, dedupes, and serves ONE
merged subscription:

    https://<merged-host>/<TOKEN>/sub        (base64, v2rayn format)
    https://<merged-host>/<TOKEN>/sub.txt    (plain text, one link/line)
    https://<merged-host>/<TOKEN>/status     (per-source counts / errors)

v2.0 changes (2026-12-05, user review):
  1. Unknown servers: a source needs NO name at all. The prefix is
     resolved in this order — explicit `prefix`, then `name`, then
     auto-derived from the subscription URL (see derive_prefix()).
     Two sources resolving to the same prefix get -2, -3, ... and
     /status shows the prefix actually used + where it came from,
     so an unknown server is always identifiable and renamable.
  2. No port conflict: default listen is a Unix socket
     (/run/sub-merge/sub-merge.sock), NOT a TCP port — there is
     nothing for sing-box / s-ui / nginx to collide with, and no
     node can ever be broken by the merger taking its port (or the
     reverse). TCP is only a fallback: if the configured port is
     busy, the server walks to the next free port OUTSIDE the
     node-port ranges (never 20390-29023, the s-ui xray range that
     25900 sits inside), and logs the port it actually uses.
  3. A Cloudflare Worker version with the same merge logic lives
     in cloudflare/worker.js — no VPS, no port, no install at all.

Stdlib only — no pip install, no dependencies (same approach as corg-panel).
Run:  python3 sub_merge.py --config config.json
Config: see config.example.json. Never commit a config with real URLs.
"""
import base64
import hmac
import html
import ipaddress
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "v3.9 (2026.12.06)"
PROFILE_TITLE = "合并订阅"
# base64 of "合并订阅" (UTF-8): the Profile-Title HTTP header below
# carries it in base64: form (headers must stay ASCII) for
# Hiddify / Clash / Marzban-style clients.
PROFILE_TITLE_B64 = "5ZCI5bm26K6i6ZiF"
# URL fragment with the same name, percent-encoded. The fragment is
# never sent to the server (browsers / clients strip it before the
# request), but clients that do NOT read the Profile-Title header —
# v2rayNG, NekoBox, SagerNet and most others — use the text after '#'
# in the subscription URL as the subscription's name.
PROFILE_TITLE_FRAG = "%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"  # 合并订阅
# The in-content name is a plain "#profile-title: 合并订阅" line
# (UTF-8, NOT base64:). Most clients read the profile name from the
# subscription content itself — Shadowrocket, Karing, Surge,
# Quantumult X, v2rayNG, Clash and the rest all take a plain
# "#profile-title: <name>" line — but Shadowrocket does NOT
# understand the "base64:" prefix form, so a base64: line leaves the
# subscription nameless there (2026-12-05, user report). Plain text
# is also what Clash / Hiddify read, so one plain line covers the
# most clients; the base64: form survives only in the HTTP header
# above (ASCII-safe there).
# Response headers for /<TOKEN>/sub and /<TOKEN>/sub.txt.
# Profile-Title is the first-priority name in Hiddify / Clash /
# Marzban-style clients; Content-Disposition filename is the
# fallback. Both are ASCII-only (base64 / percent-encoded) so the
# HTTP header itself never carries raw non-ASCII bytes.
_PROFILE_HEADERS = [
    ("Profile-Title", "base64:" + PROFILE_TITLE_B64),
    ("Content-Disposition",
     'attachment; filename="sub.txt"; '
     "filename*=UTF-8''%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85.txt"),
]
DEFAULT_CONFIG = "config.json"
DEFAULT_SOCKET = "/run/sub-merge/sub-merge.sock"

# v3.8 security limits (hard caps, not user settings — changing them
# needs a code change, so a leaked REGISTER_TOKEN cannot raise them):
# at most this many registered sources in the merge; per-IP register /
# unregister attempts per minute; per-connection socket inactivity
# timeout; largest subscription body accepted from a source.
MAX_SOURCES = 16
RATE_LIMIT_PER_MINUTE = 30
RATE_LIMIT_WINDOW = 60
SOCKET_TIMEOUT = 30
MAX_SUB_BYTES = 1000000
# How long a rotated-away REGISTER_TOKEN keeps working so agents can
# pick up the new one on their next report (menu option 6). After
# this, the old token is refused outright.
REGISTER_TOKEN_GRACE_SECONDS = 86400

# Ports the merger must never pick when auto-selecting a TCP port:
# s-ui's xray inbounds live in 20390-29023 (25900 is inside that range),
# plus the ports our own stack already uses.
RESERVED_PORTS = {8080, 25800, 25900, 9527, 5887, 2095, 2096, 35957, 35410}
RESERVED_RANGES = [(20390, 29023)]


def is_reserved_port(port):
    if port in RESERVED_PORTS:
        return True
    return any(lo <= port <= hi for lo, hi in RESERVED_RANGES)


def sanitize_prefix(raw):
    """Keep a short, display-safe prefix: letters/digits/CJK/-/_/. only."""
    s = (raw or "").strip()
    s = re.sub(r"[\[\]]", "", s)
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-._")
    return s[:12]


def derive_prefix(src, index):
    """Resolve one source's display prefix + where it came from.

    Order: explicit `prefix` > `name` > auto from the sub URL.
    Auto rules (same in cloudflare/worker.js — keep them in sync):
      - IP host: last two octets, e.g. 107.174.123.59 -> "123.59"
        (IPv6: last hextet).
      - *.trycloudflare.com: first 12 chars of the random subdomain,
        e.g. age-unsigned-sail-tract -> "age-unsigned".
      - any other domain: first label, e.g. dd.example.com -> "dd",
        cf.xreak.top -> "cf".
    Returns (prefix, derived_from) where derived_from is one of
    "prefix" / "name" / "url-ip" / "url-tunnel" / "url-host" / "fallback".
    """
    for key, kind in (("prefix", "prefix"), ("name", "name")):
        p = sanitize_prefix(src.get(key) or "")
        if p:
            return p, kind
    url = src.get("url") or ""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        host = ""
    if not host:
        return "server-%d" % (index + 1), "fallback"
    # IPv4 / IPv6 literal.
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        parts = host.split(".")
        return "%s.%s" % (parts[2], parts[3]), "url-ip"
    if ":" in host:
        return host.split(":")[-1][-12:] or ("server-%d" % (index + 1)), "url-ip"
    if host.endswith(".trycloudflare.com"):
        first = host.split(".")[0]
        p = sanitize_prefix(first)
        return (p or ("server-%d" % (index + 1))), "url-tunnel"
    p = sanitize_prefix(host.split(".")[0])
    if p:
        return p, "url-host"
    return "server-%d" % (index + 1), "fallback"


def resolve_prefixes(sources):
    """Resolve every source's prefix, de-colliding duplicates.

    Two sources with the same prefix (e.g. two unnamed servers both
    deriving "dd", or two IPs ending in the same octets) become
    "dd", "dd-2", "dd-3" in config order. Returns a list of dicts
    with the source, prefix and derived_from for /status.
    """
    used = {}
    out = []
    for i, src in enumerate(sources):
        prefix, kind = derive_prefix(src, i)
        base = prefix
        n = 2
        while prefix.lower() in used:
            prefix = "%s-%d" % (base, n)
            n += 1
        used[prefix.lower()] = True
        out.append({"src": src, "prefix": prefix, "derived_from": kind,
                    "name": src.get("name") or prefix})
    return out


def b64_decode_loose(text):
    """Decode base64 (standard or urlsafe, with or without padding)."""
    s = "".join(text.split())
    s += "=" * (-len(s) % 4)
    try:
        return base64.urlsafe_b64decode(s)
    except Exception:
        return base64.b64decode(s)


def decode_sub_body(body):
    """A source subscription body -> list of node links.

    40版 default is base64 of list_plain.txt. Accept plain text too,
    so a mis-pasted URL still merges instead of failing the whole merge.
    """
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return []
    if "://" in text:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    try:
        raw = b64_decode_loose(text).decode("utf-8", "replace")
    except Exception:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    if "://" not in raw:
        return []
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


# ---------------------------------------------------------------------------
# QR code (pure stdlib, ECC level L, byte mode, versions 1-6).
# No external library: the merged link is ~60 chars, which fits in
# version 4-L, and version 6-L holds up to ~130 chars. Longer text
# returns None and the page simply shows the link without a QR code.
# The SVG is rendered by the browser/phone camera directly.
# ---------------------------------------------------------------------------
_QR_TOTAL = [None, 26, 44, 70, 100, 134, 172]
_QR_ECC_LEN = [None, 7, 10, 15, 20, 26, 18]
_QR_BLOCKS = [None, 1, 1, 1, 1, 1, 2]
_QR_ALIGN = [None, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34]]


def _qr_gf_tables():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_QR_EXP, _QR_LOG = _qr_gf_tables()


def _qr_gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _QR_EXP[_QR_LOG[a] + _QR_LOG[b]]


def _qr_rs_divisor(degree):
    # Generator polynomial prod_{i=0}^{degree-1} (x + alpha^i), alpha = 2,
    # coefficients in descending order; first coefficient is 1.
    poly = [1]
    root = 1
    for _ in range(degree):
        new = [0] * (len(poly) + 1)
        for i, coeff in enumerate(poly):
            new[i] ^= coeff
            new[i + 1] ^= _qr_gf_mul(coeff, root)
        poly = new
        root = _qr_gf_mul(root, 2)
    return poly


def _qr_rs_remainder(data, divisor):
    # Polynomial long division: data + degree zero bytes, divided by
    # the generator polynomial; returns the last `degree` bytes.
    degree = len(divisor) - 1
    rem = list(data) + [0] * degree
    for i in range(len(data)):
        coef = rem[i]
        if coef:
            for j in range(len(divisor)):
                rem[i + j] ^= _qr_gf_mul(divisor[j], coef)
    return rem[len(data):]


def _qr_format_bits(mask):
    # ECC level L = 01, plus 3 mask bits; BCH with generator 0x537,
    # masked with 0x5412. Returns 15 bits, MSB first.
    data = (0b01 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _qr_masked(r, c, mask):
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _qr_penalty(matrix):
    size = len(matrix)
    score = 0
    # N1: runs of 5+ same colour in rows/columns.
    for is_row in (True, False):
        for i in range(size):
            run = 1
            prev = matrix[i][0] if is_row else matrix[0][i]
            for j in range(1, size):
                cur = matrix[i][j] if is_row else matrix[j][i]
                if cur == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + (run - 5)
                    run, prev = 1, cur
            if run >= 5:
                score += 3 + (run - 5)
    # N2: 2x2 blocks of one colour.
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3
    # N3: finder-like patterns 10111010000 / 00001011101.
    pat1 = [True, False, True, True, True, False, True, False, False, False, False]
    pat2 = [False, False, False, False, True, False, True, True, True, False, True]
    for is_row in (True, False):
        for i in range(size):
            line = [matrix[i][j] if is_row else matrix[j][i] for j in range(size)]
            for j in range(size - 10):
                if line[j:j + 11] == pat1 or line[j:j + 11] == pat2:
                    score += 40
    # N4: dark-module proportion.
    dark = sum(sum(row) for row in matrix)
    total = size * size
    k = int(abs(dark * 20 - total * 10) / total) if total else 0
    score += k * 10
    return score


def qr_modules(text):
    """Encode `text` (UTF-8) as a QR matrix (list of lists of bool).

    Returns None if the text is too long for version 6-L.
    """
    data = text.encode("utf-8")
    version = None
    for v in range(1, 7):
        data_cw = _QR_TOTAL[v] - _QR_ECC_LEN[v] * _QR_BLOCKS[v]
        if 4 + 8 + len(data) * 8 + 4 <= data_cw * 8:
            version = v
            break
    if version is None:
        return None
    size = 17 + 4 * version
    data_cw = _QR_TOTAL[version] - _QR_ECC_LEN[version] * _QR_BLOCKS[version]
    # Bit stream: mode 0100, 8-bit length, data, terminator, pad to byte,
    # then 0xEC / 0x11 pad bytes.
    bits = []
    for b in (0, 1, 0, 0):
        bits.append(b)
    for i in range(7, -1, -1):
        bits.append((len(data) >> i) & 1)
    for byte in data:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    cap = data_cw * 8
    bits.extend([0] * min(4, cap - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    codewords = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        codewords.append(v)
    pad = 0xEC
    while len(codewords) < data_cw:
        codewords.append(pad)
        pad = 0x11 if pad == 0xEC else 0xEC
    # Split into blocks, Reed-Solomon ECC, interleave.
    ecc_len = _QR_ECC_LEN[version]
    nblocks = _QR_BLOCKS[version]
    short_len = len(codewords) // nblocks
    blocks = []
    idx = 0
    for b in range(nblocks):
        ln = short_len + (1 if b < len(codewords) % nblocks else 0)
        blocks.append(codewords[idx:idx + ln])
        idx += ln
    divisor = _qr_rs_divisor(ecc_len)
    ecc_blocks = [_qr_rs_remainder(blk, divisor) for blk in blocks]
    final = []
    for i in range(max(len(b) for b in blocks)):
        for blk in blocks:
            if i < len(blk):
                final.append(blk[i])
    for i in range(ecc_len):
        for blk in ecc_blocks:
            final.append(blk[i])
    # Function modules + data placement.
    matrix = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r, c, dark):
        if 0 <= r < size and 0 <= c < size:
            matrix[r][c] = dark
            is_func[r][c] = True

    def finder(cr, cc):
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                r, c = cr + dr, cc + dc
                dist = max(abs(dr), abs(dc))
                # dist 3 = outer dark border, 2 = white ring,
                # 0-1 = dark centre, 4 = white separator.
                set_func(r, c, dist not in (2, 4))

    for cr, cc in ((3, 3), (3, size - 4), (size - 4, 3)):
        finder(cr, cc)
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)
    for pos in _QR_ALIGN[version]:
        for r in range(pos - 2, pos + 3):
            for c in range(pos - 2, pos + 3):
                set_func(r, c, max(abs(r - pos), abs(c - pos)) != 1)
    set_func(size - 8, 8, True)  # dark module
    # Reserve format-info areas. (8,6) and (6,8) are timing modules,
    # not format info — do not overwrite them. The second copy is
    # row 8 cols size-8..size-1 (8 cells) and col 8 rows
    # size-7..size-1 (7 cells); (size-8, 8) is the dark module,
    # not format info.
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
    for i in range(7):
        set_func(size - 1 - i, 8, False)
    # Data bits, zigzag up columns from the bottom right.
    bits = []
    for byte in final:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    bit_idx = 0
    upward = True
    col = size - 1
    while col >= 1:
        if col == 6:
            col = 5
        for i in range(size):
            r = size - 1 - i if upward else i
            for c in (col, col - 1):
                if not is_func[r][c] and bit_idx < len(bits):
                    matrix[r][c] = bool(bits[bit_idx])
                    bit_idx += 1
        upward = not upward
        col -= 2
    # Try every mask, keep the lowest penalty.
    best, best_score = None, None
    for mask in range(8):
        trial = [row[:] for row in matrix]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _qr_masked(r, c, mask):
                    trial[r][c] = not trial[r][c]
        fmt = _qr_format_bits(mask)
        for i in range(15):
            # Format bits are placed MSB first: i=0 is fmt's bit 14.
            bit = bool((fmt >> (14 - i)) & 1)
            # Top-left copy: row 8 cols 0-5,7,8, then col 8 rows 7,5-0.
            if i < 6:
                trial[8][i] = bit
            elif i < 8:
                trial[8][i + 1] = bit
            elif i == 8:
                trial[7][8] = bit
            else:
                trial[14 - i][8] = bit
            # Second copy: col 8 rows size-1..size-7, then
            # row 8 cols size-8..size-1.
            if i < 7:
                trial[size - 1 - i][8] = bit
            else:
                trial[8][size - 8 + (i - 7)] = bit
        score = _qr_penalty(trial)
        if best_score is None or score < best_score:
            best, best_score = trial, score
    return best


def qr_svg(text, px=120):
    """Small QR code for `text` as an inline SVG string, or '' if too long."""
    matrix = qr_modules(text)
    if matrix is None:
        return ""
    size = len(matrix)
    quiet = 4
    total = size + quiet * 2
    parts = []
    for r in range(size):
        for c in range(size):
            if matrix[r][c]:
                parts.append("M%d %dh1v1h-1z" % (c + quiet, r + quiet))
    return ('<svg width="%d" height="%d" viewBox="0 0 %d %d" '
            'xmlns="http://www.w3.org/2000/svg" role="img" '
            'aria-label="订阅二维码"><rect width="%d" height="%d" fill="white"/>'
            '<path fill="black" d="%s"/></svg>'
            % (px, px, total, total, total, total, "".join(parts)))


def qr_text(text):
    """QR code for `text` as ANSI half-block terminal text, or '' if too long.

    Same matrix as qr_svg (so it scans identically), rendered with
    Unicode half-blocks and explicit black-on-bright-white ANSI colors
    so it reads on any terminal theme — on a dark-background terminal
    the plain characters alone would show the code inverted (light
    modules on a dark background), which most scanners cannot read.
    Each terminal cell is 1 module wide x 2 modules tall.
    The colors are set and reset on EVERY row: setting them once for
    the whole code lets the background bleed across the rest of each
    terminal line (background-color-erase), painting a big white/grey
    block beside the code. Bright white (107), not plain white (47):
    the palette's plain white renders as grey on many terminals.
    Quiet zone is 2 modules (not the spec's 4) to keep the terminal
    code compact; the dark terminal background around it still gives
    a sharp boundary. Used by install.sh to print a scannable code
    in the terminal.
    """
    matrix = qr_modules(text)
    if matrix is None:
        return ""
    size = len(matrix)
    quiet = 2
    total = size + quiet * 2

    def dark(r, c):
        rr, cc = r - quiet, c - quiet
        return 0 <= rr < size and 0 <= cc < size and bool(matrix[rr][cc])

    rows = []
    for r in range(0, total, 2):
        row = []
        for c in range(total):
            top = dark(r, c)
            bot = dark(r + 1, c) if r + 1 < total else False
            if top and bot:
                row.append("█")
            elif top:
                row.append("▀")
            elif bot:
                row.append("▄")
            else:
                row.append(" ")
        # \x1b[30;107m = black text on bright-white background, only
        # for this row; \x1b[0m resets it before the newline, so the
        # background never extends past the code.
        rows.append("\x1b[30;107m" + "".join(row) + "\x1b[0m")
    return "\n".join(rows)


def node_name(link):
    """Display name of one node link ('' if it has none).

    Fragment after '#' (percent-decoded) for most schemes; the "ps"
    field inside the base64 JSON for vmess://. This is the name the
    user sees in the client — and the name a per-server node
    selection matches against (see _apply_include).
    """
    if link.startswith("vmess://"):
        rest = link[len("vmess://"):]
        if "#" in rest:
            rest = rest.split("#", 1)[0]
        try:
            return json.loads(b64_decode_loose(rest).decode(
                "utf-8", "replace")).get("ps") or ""
        except Exception:
            return ""
    if "#" in link:
        return urllib.parse.unquote(link.split("#", 1)[1])
    return ""


def _apply_include(links, include):
    """Filter node links to a per-server selection.

    include is a list of node names (from the agent's interactive
    pick, or a manual source's "include" in config.json). Empty /
    None = no filter, keep everything. Returns (kept_links,
    missing_names): a selected name that matches no link this fetch
    is "missing" — e.g. the protocol was removed on that server —
    so /status can say so instead of silently dropping it. A node
    added on the server AFTER the selection is NOT in the list and
    stays out until the user re-picks (confirmed 2026-12-05).
    """
    if not include:
        return list(links), []
    want = set(include)
    kept = [ln for ln in links if node_name(ln) in want]
    found = {node_name(ln) for ln in links}
    missing = [n for n in include if n not in found]
    return kept, missing


def rename_link(link, prefix):
    """Prefix a node name with [CC] / [DD] / [123.59] etc.

    All servers use the same node name "<J>", so without renaming
    the merged list would contain identical "<J> VLESS-WS-TLS"
    entries and the client cannot tell them apart (some clients also
    dedupe by name). The fragment after '#' is renamed; for vmess://
    the "ps" field inside the base64 JSON is renamed instead.
    """
    if link.startswith("vmess://"):
        rest = link[len("vmess://"):]
        frag = ""
        if "#" in rest:
            rest, frag = rest.split("#", 1)
        try:
            obj = json.loads(b64_decode_loose(rest).decode("utf-8", "replace"))
            ps = obj.get("ps", "") or ""
            obj["ps"] = "[%s] %s" % (prefix, ps) if ps else "[%s]" % prefix
            new = "vmess://" + base64.b64encode(
                json.dumps(obj, ensure_ascii=False).encode("utf-8")
            ).decode("ascii")
            if frag:
                new += "#" + urllib.parse.quote(
                    "[%s] %s" % (prefix, urllib.parse.unquote(frag)),
                    safe="",
                )
            return new
        except Exception:
            pass  # fall through to fragment rename
    if "#" in link:
        head, frag = link.split("#", 1)
        name = urllib.parse.unquote(frag)
        new_name = "[%s] %s" % (prefix, name) if name else "[%s]" % prefix
        return head + "#" + urllib.parse.quote(new_name, safe="")
    return link + "#" + urllib.parse.quote("[%s]" % prefix, safe="")


def server_id_for_url(url):
    """Stable identity for a source: the UUID in /<UUID>/sub[/v2rayn].

    The UUID does not change when the tunnel domain, IP or port
    changes, so a re-register with a new domain updates the SAME
    entry instead of creating a duplicate. URLs without a UUID
    fall back to a hash of the URL.
    """
    try:
        path = urllib.parse.urlparse(url).path.strip("/")
        parts = [x for x in path.split("/") if x]
        if len(parts) >= 2 and parts[-1] == "sub":
            return "uuid:" + parts[-2]
        if len(parts) >= 3 and parts[-2] == "sub" and parts[-1] in (
                "v2rayn", "auto", "clash", "sing-box", "shadowrocket", "throne"):
            return "uuid:" + parts[-3]
    except Exception:
        pass
    import hashlib
    return "hash:" + hashlib.sha256(url.encode()).hexdigest()[:16]


def valid_sub_url(url):
    """True if url looks like a 40版 subscription URL."""
    try:
        u = urllib.parse.urlparse(url)
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    parts = [x for x in u.path.strip("/").split("/") if x]
    if len(parts) >= 1 and parts[-1] == "sub":
        return True
    return (len(parts) >= 2 and parts[-2] == "sub" and parts[-1] in (
        "v2rayn", "auto", "clash", "sing-box", "shadowrocket", "throne"))


def _source_host_allowed(url):
    """SSRF guard for source URLs (v3.8).

    Rejects hosts that are private / reserved / link-local IPs
    (10/8, 172.16/12, 192.168/16, 169.254/16 incl. cloud metadata,
    0.0.0.0, ...). A hostname is resolved and EVERY resolved address
    must be global; a DNS failure does not block here — the fetch
    itself fails then, exactly as before. Loopback (127/8, ::1,
    "localhost") is allowed: that is the local self-register case.
    Returns True when the host may be fetched.
    """
    try:
        host = urllib.parse.urlparse(url).hostname
    except Exception:
        return False
    if not host:
        return False
    host_l = host.lower()
    if host_l == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_global)
    except ValueError:
        pass  # a hostname: resolve it below
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    addrs = []
    for info in infos:
        try:
            addrs.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    if not addrs:
        return True
    return all(a.is_loopback or a.is_global for a in addrs)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects when fetching a source (v3.8).

    valid_sub_url only checks the URL the agent reported; a redirect
    could otherwise send the merger's fetch to an internal address
    (SSRF) or a different subscription. A redirected source is
    rejected outright — sources are expected to serve directly.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code,
            "redirect refused (source URLs must serve directly)",
            headers, fp)


def _redact(text, secrets):
    """Replace every secret in a log line with *** (v3.8)."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


class Merger:
    def __init__(self, config):
        self.config = config
        self.cache_ttl = int(config.get("cache_ttl", 60))
        self.timeout = int(config.get("timeout", 8))
        self.stale_seconds = int(config.get("stale_seconds", 900))
        self.prune_after = int(config.get("prune_after_seconds", 86400))
        self.registry_path = config.get(
            "registry_file") or os.path.join(
                os.path.dirname(os.path.abspath(
                    config.get("_config_path", "config.json"))),
                "registry.json")
        self.lock = threading.Lock()
        self.cached = None  # (fetched_at, merged_b64, merged_plain, stats)
        self.registry, self.rotate_pending = self._load_registry()
        self._rl = {}  # rate-limit buckets: ip -> (window_start, count)

    # -- registry (auto-registered sources, persisted on disk) --
    def _load_registry(self):
        """Return (sources_dict, rotate_pending_set).

        The registry file is {"sources": [...], "rotate_pending": [...]}.
        rotate_pending (v3.4) is the set of source NAMES flagged for a
        credential rotation by menu option 3 (one-click rotate all):
        an agent whose name is flagged gets {"rotate": true} in its
        next register response, rotates locally, and re-reports with
        a new UUID — which clears the flag (see register_source).
        Old files without rotate_pending load as an empty set.
        """
        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                sources = {e["server_id"]: e for e in data["sources"]
                           if isinstance(e, dict) and e.get("server_id")
                           and e.get("url")}
                pending = data.get("rotate_pending") or []
                return sources, {str(x) for x in pending
                                 if isinstance(x, str) and x}
        except (FileNotFoundError, ValueError, OSError):
            pass
        return {}, set()

    def _save_registry(self):
        try:
            d = os.path.dirname(self.registry_path)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.registry_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"sources": list(self.registry.values()),
                           "rotate_pending": sorted(self.rotate_pending)},
                          f, ensure_ascii=False, indent=2)
            # v3.8: the registry holds every server's subscription URL
            # (with UUIDs) — it must stay 0600. os.replace keeps the
            # tmp file's mode, so chmod BEFORE the replace; a bare
            # open() would otherwise leave it 0644 under umask 022.
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.registry_path)
        except OSError as e:
            print("WARNING: could not save registry %s: %s"
                  % (self.registry_path, e), flush=True)

    def _rotate_name(self, entry):
        """The key rotate_pending uses for one registry entry: its
        name, or its server_id when it has no name (so a nameless
        source can still be flagged and cleared consistently)."""
        name = (entry.get("name") or "").strip()
        return name or entry.get("server_id", "")

    def _reload_rotate_pending(self):
        """Refresh rotate_pending from the registry file.

        --request-rotate-all runs as a separate process and writes
        the flags to the file; the long-running merger holds
        rotate_pending in memory, so it must re-read the file before
        deciding whether a reporting source was flagged — otherwise
        it would never see flags written after it started (and its
        next save would wipe them). Called at the start of
        register_source (under the lock). A missing/unreadable file
        leaves the in-memory set alone.
        """
        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            pending = data.get("rotate_pending") or []
            self.rotate_pending = {str(x) for x in pending
                                   if isinstance(x, str) and x}
        except (FileNotFoundError, ValueError, OSError):
            pass

    def request_rotate_all(self, local_uuid):
        """Flag every registered source except the local one (DD) for
        a credential rotation. local_uuid is this host's WIZ_UUID;
        the local source is the entry whose server_id is
        "uuid:<local_uuid>". Its NAME is excluded (not just its
        server_id): after DD rotates, its old entry (same name,
        old UUID) is still in the registry until pruned, and flagging
        that name would make DD rotate again on its next report.
        Returns the sorted list of flagged names."""
        local_sid = "uuid:" + (local_uuid or "").strip()
        local_name = ""
        local_entry = self.registry.get(local_sid)
        if local_entry is not None:
            local_name = self._rotate_name(local_entry)
        flagged = []
        with self.lock:
            for e in self.registry.values():
                name = self._rotate_name(e)
                if not name:
                    continue
                if local_name and name == local_name:
                    continue
                if name not in self.rotate_pending:
                    self.rotate_pending.add(name)
                flagged.append(name)
            self._save_registry()
        return sorted(set(flagged))

    def _prune_registry(self, now):
        dead = [sid for sid, e in self.registry.items()
                if now - float(e.get("last_seen", 0)) > self.prune_after]
        for sid in dead:
            del self.registry[sid]
        return bool(dead)

    def check_rate_limit(self, ip):
        """Per-IP register/unregister rate limit (v3.8).

        RATE_LIMIT_PER_MINUTE attempts per RATE_LIMIT_WINDOW seconds
        per client IP ("unix" for requests that arrived over the
        Unix socket, i.e. via nginx). Legit agents report once per
        5 minutes, so 30/min leaves ample headroom. Returns True
        when the attempt is allowed. Thread-safe (uses self.lock).
        """
        now = time.time()
        with self.lock:
            win_start, count = self._rl.get(ip, (now, 0))
            if now - win_start >= RATE_LIMIT_WINDOW:
                win_start, count = now, 0
            if count >= RATE_LIMIT_PER_MINUTE:
                return False
            self._rl[ip] = (win_start, count + 1)
            if len(self._rl) > 64:
                for k in [k for k, (s, _) in self._rl.items()
                          if now - s >= RATE_LIMIT_WINDOW * 2]:
                    del self._rl[k]
            return True

    def register_token_candidates(self):
        """(current, previous-or-None) REGISTER_TOKENs (v3.8).

        Menu option 6 rotates the token: the old one stays valid for
        REGISTER_TOKEN_GRACE_SECONDS so agents still reporting with
        it can be handed the new one in their next register response.
        After the grace window the old token is refused outright.
        A previous token with no rotation timestamp recorded is
        honored (operator-set by hand).
        """
        cur = (self.config.get("register_token") or "").strip()
        prev = (self.config.get("previous_register_token") or "").strip()
        if not prev or prev == cur:
            return cur, None
        grace = int(self.config.get("register_token_grace_seconds",
                                    REGISTER_TOKEN_GRACE_SECONDS))
        try:
            rotated_at = float(
                self.config.get("register_token_rotated_at") or 0)
        except (TypeError, ValueError):
            rotated_at = 0
        if rotated_at and time.time() - rotated_at > grace:
            return cur, None
        return cur, prev

    def check_register_token(self, presented):
        """Constant-time REGISTER_TOKEN check (v3.8).

        Returns (accepted, used_previous). used_previous tells the
        handler to hand the agent the current token in its response,
        so it can rewrite its own config and re-report with it.
        """
        if not presented:
            return False, False
        cur, prev = self.register_token_candidates()
        if cur and hmac.compare_digest(presented, cur):
            return True, False
        if prev and hmac.compare_digest(presented, prev):
            return True, True
        return False, False

    def register_source(self, data):
        """Validate + upsert one auto-registered source.

        Returns (entry, rotate_requested). rotate_requested (v3.4) is
        True when this source's name is in rotate_pending and it has
        NOT just rotated: the agent must rotate locally and
        re-report. The flag for a name is cleared only when a report
        arrives for that name with a DIFFERENT UUID than the one
        previously registered under it — that is the proof the agent
        rotated (its server_id is the UUID in its subscription URL,
        so a rotation changes it). A re-report with the SAME UUID
        leaves the flag set (the agent has not rotated yet) and is
        answered rotate:true again.

        Raises ValueError on a bad URL, RuntimeError when the URL
        does not actually serve a subscription (checked live).
        """
        url = (data.get("url") or "").strip()
        if not valid_sub_url(url):
            raise ValueError("bad subscription URL: %r" % url[:120])
        if not _source_host_allowed(url):
            raise ValueError(
                "source host not allowed (private/reserved address): %r"
                % (urllib.parse.urlparse(url).hostname or "")[:80])
        # Verify before accepting: a typo'd URL must never enter the merge.
        links = self.fetch_source({"url": url})
        now = time.time()
        sid = server_id_for_url(url)
        new_host = (urllib.parse.urlparse(url).hostname or "").lower()
        with self.lock:
            # Pick up flags written by --request-rotate-all (a
            # separate process) since this server started.
            self._reload_rotate_pending()
            old = self.registry.get(sid, {})
            # v3.8 host pinning: the first registration records the
            # URL's host; afterwards only the SAME host may update
            # this server_id. A different host for a FRESH entry is
            # refused and logged — that is the impersonation shape
            # (a leaked REGISTER_TOKEN alone must not let anyone
            # point an existing server at their own subscription).
            # A different host is accepted only once the old entry
            # has gone stale (no report for stale_seconds): that is
            # how a real tunnel-domain change recovers on its own,
            # at most stale_seconds after the change, with no manual
            # step. Entries written before v3.8 have no host recorded
            # yet — the first v3.8 report pins it, no gate applied.
            old_host = (old.get("host") or "").lower()
            if old and old_host and new_host != old_host:
                age = now - float(old.get("last_seen", 0))
                if age <= self.stale_seconds:
                    print("WARNING: refusing register for %s: host changed "
                          "%s -> %s while the old entry is still fresh "
                          "(last report %ds ago)" % (sid, old_host, new_host,
                                                    int(age)), flush=True)
                    raise ValueError(
                        "host changed for this server (was %s, now %s) — "
                        "wait for the old entry to go stale or remove it "
                        "from the registry first" % (old_host, new_host))
                print("WARNING: register for %s changes host %s -> %s "
                      "after the old entry went stale (%ds silent)"
                      % (sid, old_host, new_host,
                         int(age)), flush=True)
            # v3.8 source cap: a leaked REGISTER_TOKEN must not be
            # able to flood the registry with fake sources (each one
            # costs a fetch on every merge). Updates to an existing
            # server_id do not count against the cap.
            if not old and len(self.registry) >= MAX_SOURCES:
                raise ValueError(
                    "too many registered sources (max %d)" % MAX_SOURCES)
            eff_name = (data.get("name") or old.get("name") or "").strip() or sid
            # Was this name previously registered under a different
            # UUID? If so, the agent rotated and this re-report is
            # the proof: clear the flag (do not ask it to rotate
            # again). Otherwise, if the name is flagged, ask for a
            # rotation. A same-UUID re-report keeps the flag.
            prev_sids = {e["server_id"] for e in self.registry.values()
                         if self._rotate_name(e) == eff_name}
            rotate_requested = False
            if prev_sids and sid not in prev_sids \
                    and eff_name in self.rotate_pending:
                self.rotate_pending.discard(eff_name)
            elif eff_name in self.rotate_pending:
                rotate_requested = True
            entry = {
                "server_id": sid,
                "url": url,
                "host": new_host,  # v3.8: pinned at first registration
                "name": (data.get("name") or old.get("name") or "").strip(),
                "prefix": (data.get("prefix") or old.get("prefix") or "").strip(),
                "hostname": (data.get("hostname") or old.get("hostname") or "").strip(),
                "first_seen": old.get("first_seen", now),
                "last_seen": now,
                "last_count": len(links),
            }
            # Per-server node selection (v3.1): the agent sends the
            # names the user picked at install time. "include" present
            # = the selection is managed by this server: a non-empty
            # list sets the allowlist, an empty list clears it (all
            # nodes). Key ABSENT (old agent) = leave the stored
            # selection alone, so an old agent re-reporting can never
            # silently wipe a selection.
            if "include" in data:
                inc = data["include"]
                if not isinstance(inc, list) or \
                        not all(isinstance(x, str) for x in inc):
                    raise ValueError("include must be a list of node names")
                entry["include"] = [x.strip() for x in inc if x.strip()]
            else:
                entry["include"] = list(old.get("include") or [])
            self.registry[sid] = entry
            if self._prune_registry(now):
                pass
            self._save_registry()
            self.cached = None
        return entry, rotate_requested

    def unregister_source(self, data):
        sid = (data.get("server_id") or "").strip()
        if not sid and data.get("url"):
            sid = server_id_for_url(data["url"])
        if not sid:
            raise ValueError("need server_id or url")
        with self.lock:
            entry = self.registry.get(sid)
            if entry is not None:
                # v3.8: unregister is gated the same way as register —
                # otherwise a leaked REGISTER_TOKEN could delete a
                # real server and re-register it pointing elsewhere.
                # The agent always unregisters with its own URL; a
                # server_id-only unregister of a FRESH entry is
                # refused. A stale entry (or one written before v3.8
                # with no host pinned) may be removed either way.
                age = time.time() - float(entry.get("last_seen", 0))
                if age <= self.stale_seconds:
                    url = (data.get("url") or "").strip()
                    pinned = (entry.get("host") or "").lower()
                    if url:
                        host = (urllib.parse.urlparse(url).hostname
                                or "").lower()
                        if pinned and host != pinned:
                            raise ValueError(
                                "host changed for this server — "
                                "unregister refused")
                    elif pinned:
                        raise ValueError(
                            "unregister needs the source URL while "
                            "the entry is still fresh")
            removed = self.registry.pop(sid, None) is not None
            if removed:
                self._save_registry()
                self.cached = None
        return removed

    def active_sources(self):
        """Manual sources + fresh registered ones, prefix-resolved.

        Returns (resolved_list, stale_list). Stale = registered but
        silent for > stale_seconds: shown in /status, excluded
        from the merge.
        """
        now = time.time()
        manual = [{"url": s["url"], "name": s.get("name", ""),
                   "prefix": s.get("prefix", ""), "source": "manual",
                   "hostname": s.get("hostname", ""),
                   "include": list(s.get("include") or [])}
                  for s in self.config.get("sources", [])
                  if isinstance(s, dict) and s.get("url")]
        fresh, stale = [], []
        for e in sorted(self.registry.values(),
                        key=lambda x: x.get("first_seen", 0)):
            item = {"url": e["url"], "name": e.get("name", ""),
                    "prefix": e.get("prefix", ""),
                    "source": "registered",
                    "hostname": e.get("hostname", ""),
                    "server_id": e["server_id"],
                    "include": list(e.get("include") or []),
                    "last_seen": e.get("last_seen", 0),
                    "last_count": e.get("last_count", 0)}
            age = now - float(e.get("last_seen", 0))
            item["last_seen_age"] = int(age)
            if age <= self.stale_seconds:
                fresh.append(item)
            else:
                stale.append(item)
        resolved = resolve_prefixes(manual + fresh)
        for entry in resolved:
            entry["source"] = entry["src"].get("source", "manual")
            entry["hostname"] = entry["src"].get("hostname", "")
            entry["server_id"] = entry["src"].get("server_id", "")
            entry["last_seen_age"] = entry["src"].get("last_seen_age")
        return resolved, stale

    def fetch_source(self, src):
        url = src["url"]
        if not _source_host_allowed(url):
            raise RuntimeError(
                "source host not allowed (private/reserved address)")
        if urllib.parse.urlparse(url).scheme == "http":
            # v3.8: plain http means the UUID and node credentials
            # travel unencrypted — say so in the log (host only, the
            # URL itself holds the UUID and must never be logged).
            # stderr, not stdout: --list-nodes prints machine-parsed
            # node names on stdout and must stay clean.
            print("WARNING: fetching source %s over plain http:// "
                  "(no TLS: UUIDs and node credentials travel "
                  "unencrypted — prefer the tunnel https:// URL)"
                  % (urllib.parse.urlparse(url).hostname or "?"),
                  flush=True, file=sys.stderr)
        req = urllib.request.Request(url, headers={"User-Agent": "sub-merge/3.0"})
        # v3.8: no redirects (a redirect could send this fetch to an
        # internal address), and read at most 1MB + 1 byte — anything
        # bigger is rejected instead of being held in memory.
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=self.timeout) as resp:
            if resp.status != 200:
                raise RuntimeError("HTTP %s" % resp.status)
            body = resp.read(MAX_SUB_BYTES + 1)
        if len(body) > MAX_SUB_BYTES:
            raise RuntimeError("subscription too large (>%d bytes)"
                               % MAX_SUB_BYTES)
        links = decode_sub_body(body)
        if not links:
            raise RuntimeError("empty subscription (no node links decoded)")
        # Return raw links; renaming + dedupe happen in merged(), where
        # dedupe is on the ORIGINAL link — the same underlying node
        # (same server/port/credentials) listed by two sources must
        # appear once, not once per server prefix.
        return links

    def merged(self, force=False):
        now = time.time()
        with self.lock:
            if (not force and self.cached
                    and now - self.cached[0] < self.cache_ttl):
                return self.cached[1:]
            stats = []
            all_links = []
            seen = set()
            resolved, stale = self.active_sources()
            # v3.8: fetch sources in parallel (was serial, one 8s
            # timeout each — a few slow sources stalled every merge).
            # Results are collected first and processed below in the
            # original source order, so the merged output is byte-for-
            # byte what the serial version produced. Total cap 30s:
            # a source that is still fetching then counts as failed.
            fetched = {}
            if resolved:
                def _do(entry):
                    try:
                        return (True, self.fetch_source(entry["src"]))
                    except Exception as e:  # noqa: BLE001 - per-source
                        return (False, e)
                workers = min(8, len(resolved))
                deadline = time.time() + 30
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = [ex.submit(_do, e) for e in resolved]
                    for i, fut in enumerate(futs):
                        remain = deadline - time.time()
                        if remain <= 0:
                            fetched[i] = (False, RuntimeError(
                                "fetch timed out (30s total cap)"))
                            continue
                        try:
                            fetched[i] = fut.result(timeout=remain)
                        except FuturesTimeout:
                            fetched[i] = (False, RuntimeError(
                                "fetch timed out (30s total cap)"))
            for idx, entry in enumerate(resolved):
                src = entry["src"]
                prefix = entry["prefix"]
                name = entry["name"]
                try:
                    ok, res = fetched[idx]
                    if not ok:
                        raise res
                    links = res
                    kept_links, missing = _apply_include(
                        links, src.get("include"))
                    kept = 0
                    for ln in kept_links:
                        if ln in seen:
                            continue
                        seen.add(ln)
                        all_links.append(rename_link(ln, prefix))
                        kept += 1
                    stats.append({"name": name, "prefix": prefix,
                                  "derived_from": entry["derived_from"],
                                  "source": entry.get("source", "manual"),
                                  "hostname": entry.get("hostname", ""),
                                  "last_seen_age": entry.get("last_seen_age"),
                                  "ok": True, "count": len(links),
                                  "kept": kept, "error": "",
                                  "include": list(src.get("include") or []),
                                  "missing": missing})
                except Exception as e:  # one dead source must not kill the merge
                    stats.append({"name": name, "prefix": prefix,
                                  "derived_from": entry["derived_from"],
                                  "source": entry.get("source", "manual"),
                                  "hostname": entry.get("hostname", ""),
                                  "last_seen_age": entry.get("last_seen_age"),
                                  "ok": False, "count": 0, "kept": 0,
                                  "error": str(e)[:200],
                                  "include": list(src.get("include") or []),
                                  "missing": []})
            # Stale registered sources: not merged, but visible in /status
            # so a silent server is noticed instead of silently vanishing.
            for item in stale:
                prefix, kind = derive_prefix(item, 0)
                stats.append({"name": item.get("name") or prefix,
                              "prefix": prefix, "derived_from": kind,
                              "source": "registered", "hostname": item.get("hostname", ""),
                              "last_seen_age": item.get("last_seen_age"),
                              "ok": False, "count": 0, "kept": 0,
                              "error": "stale: no report for %ds (agent down / tunnel changed?)"
                                       % item.get("last_seen_age", 0),
                              "include": list(item.get("include") or []),
                              "missing": []})
            plain = "\n".join(all_links) + ("\n" if all_links else "")
            b64 = base64.b64encode(plain.encode("utf-8")).decode("ascii")
            result = (b64, plain, stats)
            self.cached = (now,) + result
            return result


def stat_summary(s):
    """One-line count text for / and /status: 'N 个节点', or with a
    per-server selection '已选 X / 共 Y 个节点' (+ which selected
    names vanished from the subscription, if any)."""
    if not s["ok"]:
        return "失败：%s" % (s["error"] or "?")
    if s.get("include"):
        text = "已选 %d / 共 %d 个节点" % (s["kept"], s["count"])
        if s.get("missing"):
            names = "、".join(s["missing"][:3])
            if len(s["missing"]) > 3:
                names += " 等 %d 个" % len(s["missing"])
            text += "（已选的 %s 不在订阅里了）" % names
        return text
    return "%d 个节点" % s["count"]


def format_status_text(data):
    """Chinese terminal rendering of a /status JSON dict, mirroring
    the browser status page (same labels, same per-source lines):
    version, total, registered count, then one line per source
    "[prefix] name：summary，上次上报 N 秒前". Used by menu.sh
    option 2 and install.sh's local check, so the terminal shows
    Chinese like the web page instead of raw JSON. Returns "" on
    bad input (caller prints its own error)."""
    if not isinstance(data, dict) or not isinstance(data.get("sources"), list):
        return ""
    stats = data["sources"]
    lines = ["sub-merge 合并订阅状态",
             "版本：%s" % data.get("version", VERSION),
             "合并节点总数：%d" % (data.get("total") or 0),
             "已注册服务器：%d 台" % len(stats)]
    if not stats:
        lines.append("还没有服务器注册进来，合并订阅是空的。请在合并器那台服务器上重新跑一遍一键安装（会自动注册本机），再在 CC、Oracle 等服务器上装 agent，5 分钟内就会出现在这里。")
    else:
        for s in stats:
            s2 = {"ok": bool(s.get("ok")), "count": s.get("count") or 0,
                  "kept": s.get("kept") or 0, "error": s.get("error") or "",
                  "include": s.get("include") or [],
                  "missing": s.get("missing") or []}
            line = "[%s] %s：%s" % (s.get("prefix", ""), s.get("name", ""),
                                   stat_summary(s2))
            age = s.get("last_seen_age")
            if age is not None:
                line += "，上次上报 %d 秒前" % age
            lines.append(line)
    return "\n".join(lines)


def _random_token(nbytes=24):
    return base64.urlsafe_b64encode(
        os.urandom(nbytes)).decode().rstrip("=").replace("-", "x").replace("_", "y")


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["_config_path"] = os.path.abspath(path)
    changed = False
    for key in ("token", "register_token"):
        if not cfg.get(key) or "CHANGE-ME" in str(cfg.get(key)):
            cfg[key] = _random_token()
            changed = True
            print("Generated %s and saved it to %s — keep it safe, "
                  "it is the merged link / register password."
                  % (key, path), flush=True)
    if changed:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in cfg.items()
                       if not k.startswith("_")}, f, indent=2)
        # v3.8: the config holds both tokens — keep it 0600 (see
        # _save_registry for why the chmod goes before the replace).
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    if cfg.get("token") == cfg.get("register_token"):
        raise SystemExit("config %s: token and register_token must differ "
                         "(one is public in the link, one is the agent secret)"
                         % path)
    for i, src in enumerate(cfg.get("sources") or []):
        if not isinstance(src, dict) or "CHANGE-ME" in src.get("url", ""):
            raise SystemExit(
                "config %s: manual source #%d still has a placeholder URL — "
                "remove it (v3 auto-registers) or fill in a real URL"
                % (path, i + 1))
    return cfg


def parse_listen(cfg):
    """Return ("unix", path) or ("tcp", host, port).

    Config `listen`: "unix:/run/sub-merge/sub-merge.sock" (v2.0 default)
    or "tcp:127.0.0.1:25900". Legacy host/port keys still work.
    """
    listen = (cfg.get("listen") or "").strip()
    if listen.startswith("unix:"):
        return ("unix", listen[len("unix:"):].strip() or DEFAULT_SOCKET)
    if listen.startswith("tcp:"):
        rest = listen[len("tcp:"):]
        host, _, port = rest.rpartition(":")
        return ("tcp", host or "127.0.0.1", int(port or 25900))
    if cfg.get("socket"):
        return ("unix", cfg["socket"])
    if cfg.get("host") or cfg.get("port"):
        return ("tcp", cfg.get("host", "127.0.0.1"),
                int(cfg.get("port", 25900)))
    return ("unix", DEFAULT_SOCKET)


class ThreadingUnixServer(socketserver.ThreadingMixIn,
                         socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(cfg, handler):
    """Bind the merger, auto-picking a free port on TCP conflict.

    Unix socket: stale socket file is removed first; the socket is
    chmod 0660 owned by group www-data so nginx can proxy to it
    (v3.8 — was 0666, world-writable). If the www-data group does
    not exist on this system the socket stays 0666 and a warning is
    logged, so the proxy never breaks on a non-Debian host. No TCP
    port is used at all, so sing-box / s-ui nodes can never collide
    with it.
    TCP: try the configured port, then +1..+10, then 49152..49251
    (dynamic range — nodes never live there, and the reserved
    s-ui range 20390-29023 is skipped outright). Returns
    (server, listen_description).
    """
    kind = parse_listen(cfg)
    if kind[0] == "unix":
        path = kind[1]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        server = ThreadingUnixServer(path, handler)
        try:
            import grp
            os.chown(path, -1, grp.getgrnam("www-data").gr_gid)
            os.chmod(path, 0o660)
        except Exception as e:
            try:
                os.chmod(path, 0o666)
            except OSError:
                pass
            print("WARNING: could not restrict socket to www-data "
                  "(0660): %s — keeping 0666" % e, flush=True)
        return server, "unix:%s" % path
    _, host, preferred = kind
    candidates = [preferred]
    candidates += [preferred + i for i in range(1, 11)]
    candidates += list(range(49152, 49252))
    last_err = None
    for port in candidates:
        if port != preferred and is_reserved_port(port):
            continue
        if port != preferred and port < 49152 and is_reserved_port(port):
            continue
        try:
            server = ThreadingHTTPServer((host, port), handler)
            if port != preferred:
                print("WARNING: TCP port %d busy or reserved, using %d "
                      "instead (update the nginx proxy if you use one)"
                      % (preferred, port), flush=True)
            if is_reserved_port(port):
                print("WARNING: TCP port %d is inside a node-port range "
                      "(s-ui xray uses 20390-29023) — prefer the Unix "
                      "socket listen mode" % port, flush=True)
            return server, "tcp:%s:%d" % (host, port)
        except OSError as e:
            last_err = e
            continue
    raise SystemExit("could not bind any TCP port (last error: %s)" % last_err)


def make_handler(merger, token, register_token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # v3.8: drop idle connections instead of letting one slow
        # client hold a thread forever (DoS guard).
        request_timeout = SOCKET_TIMEOUT

        def setup(self):
            self.request.settimeout(self.request_timeout)
            super().setup()

        def log_message(self, fmt, *args):  # keep stdout clean
            try:
                msg = fmt % args
            except Exception:
                msg = fmt
            # v3.8: the request line holds the URL, and the URL holds
            # a token — never write either token to the journal.
            cur, prev = merger.register_token_candidates()
            msg = _redact(msg, (token, register_token, cur, prev))
            sys.stderr.write("[%s] %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), msg))

        def _client_ip(self):
            """Client key for rate limiting: peer IP on TCP, "unix"
            for requests that arrived over the Unix socket (via
            nginx — there is no peer IP on a socket)."""
            addr = self.client_address
            if isinstance(addr, tuple) and addr:
                return str(addr[0])
            return "unix"

        def _send(self, code, body, ctype, extra_headers=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or []):
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _merged_url(self):
            host = (self.headers.get("Host") or "localhost").strip()
            bare = host.split(":")[0]
            # Tunnel / domain hosts are https; localhost / plain IPs are http.
            # The '#...' fragment names the subscription in clients that
            # do not read the Profile-Title header (v2rayNG etc.); it is
            # stripped before the request, so the server never sees it.
            scheme = "https" if ("." in bare and not bare[0].isdigit()) else "http"
            return "%s://%s/%s/sub#%s" % (scheme, host, token,
                                          PROFILE_TITLE_FRAG)

        def do_GET(self):
            self._handle()

        def do_HEAD(self):
            self._handle()

        def do_POST(self):
            self._handle_post()

        def _handle_post(self):
            # v3.8: rate-limit first, so a flood cannot even reach
            # the token check (and cannot be used to guess tokens).
            if not merger.check_rate_limit(self._client_ip()):
                self._send(429, "rate limited\n",
                           "text/plain; charset=utf-8")
                return
            path = urllib.parse.urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            # v3.8: the register token may arrive in the
            # X-Register-Token header (new agents) or in the URL
            # path (old agents — kept for compatibility). A bare
            # /register or /unregister path needs the header.
            presented = (self.headers.get("X-Register-Token") or "")
            action = None
            if len(parts) == 2 and parts[1] in ("register", "unregister"):
                presented = presented or parts[0]
                action = parts[1]
            elif len(parts) == 1 and parts[0] in ("register", "unregister"):
                action = parts[0]
            if action is None:
                self._send(403, "forbidden\n", "text/plain; charset=utf-8")
                return
            # v3.8: constant-time token comparison, and a rotated-away
            # token is still accepted inside its grace window (the
            # agent is handed the current token in the response).
            ok, used_previous = merger.check_register_token(presented)
            if not ok:
                self._send(403, "forbidden\n", "text/plain; charset=utf-8")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 8192:
                self._send(400, "bad request: empty or oversized body\n",
                           "text/plain; charset=utf-8")
                return
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("body must be a JSON object")
            except Exception as e:
                self._send(400, "bad request: invalid JSON (%s)\n" % e,
                           "text/plain; charset=utf-8")
                return
            try:
                if action == "register":
                    entry, rotate_requested = merger.register_source(data)
                    resp = {"ok": True, "server_id": entry["server_id"],
                            "url": entry["url"],
                            "last_count": entry.get("last_count", 0)}
                    if rotate_requested:
                        # v3.4 one-click rotate all: this source was
                        # flagged by menu option 3. Its agent rotates
                        # locally (agent/rotate.sh) and re-reports
                        # with a new UUID, which clears the flag.
                        # The key is ABSENT when not flagged, so an
                        # old agent (which ignores unknown keys)
                        # behaves exactly as before.
                        resp["rotate"] = True
                    if used_previous:
                        # v3.8 (menu option 6 rotated the token):
                        # this agent is still on the old token —
                        # hand it the current one so it can rewrite
                        # its own config and re-report with it.
                        resp["register_token"] = merger.config.get(
                            "register_token", "")
                    self._send(200, json.dumps(resp, ensure_ascii=False),
                               "application/json; charset=utf-8")
                else:
                    removed = merger.unregister_source(data)
                    self._send(200, json.dumps(
                        {"ok": True, "removed": removed}, ensure_ascii=False),
                        "application/json; charset=utf-8")
            except ValueError as e:
                self._send(400, "bad request: %s\n" % e,
                           "text/plain; charset=utf-8")
            except Exception as e:
                self._send(400, "register failed: %s\n" % str(e)[:200],
                           "text/plain; charset=utf-8")

        def _handle(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                # v3.8: the old homepage fetched the whole merge and
                # listed every server's name and node count with no
                # token at all. Now it answers only that the service
                # is up — the status page (behind the token) still
                # has the per-server detail.
                self._send(200, "服务正常\n", "text/plain; charset=utf-8")
                return
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and hmac.compare_digest(parts[0], token) \
                    and parts[1] in ("sub", "sub.txt", "status", "qr"):
                if parts[1] == "qr":
                    svg = qr_svg(self._merged_url(), px=240)
                    if not svg:
                        self._send(404, "qr too long\n", "text/plain; charset=utf-8")
                    else:
                        self._send(200, svg, "image/svg+xml; charset=utf-8")
                elif parts[1] == "status":
                    b64, plain, stats = merger.merged()
                    total = len([ln for ln in plain.splitlines() if ln.strip()])
                    # 浏览器打开显示中文页面；curl / 程序请求仍返回 JSON，
                    # 这样已有的测试和脚本不受影响。
                    if "text/html" in (self.headers.get("Accept") or ""):
                        if stats:
                            rows = "".join(
                                "<li>[%s] %s：%s%s</li>" % (
                                    html.escape(s["prefix"]),
                                    html.escape(s["name"]),
                                    html.escape(stat_summary(s)),
                                    ("，上次上报 %d 秒前" % s["last_seen_age"])
                                    if s.get("last_seen_age") is not None else "")
                                for s in stats)
                            body = "<ul>%s</ul>" % rows
                        else:
                            body = ("<p style='color:red'>还没有服务器注册进来，"
                                    "所以合并订阅是空的。请在合并器那台服务器上重新跑一遍"
                                    "一键安装（会自动注册本机），再在 CC、Oracle 等服务器上"
                                    "装 agent，5 分钟内就会出现在这里。</p>")
                        page = (
                            "<html><head><meta charset=utf-8>"
                            "<title>sub-merge 状态</title></head><body>"
                            "<h1>sub-merge 合并订阅状态</h1>"
                            "<p>版本：%s</p>"
                            "<p>合并节点总数：<b>%d</b></p>"
                            "<p>已注册服务器：<b>%d</b> 台</p>%s"
                            "<p>扫码添加订阅（备注名：合并订阅）：</p>%s"
                            "<p>合并订阅链接：<code>%s</code></p>"
                            "</body></html>" % (VERSION, total, len(stats), body,
                                                qr_svg(self._merged_url(), px=120),
                                                html.escape(self._merged_url())))
                        self._send(200, page, "text/html; charset=utf-8")
                    else:
                        self._send(200, json.dumps(
                            {"version": VERSION, "total": total,
                             "sources": stats}, ensure_ascii=False, indent=2),
                            "application/json; charset=utf-8")
                elif parts[1] == "sub.txt":
                    _, plain, _ = merger.merged()
                    # 浏览器打开看明文代码时，显示带 240px 二维码的页面；
                    # 客户端拉订阅时（Accept 里没有 text/html）仍返回
                    # 原始明文，不影响任何客户端。
                    if "text/html" in (self.headers.get("Accept") or ""):
                        total = len([ln for ln in plain.splitlines()
                                     if ln.strip()])
                        page = (
                            "<html><head><meta charset=utf-8>"
                            "<title>合并订阅</title></head><body>"
                            "<h1>合并订阅</h1>"
                            "<p>合并节点总数：<b>%d</b></p>"
                            "<p>扫码添加订阅（备注名：合并订阅）：</p>%s"
                            "<p>合并订阅链接：<code>%s</code></p>"
                            "<p>明文订阅（一行一个节点）：</p><pre>%s</pre>"
                            "</body></html>" % (
                                total, qr_svg(self._merged_url(), px=240),
                                html.escape(self._merged_url()),
                                html.escape(plain)))
                        self._send(200, page, "text/html; charset=utf-8")
                        return
                    # #profile-title is the in-content name: clients that
                    # decode the subscription see it as the profile name.
                    # Plain text (not base64:) so Shadowrocket, Karing,
                    # Surge, Quantumult X and the rest all read it; the
                    # HTTP headers below are the first-priority name
                    # (Hiddify / Clash / Marzban style).
                    titled = "#profile-title: %s\n%s" % (
                        PROFILE_TITLE, plain)
                    self._send(200, titled, "text/plain; charset=utf-8",
                               extra_headers=_PROFILE_HEADERS)
                else:
                    b64, plain, _ = merger.merged()
                    if "text/html" in (self.headers.get("Accept") or ""):
                        total = len([ln for ln in plain.splitlines()
                                     if ln.strip()])
                        titled_plain = "#profile-title: %s\n%s" % (
                            PROFILE_TITLE, plain)
                        titled_b64 = base64.b64encode(
                            titled_plain.encode("utf-8")).decode("ascii")
                        page = (
                            "<html><head><meta charset=utf-8>"
                            "<title>合并订阅</title></head><body>"
                            "<h1>合并订阅</h1>"
                            "<p>合并节点总数：<b>%d</b></p>"
                            "<p>扫码添加订阅（备注名：合并订阅）：</p>%s"
                            "<p>合并订阅链接：<code>%s</code></p>"
                            "<p>base64 订阅代码（客户端直接粘贴上面链接就行，"
                            "不用手动复制这段）：</p><pre>%s</pre>"
                            "</body></html>" % (
                                total, qr_svg(self._merged_url(), px=240),
                                html.escape(self._merged_url()),
                                html.escape(titled_b64)))
                        self._send(200, page, "text/html; charset=utf-8")
                        return
                    titled_plain = "#profile-title: %s\n%s" % (
                        PROFILE_TITLE, plain)
                    titled_b64 = base64.b64encode(
                        titled_plain.encode("utf-8")).decode("ascii")
                    self._send(200, titled_b64, "text/plain; charset=utf-8",
                               extra_headers=_PROFILE_HEADERS)
                return
            self._send(404, "not found\n", "text/plain; charset=utf-8")

    return Handler


def main():
    import argparse
    ap = argparse.ArgumentParser(description="sub-merge %s" % VERSION)
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--listen", default=None,
                    help="override config listen, e.g. unix:/tmp/sub-merge.sock or tcp:127.0.0.1:25900")
    ap.add_argument("--qr-text", default=None, metavar="URL",
                    help="print the QR code for URL as terminal text and exit (used by install.sh)")
    ap.add_argument("--list-nodes", default=None, metavar="URL",
                    help="print this subscription's node names, numbered, and exit (used by install-agent.sh to let the user pick nodes)")
    ap.add_argument("--format-status", action="store_true",
                    help="read a /status JSON dict from stdin and print it as Chinese terminal text, then exit (used by menu.sh and install.sh so the terminal shows Chinese like the web page)")
    ap.add_argument("--request-rotate-all", default=None, metavar="LOCAL_UUID",
                    help="flag every registered source except the one with this UUID (this host) for a credential rotation, then exit (used by menu.sh option 3, one-click rotate all servers)")
    args = ap.parse_args()
    if args.request_rotate_all is not None:
        cfg = load_config(args.config)
        merger = Merger(cfg)
        flagged = merger.request_rotate_all(args.request_rotate_all)
        if flagged:
            print("rotate requested for: %s" % ", ".join(flagged))
        else:
            print("rotate requested for: (none — no other registered sources)")
        return 0
    if args.qr_text is not None:
        out = qr_text(args.qr_text)
        if not out:
            print("qr too long\n", file=sys.stderr)
            return 1
        print(out)
        return 0
    if args.format_status:
        try:
            data = json.load(sys.stdin)
        except Exception:
            print("format-status: stdin is not JSON", file=sys.stderr)
            return 1
        out = format_status_text(data)
        if not out:
            print("format-status: not a /status dict", file=sys.stderr)
            return 1
        print(out)
        return 0
    if args.list_nodes is not None:
        try:
            links = Merger({"cache_ttl": 60, "timeout": 8}).fetch_source(
                {"url": args.list_nodes})
        except Exception as e:
            print("list-nodes failed: %s" % e, file=sys.stderr)
            return 1
        for i, ln in enumerate(links, 1):
            print("%d) %s" % (i, node_name(ln)))
        return 0
    cfg = load_config(args.config)
    if args.listen:
        cfg["listen"] = args.listen
    merger = Merger(cfg)
    token = cfg["token"]
    server, listen_desc = make_server(
        cfg, make_handler(merger, token, cfg["register_token"]))
    print("sub-merge %s listening on %s" % (VERSION, listen_desc), flush=True)
    # v3.8: startup lines go to the journal — print only the first
    # 4 chars of each token, never the full value. The full tokens
    # are in /etc/sub-merge/config.json (0600) and in the install
    # output's SAVE THESE block, which reads them from the config.
    print("merged subscription: %s/%s/sub" % (
        listen_desc, token[:4] + "..."), flush=True)
    print("register endpoint: %s/%s/register (agent secret, never public)"
          % (listen_desc, cfg["register_token"][:4] + "..."), flush=True)
    resolved, stale = merger.active_sources()
    print("sources: %s" % ", ".join(
        "[%s] %s (%s, %s)" % (e["prefix"], e["name"], e["derived_from"],
                              e.get("source", "manual"))
        for e in resolved) or "(none yet — agents register themselves)", flush=True)
    if stale:
        print("stale: %d registered source(s) silent > %ds"
              % (len(stale), merger.stale_seconds), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
