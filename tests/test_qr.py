#!/usr/bin/env python3
"""QR tests: qr_modules / qr_svg encode text that a real scanner
(zbarimg, when available) decodes back exactly, for the merged-link
length and for short / long texts. Run: python3 tests/test_qr.py
"""
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from sub_merge import qr_modules, qr_svg, qr_text


def parse_qr_text(out):
    """Parse qr_text() ANSI output back into the module grid (without
    the quiet zone), or None if the output is malformed. This proves
    the terminal rendering encodes exactly the same modules as
    qr_svg (which zbar already verified), so the terminal code scans
    to the same text."""
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)
    rows = out.strip("\n").split("\n")
    if not rows:
        return None
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        return None
    total = width
    grid = [[False] * total for _ in range(total * 2)]
    for i, row in enumerate(rows):
        for c, ch in enumerate(row):
            if ch == "█":
                grid[2 * i][c] = grid[2 * i + 1][c] = True
            elif ch == "▀":
                grid[2 * i][c] = True
            elif ch == "▄":
                grid[2 * i + 1][c] = True
            elif ch == " ":
                pass
            else:
                return None
    quiet = 2
    size = total - quiet * 2
    return [[grid[r + quiet][c + quiet] for c in range(size)]
            for r in range(size)]

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (
        (" " + str(extra)) if extra is not None and not ok else ""))


def main():
    texts = [
        "https://dd.corg.cc.cd/De2dto9VBhWtdveLLy4TMP5snR1cnPwu/sub",
        "https://dd.corg.cc.cd/De2dto9VBhWtdveLLy4TMP5snR1cnPwu/sub"
        "#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85",
        "HELLO WORLD",
        "https://example.com/a",
        "x" * 100,
        "https://age-unsigned-sail-tract.trycloudflare.com/"
        "De2dto9VBhWtdveLLy4TMP5snR1cnPwu/sub",
    ]
    # Too long for version 6-L (> ~130 chars): no QR, page shows link only.
    check("too-long text returns no QR", qr_modules("x" * 200) is None)
    check("too-long text qr_svg is empty", qr_svg("x" * 200) == "")
    check("too-long text qr_text is empty", qr_text("x" * 200) == "")
    svg = qr_svg(texts[0], px=120)
    check("status QR is small (120px)", 'width="120"' in svg, svg[:60])
    check("qr_svg is an SVG", svg.strip().startswith("<svg"))
    # Terminal QR: same matrix as the SVG, round-tripped through the
    # ANSI half-block rendering (so it scans to the same text).
    for txt in texts:
        m = qr_modules(txt)
        if m is None:
            continue
        parsed = parse_qr_text(qr_text(txt))
        check("qr_text round-trips len %d" % len(txt), parsed == m, parsed)
    t = qr_text(texts[1])
    check("qr_text uses bright white (107), not grey-looking plain white (47)",
          "\x1b[30;107m" in t and "\x1b[47m" not in t, t[:20])
    check("qr_text resets colors at the end of every row (no background bleed)",
          all(line.endswith("\x1b[0m") for line in t.split("\n")), t[:40])
    check("qr_text is compact (quiet zone 2)",
          len(re.sub(r"\x1b\[[0-9;]*m", "", t).split("\n")[0]) ==
          len(qr_modules(texts[1])) + 4, t[:40])
    check("qr_text uses half-block characters",
          any(ch in t for ch in ("▀", "▄", "█")), t[:40])
    out = subprocess.run(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"),
         "--qr-text", texts[1]], capture_output=True, text=True)
    check("sub_merge.py --qr-text CLI works",
          out.returncode == 0 and "▀" in out.stdout, out.stdout[:40])
    out = subprocess.run(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"),
         "--qr-text", "x" * 200], capture_output=True, text=True)
    check("sub_merge.py --qr-text too long fails cleanly",
          out.returncode != 0 and "qr too long" in out.stderr, out.stderr[:40])

    if not shutil.which("zbarimg"):
        print("zbarimg not available — decode checks skipped")
    else:
        try:
            from PIL import Image
        except ImportError:
            print("PIL not available — decode checks skipped")
        else:
            for i, txt in enumerate(texts):
                m = qr_modules(txt)
                check("qr_modules for len %d" % len(txt), m is not None)
                if m is None:
                    continue
                size, quiet, scale = len(m), 4, 8
                total = size + quiet * 2
                img = Image.new("RGB", (total * scale, total * scale), "white")
                px = img.load()
                for r in range(size):
                    for c in range(size):
                        if m[r][c]:
                            for dr in range(scale):
                                for dc in range(scale):
                                    px[(c + quiet) * scale + dc,
                                       (r + quiet) * scale + dr] = (0, 0, 0)
                path = "/tmp/submerge-qr-test-%d.png" % i
                img.save(path)
                out = subprocess.run(["zbarimg", "--raw", "-q", path],
                                     capture_output=True, text=True)
                check("zbar decodes len %d" % len(txt),
                      out.stdout.strip() == txt, out.stdout.strip())
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
