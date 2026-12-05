#!/usr/bin/env python3
"""QR tests: qr_modules / qr_svg encode text that a real scanner
(zbarimg, when available) decodes back exactly, for the merged-link
length and for short / long texts. Run: python3 tests/test_qr.py
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from sub_merge import qr_modules, qr_svg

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
    svg = qr_svg(texts[0], px=120)
    check("status QR is small (120px)", 'width="120"' in svg, svg[:60])
    check("qr_svg is an SVG", svg.strip().startswith("<svg"))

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
