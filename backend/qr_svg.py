"""
Zero-dependency pure-Python QR Code SVG generator (ISO/IEC 18004, Byte mode, ECC Level M).
Supports Versions 1 through 6 (up to 106 bytes), sufficient for local and deployed URLs.
"""

from __future__ import annotations

# GF(256) tables with primitive polynomial 0x11D
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        # Multiply poly by (x - alpha^i)
        nxt = [0] * (len(poly) + 1)
        factor = _EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, factor)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    res = list(data) + [0] * ecc_len
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


# Version table for ECC Level M:
# version: (size, total_data_codewords, num_blocks_g1, data_cw_g1, num_blocks_g2, data_cw_g2, ecc_cw_per_block, alignment_centers)
_VERSION_M = {
    1: (21, 16, 1, 16, 0, 0, 10, []),
    2: (25, 28, 1, 28, 0, 0, 16, [6, 18]),
    3: (29, 44, 1, 44, 0, 0, 26, [6, 22]),
    4: (33, 64, 2, 32, 0, 0, 18, [6, 26]),
    5: (37, 86, 2, 43, 0, 0, 24, [6, 30]),
    6: (41, 108, 4, 27, 0, 0, 16, [6, 34]),
}

# Precomputed 15-bit format strings for ECC Level M (00) + mask 0..7
_FORMAT_M = [
    0b101010000010010,  # mask 0
    0b101000100100101,  # mask 1
    0b101111001111100,  # mask 2
    0b101101101001011,  # mask 3
    0b100010111111001,  # mask 4
    0b100000011001110,  # mask 5
    0b100111110010111,  # mask 6
    0b100101010100000,  # mask 7
]


def _choose_version(byte_len: int) -> int:
    # Byte mode header = 4 bits mode + 8 bits length = 12 bits (for versions 1..9)
    for ver, spec in _VERSION_M.items():
        capacity_bytes = (spec[1] * 8 - 12) // 8
        if byte_len <= capacity_bytes:
            return ver
    raise ValueError(f"Payload too long ({byte_len} bytes) for QR version 1-6")


def _encode_codewords(payload: bytes, ver: int) -> list[int]:
    _, total_data_cw, b1, k1, b2, k2, ecc_cw, _ = _VERSION_M[ver]
    bits: list[int] = []

    def push_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode
    push_bits(len(payload), 8)
    for b in payload:
        push_bits(b, 8)

    max_bits = total_data_cw * 8
    terminator = min(4, max_bits - len(bits))
    push_bits(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for j in range(8):
            byte_val = (byte_val << 1) | bits[i + j]
        data_cw.append(byte_val)

    pad_bytes = [0xEC, 0x11]
    idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[idx % 2])
        idx += 1

    blocks_data: list[list[int]] = []
    blocks_ecc: list[list[int]] = []
    pos = 0
    for _ in range(b1):
        blk = data_cw[pos:pos + k1]
        pos += k1
        blocks_data.append(blk)
        blocks_ecc.append(_rs_remainder(blk, ecc_cw))
    for _ in range(b2):
        blk = data_cw[pos:pos + k2]
        pos += k2
        blocks_data.append(blk)
        blocks_ecc.append(_rs_remainder(blk, ecc_cw))

    interleaved: list[int] = []
    max_k = max(k1, k2)
    for col in range(max_k):
        for blk in blocks_data:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ecc_cw):
        for eblk in blocks_ecc:
            interleaved.append(eblk[col])
    return interleaved


def _build_matrix(ver: int, codewords: list[int]) -> list[list[int]]:
    size, _, _, _, _, _, _, align_centers = _VERSION_M[ver]
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: int) -> None:
        grid[r][c] = val
        reserved[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_inner = 2 <= dr <= 4 and 2 <= dc <= 4
                    val = 1 if (in_outer and (on_border or in_inner)) else 0
                    set_fn(r, c, val)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment patterns
    if align_centers:
        for cr in align_centers:
            for cc in align_centers:
                if (cr == 6 and cc == 6) or (cr == 6 and cc == size - 7) or (cr == size - 7 and cc == 6):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        val = 1 if (max(abs(dr), abs(dc)) in (0, 2)) else 0
                        set_fn(cr + dr, cc + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        if not reserved[6][i]:
            set_fn(6, i, val)
        if not reserved[i][6]:
            set_fn(i, 6, val)

    # Dark module
    set_fn(4 * ver + 9, 8, 1)

    # Reserve format info areas
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # Place data bits
    bit_stream: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)

    bit_idx = 0
    up = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if up else range(size)
        for row in row_range:
            for dc in (0, -1):
                c = col + dc
                if not reserved[row][c]:
                    val = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
                    grid[row][c] = val
        up = not up
        col -= 2

    # Evaluate masks 0..7 and choose lowest penalty
    best_mask = 0
    best_score = 10**9
    best_grid = grid

    for mask in range(8):
        cand = [row[:] for row in grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c]:
                    cond = False
                    if mask == 0:
                        cond = (r + c) % 2 == 0
                    elif mask == 1:
                        cond = r % 2 == 0
                    elif mask == 2:
                        cond = c % 3 == 0
                    elif mask == 3:
                        cond = (r + c) % 3 == 0
                    elif mask == 4:
                        cond = ((r // 2) + (c // 3)) % 2 == 0
                    elif mask == 5:
                        cond = ((r * c) % 2) + ((r * c) % 3) == 0
                    elif mask == 6:
                        cond = (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
                    elif mask == 7:
                        cond = (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
                    if cond:
                        cand[r][c] ^= 1

        _write_format(cand, size, _FORMAT_M[mask])
        score = _penalty(cand, size)
        if score < best_score:
            best_score = score
            best_mask = mask
            best_grid = cand

    return best_grid


def _write_format(grid: list[list[int]], size: int, fmt: int) -> None:
    bits = [(fmt >> i) & 1 for i in range(14, -1, -1)]
    # Top-left horizontal & vertical
    coords1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
               (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    for i, (r, c) in enumerate(coords1):
        grid[r][c] = bits[i]
    # Bottom-left vertical & top-right horizontal
    for i in range(7):
        grid[size - 1 - i][8] = bits[i]
    for i in range(8):
        grid[8][size - 8 + i] = bits[7 + i]


def _penalty(grid: list[list[int]], size: int) -> int:
    score = 0
    # Rule 1: adjacent modules in row/col
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    return score


def generate_qr_svg(text: str, scale: int = 8, border: int = 4) -> str:
    """Return a clean standalone SVG string encoding `text` as a scannable QR code."""
    payload = text.encode("utf-8")
    ver = _choose_version(len(payload))
    codewords = _encode_codewords(payload, ver)
    matrix = _build_matrix(ver, codewords)
    n = len(matrix)
    dim = (n + border * 2) * scale

    rects = []
    for r in range(n):
        for c in range(n):
            if matrix[r][c] == 1:
                x = (c + border) * scale
                y = (r + border) * scale
                rects.append(f'<rect x="{x}" y="{y}" width="{scale}" height="{scale}"/>')

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(rects)}</g></svg>'
    )
