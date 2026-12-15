"""Generate the PWA PNG icons with the standard library only (run once; output is committed)."""

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "ledgit" / "web" / "icons"
TEAL, WHITE = (15, 118, 110), (255, 255, 255)


def png(size: int, maskable: bool) -> bytes:
    pad = 0.0 if not maskable else 0.0
    rows = []
    s = size
    for y in range(s):
        row = bytearray([0])
        for x in range(s):
            u, v = x / s, y / s
            col = TEAL
            # a ledger-table glyph: header bar + three rows
            m = 0.22 if maskable else 0.16
            if m <= u <= 1 - m and m + pad <= v <= 1 - m:
                col = WHITE
                if v < m + 0.12:
                    col = (204, 251, 241)
                for k in range(1, 4):
                    ly = m + 0.12 + k * (1 - 2 * m - 0.12) / 4
                    if abs(v - ly) < 0.008:
                        col = TEAL
                if abs(u - 0.5) < 0.008 and v > m + 0.12:
                    col = TEAL
            elif not maskable:
                # rounded corners transparent-looking: keep solid teal (valid for "any")
                pass
            row += bytes(col)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon-192.png").write_bytes(png(192, False))
    (OUT / "icon-512.png").write_bytes(png(512, False))
    (OUT / "icon-maskable-512.png").write_bytes(png(512, True))
    print("icons written to", OUT)
