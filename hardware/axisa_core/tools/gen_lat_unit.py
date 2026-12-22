# Generates tb/lat_unit_N{2,3,4}_{mem,want,ops}.hex for tb/tb_lat_unit.v:
# rtl/lat.v alone (real FPU, sync-read memory) against tools/lat_model.py.
# Every word of memory, every DOT/DIV result and every cycle count is
# checked; so are the decode-cycle ILLEGAL checks. Run from
# hardware/axisa_core:  python tools/gen_lat_unit.py
import random
import sys

sys.path.insert(0, 'tools')
from lat_model import (bits, unbits, f32, dslash, axpy, dot, div, random_sun, links_to_words,
                       cycles_dslash, cycles_axpy, cycles_dot, cycles_div)

MEM_WORDS = 2048
UART_LO, UART_HI = 0x1000, 0x100C
DSLASH, AXPY, DOT, DIV = 0, 1, 2, 3


def gen(N, seed, limit=None):
    rng = random.Random(seed)
    mem = [0.0] * MEM_WORDS
    # links for L = 4 at 0x000 (any 2N^2-word chunk is an SU(N) matrix, so the
    # same region serves every L); fields above the UART window
    U = [[random_sun(N, rng, 0.7) for _ in (0, 1)] for _ in range(16)]
    lw = links_to_words(U, 4, N)
    mem[0:len(lw)] = lw
    FB4 = 16 * 8 * N
    fields = [UART_HI + 4 + k * FB4 for k in range(7) if UART_HI + 4 + (k + 1) * FB4 <= 4 * MEM_WORDS]
    for base in fields:
        for w in range(FB4 // 4):
            mem[base // 4 + w] = f32(rng.uniform(-1, 1))
    init = mem[:]
    ops = []

    def rd(base, n):
        return mem[base // 4: base // 4 + n]

    def wr(base, vals):
        mem[base // 4: base // 4 + len(vals)] = vals

    def op(fn, L, pa=0, pb=0, pc=0, pd=0.0, f1=0, f2=0, bad=0):
        if limit is not None and len(ops) >= limit:
            return
        nw = L * L * 2 * N
        pd = f32(pd)                      # the mass is a binary32 register value
        res, cyc, chk = 0, 0, 0
        if not bad:
            if fn == DSLASH:
                wr(pa, dslash(rd(pc, 2 * L * L * 2 * N * N), rd(pb, nw), pd, L, N, bool(f1)))
                cyc = cycles_dslash(L, N)
            elif fn == AXPY:
                wr(pa, axpy(rd(pa, nw), unbits(pb), rd(pc, nw), bool(f1), bool(f2)))
                cyc = cycles_axpy(L, N)
            elif fn == DOT:
                n = (L if f2 else L * L) * 2 * N
                res, chk = bits(dot(rd(pb, n), rd(pc, n))), 1
                cyc = cycles_dot(L, N, bool(f2))
            elif fn == DIV:
                res, chk = bits(div(unbits(pb), unbits(pc))), 1
                cyc = cycles_div()
        info = fn | (f1 << 3) | (f2 << 4) | ((L - 1) << 5)
        ops.append([info, pa, pb, pc, bits(pd), bad, res, chk, cyc, 0])

    fl = lambda x: bits(f32(x))
    F = fields
    for L in (4, 3, 2, 1):
        FB = L * L * 8 * N
        op(DSLASH, L, F[1], F[0], 0, 0.37, 0)
        op(DSLASH, L, F[2], F[1], 0, 0.37, 1)                     # D^dag
        op(DSLASH, L, F[3], F[0], 0, 0.0)                         # m = 0
        shift = 0x40 if 16 * L * L * N * N + 0x40 <= UART_LO else 0
        op(DSLASH, L, F[4], F[2], shift, -1.25, 1)                # negative mass, links shifted
        op(AXPY, L, F[3], fl(0.75), F[1])
        op(AXPY, L, F[3], fl(-0.3), F[2], f1=1)                   # minus
        op(AXPY, L, F[4], fl(1.5), F[0], f2=1)                    # XPAY
        op(AXPY, L, F[5], fl(0.5), F[5])                          # in place: y = y + a y
        op(DOT, L, 0, F[3], F[4])
        op(DOT, L, 0, F[4], F[4], f2=1)                           # first time slice
        op(DOT, L, 0, F[4] + 2 * (L - 1) * L * 2 * N, F[3], f2=1)  # last slice (base + t L 2N words)
        op(DSLASH, L, F[0], F[3], 0, 2.0)
        _ = FB
    for a, b in ((1.0, 3.0), (-2.5, 0.125), (7.0e-3, 1.9e4), (0.0, 5.0), (3.3, -1.1)):
        op(DIV, 1, 0, fl(a), fl(b))
    # ILLEGAL: misaligned, into the UART window, past the end, overlaps
    L = 4
    FB = L * L * 8 * N
    op(DSLASH, L, F[1] + 2, F[0], 0, 0.5, bad=1)
    op(DSLASH, L, F[1], F[0], 0x1000 - 16 * L * L * N * N + 4, 0.5, bad=1)   # links cross 0x1000
    op(DSLASH, L, F[1], F[1] + 8, 0, 0.5, bad=1)                             # out overlaps in
    op(DSLASH, L, 0x40, F[0], 0, 0.5, bad=1)                                 # out overlaps links
    op(AXPY, L, F[1], fl(1.0), F[1] + 8, bad=1)                              # partial overlap
    op(AXPY, L, 4 * MEM_WORDS - FB + 4, fl(1.0), F[0], bad=1)                # past the end
    op(DOT, L, 0, UART_LO - 8, F[0], f2=1, bad=1)                            # slice into UART
    op(DOT, L, 0, F[0], 0x0FFC, bad=1)
    op(AXPY, 1, 0x1000 - 8 * N, fl(1.0), F[0])                              # legal: ends exactly at 0x1000
    op(DOT, 1, 0, UART_HI, F[0])                                             # legal: starts at 0x100C
    words = [len(ops)] + [w for o in ops for w in o]
    return init, mem, words


def write(path, words):
    with open(path, 'w') as f:
        for w in words:
            f.write('%08x\n' % (w & 0xFFFFFFFF))


if __name__ == "__main__":
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None   # debugging: only the first ops
    for N in (2, 3, 4):
        init, final, ops = gen(N, 100 + N, limit)
        write(f'tb/lat_unit_N{N}_mem.hex', [bits(x) for x in init])
        write(f'tb/lat_unit_N{N}_ops.hex', ops + [0] * (4096 - len(ops)))
        write(f'tb/lat_unit_N{N}_want.hex', [bits(x) for x in final])
        print(f"N={N}: {ops[0]} operations")
