"""Generate AgenticOS Search PNG/ICO brand icons with the Python standard library.

Geometry mirrors brand/logo.svg: official AgenticOS mint-to-sky tile, twin-eared
bot, and an orange search-focus orbit (no corner prisms).
"""
import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
S = 512.0


def clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def mix(c1, c2, t):
    return tuple(a + (b - a) * clamp(t) for a, b in zip(c1, c2))


def in_tri(px, py, a, b, c):
    def sign(p1, p2, p3):
        return (p1[0] - p3[0]) * (p2[1] - p3[1]) - (p2[0] - p3[0]) * (p1[1] - p3[1])
    d1, d2, d3 = sign((px, py), a, b), sign((px, py), b, c), sign((px, py), c, a)
    has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (has_neg and has_pos)


def in_round_rect(px, py, x, y, w, h, r):
    cx = clamp(px, x + r, x + w - r)
    cy = clamp(py, y + r, y + h - r)
    return math.hypot(px - cx, py - cy) <= r


def sample(x, y):
    """Return (r,g,b,a) in 0..255 for a logical 512x512 point."""
    if not in_round_rect(x, y, 0, 0, 512, 512, 112):
        return (0, 0, 0, 0)
    t = ((x - 44) * 424 + (y - 28) * 456) / (424 * 424 + 456 * 456)
    if t <= 0.52:
        col = mix((223, 251, 255), (167, 243, 208), t / 0.52)
    else:
        col = mix((167, 243, 208), (191, 219, 254), (t - 0.52) / 0.48)

    # Subtle white inner stroke
    if not in_round_rect(x, y, 3, 3, 506, 506, 109):
        col = mix(col, (255, 255, 255), 0.65)

    # Search orbit ring (r=205 around 256,250), broken arc matching logo.svg dasharray
    d = math.hypot(x - 256, y - 250)
    ang = (math.degrees(math.atan2(y - 250, x - 256)) + 360) % 360
    if abs(d - 205) <= 3.2 and (ang < 212.4 or 282.3 < ang < 349.1):
        col = mix((15, 23, 42), (232, 93, 42), clamp((ang - 250) / 120))

    # Orange search focus point
    if math.hypot(x - 401, y - 105) <= 11:
        col = (232, 93, 42)
    elif math.hypot(x - 401, y - 105) <= 18:
        col = mix(col, (232, 93, 42), 0.35)

    # Twin-eared bot (official favicon geometry scaled 4.6x + 26)
    e1 = ((118, 210), (164, 76.6), (256, 164))
    e2 = ((394, 210), (348, 76.6), (256, 164))
    if in_tri(x, y, *e1) or in_tri(x, y, *e2):
        col = (15, 23, 42)
    if in_round_rect(x, y, 95, 141, 322, 253, 115):
        col = (15, 23, 42)
    if in_round_rect(x, y, 141, 187, 230, 161, 69):
        col = (255, 255, 255)
    if in_round_rect(x, y, 164, 233, 69, 32, 9.2) or in_round_rect(x, y, 279, 233, 69, 32, 9.2):
        col = (15, 23, 42)
    if 233 <= x <= 279 and abs(y - 249) < 2.2:
        col = (15, 23, 42)
    if 210 <= x <= 302 and abs(y - (306.6 - 11.5 * math.sin(math.pi * (x - 210) / 92))) < 2.4:
        col = (15, 23, 42)

    return (*[int(round(c)) for c in col], 255)


def render(size):
    """Supersampled RGBA rows (top-to-bottom)."""
    out = []
    ss = 2
    for py in range(size):
        row = []
        for px in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(ss):
                for sx in range(ss):
                    c = sample((px + (sx + 0.5) / ss) * S / size, (py + (sy + 0.5) / ss) * S / size)
                    acc = [a + b for a, b in zip(acc, c)]
            row.append(tuple(int(round(a / (ss * ss))) for a in acc))
        out.append(row)
    return out


def png_chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)


def make_png(rows):
    h, w = len(rows), len(rows[0])
    raw = b''.join(b'\0' + b''.join(bytes(px) for px in row) for row in rows)
    return (b'\x89PNG\r\n\x1a\n'
            + png_chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + png_chunk(b'IDAT', zlib.compress(raw, 9))
            + png_chunk(b'IEND', b''))


def make_ico(rows_list):
    """Build an ICO with PNG-compressed entries (Vista+ and Windows 10/11 friendly)."""
    pngs = [make_png(rows) for rows in rows_list]
    sizes = [len(rows) for rows in rows_list]
    header = struct.pack('<HHH', 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, payload = b'', b''
    for size, data in zip(sizes, pngs):
        entries += struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        payload += data
        offset += len(data)
    return header + entries + payload


def main():
    png_sizes = [16, 32, 48, 64, 128, 256]
    cache = {n: render(n) for n in png_sizes}
    (ROOT / 'logo.png').write_bytes(make_png(cache[256]))
    (ROOT / 'logo-128.png').write_bytes(make_png(cache[128]))
    ico_sizes = [32, 16, 48, 64, 128, 256]
    (ROOT / 'favicon.ico').write_bytes(make_ico([cache[n] for n in ico_sizes]))
    print('generated:', ', '.join(p.name for p in ROOT.iterdir() if p.is_file()))


if __name__ == '__main__':
    main()
