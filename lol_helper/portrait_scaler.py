from __future__ import annotations

import struct
import zlib


def decode_png_pixels(data: bytes) -> tuple[int, int, int, bytearray] | None:
    """Decode standard 8-bit RGB or RGBA PNG bytes into a flat pixel buffer."""
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bit_depth = color_type = 0
    idat = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            return None
        chunk = data[chunk_start:chunk_end]
        pos = chunk_end + 4
        if chunk_type == b"IHDR":
            if length < 13:
                return None
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(
                ">IIBBBBB", chunk[:13]
            )
            if bit_depth != 8 or color_type not in (2, 6) or comp != 0 or flt != 0 or interlace != 0:
                return None
        elif chunk_type == b"IDAT":
            idat.extend(chunk)
        elif chunk_type == b"IEND":
            break

    if width <= 0 or height <= 0 or not idat:
        return None

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    if len(raw) < height * (stride + 1):
        return None

    out = bytearray(height * stride)
    prev = bytes(stride)
    idx = 0
    for y in range(height):
        filter_type = raw[idx]
        idx += 1
        row = bytearray(raw[idx : idx + stride])
        idx += stride
        if filter_type == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif filter_type == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 255
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 255
        elif filter_type == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        elif filter_type != 0:
            return None
        out[y * stride : (y + 1) * stride] = row
        prev = row

    return width, height, bpp, out


def resize_png_to_ppm(
    data: bytes,
    target_size: int,
    bg_rgb: tuple[int, int, int] = (7, 19, 31),
) -> bytes | None:
    """Area-average downscale an 8-bit PNG into an exact square binary PPM (P6) buffer."""
    if target_size <= 0:
        return None
    decoded = decode_png_pixels(data)
    if decoded is None:
        return None
    width, height, bpp, buf = decoded
    stride = width * bpp
    bg_r, bg_g, bg_b = bg_rgb
    dst = bytearray(target_size * target_size * 3)
    di = 0
    for dy in range(target_size):
        y0 = (dy * height) // target_size
        y1 = max(y0 + 1, ((dy + 1) * height) // target_size)
        for dx in range(target_size):
            x0 = (dx * width) // target_size
            x1 = max(x0 + 1, ((dx + 1) * width) // target_size)
            r = g = b = 0
            count = (y1 - y0) * (x1 - x0)
            if bpp == 3:
                for sy in range(y0, y1):
                    base = sy * stride + x0 * 3
                    for _ in range(x1 - x0):
                        r += buf[base]
                        g += buf[base + 1]
                        b += buf[base + 2]
                        base += 3
            else:
                for sy in range(y0, y1):
                    base = sy * stride + x0 * 4
                    for _ in range(x1 - x0):
                        alpha = buf[base + 3]
                        if alpha == 255:
                            r += buf[base]
                            g += buf[base + 1]
                            b += buf[base + 2]
                        elif alpha == 0:
                            r += bg_r
                            g += bg_g
                            b += bg_b
                        else:
                            inv = 255 - alpha
                            r += (buf[base] * alpha + bg_r * inv) // 255
                            g += (buf[base + 1] * alpha + bg_g * inv) // 255
                            b += (buf[base + 2] * alpha + bg_b * inv) // 255
                        base += 4
            dst[di] = r // count
            dst[di + 1] = g // count
            dst[di + 2] = b // count
            di += 3
    header = f"P6\n{target_size} {target_size}\n255\n".encode("ascii")
    return header + bytes(dst)
