"""AxISA assembler helpers (milestone 1: ALUR/ALUI/BRANCH/HALT only -
see docs/ISA.md). Writes a $readmemh-compatible hex file (one 32-bit
word per line).
"""
import sys

R, G, B, N = 0, 1, 2, 3

ADD, SUB, AND, OR, XOR, SLL, SRL, SRA, SLT, SLTU = range(10)
BEQ, BNE, BLT, BGE, BLTU, BGEU = range(6)

OP_ALUR = 0b00000
OP_ALUI = 0b00001
OP_GLUON = 0b00010
OP_BARYON = 0b00011
OP_MESON = 0b00100
OP_LOAD = 0b00101
OP_STORE = 0b00110
OP_BRANCH = 0b00111
OP_JAL = 0b01000
OP_HALT = 0b01001


def alur(bank, funct, rd, rs1, rs2):
    return (OP_ALUR << 27) | (bank << 25) | (funct << 21) | (rd << 18) | (rs1 << 15) | (rs2 << 12)


def alui(bank, funct, rd, rs1, imm):
    imm &= 0x7FFF
    return (OP_ALUI << 27) | (bank << 25) | (funct << 21) | (rd << 18) | (rs1 << 15) | imm


def addi(bank, rd, rs1, imm):
    return alui(bank, ADD, rd, rs1, imm)


def add(bank, rd, rs1, rs2):
    return alur(bank, ADD, rd, rs1, rs2)


def branch(bank, funct, rs1, rs2, imm):
    imm &= 0xFFFF
    return (OP_BRANCH << 27) | (bank << 25) | (funct << 22) | (rs1 << 19) | (rs2 << 16) | imm


def beq(bank, rs1, rs2, imm):
    return branch(bank, BEQ, rs1, rs2, imm)


def halt(tohost_reg):
    return (OP_HALT << 27) | (tohost_reg << 24)


# ==================== Milestone 2 (see docs/ISA.md) ====================

# v2.0 real gluons (docs/ISA.md): funct = which of the 8 gluons.
GLUON_FUNCT = {'RG': 0, 'GR': 1, 'RB': 2, 'BR': 3, 'GB': 4, 'BG': 5, 'L3': 6, 'L8': 7}
# Off-diagonal gluon -> (bank of the only quark that can absorb it, bank it becomes)
GLUON_COLORS = {'RG': (G, R), 'GR': (R, G), 'RB': (B, R), 'BR': (R, B), 'GB': (B, G), 'BG': (G, B)}


def gluon(funct, rd, rs_bank, rs):
    return (OP_GLUON << 27) | (funct << 24) | (rd << 21) | (rs_bank << 19) | (rs << 16)


def baryon(funct, nd, rr, gg, bb):
    return (OP_BARYON << 27) | (funct << 24) | (nd << 21) | (rr << 18) | (gg << 15) | (bb << 12)


def meson(funct, nd, q1_bank, q1_reg, q2_bank, q2_reg):
    return ((OP_MESON << 27) | (funct << 25) | (nd << 22) |
            (q1_bank << 20) | (q1_reg << 17) | (q2_bank << 15) | (q2_reg << 12))


def load(nd, base_bank, base_reg, imm):
    imm &= 0x7FFFF
    return (OP_LOAD << 27) | (nd << 24) | (base_bank << 22) | (base_reg << 19) | imm


def store(ns, base_bank, base_reg, imm):
    imm &= 0x7FFFF
    return (OP_STORE << 27) | (ns << 24) | (base_bank << 22) | (base_reg << 19) | imm


def jal(nd, imm):
    imm &= 0xFFFFFF
    return (OP_JAL << 27) | (nd << 24) | imm


# ==================== Traps / privilege (see docs/ISA.md's "Traps"
# section) ====================

OP_RFT = 0b01010
OP_SYSCALL = 0b01011
OP_MVSR = 0b01100

SEL_EPC, SEL_CAUSE, SEL_SMODE, SEL_SIE = range(4)


def rft():
    return OP_RFT << 27


def syscall():
    return OP_SYSCALL << 27


def mvsr(direction, selreg, nreg):
    return (OP_MVSR << 27) | (direction << 26) | (selreg << 24) | (nreg << 21)


# ==================== Virtual memory (see docs/ISA.md's "Virtual
# memory" section) - split out from MVSR since its 2-bit selreg field
# is already fully populated (all 4 encodings assigned) ====================

OP_PTB = 0b01101


def ptb(direction, nreg):
    return (OP_PTB << 27) | (direction << 26) | (nreg << 23)


# ==================== QHAD / QCNOT - classical quantum-circuit-
# simulator extension (see docs/ISA.md's QHAD/QCNOT sections). Both
# only ever touch the R bank; the actual register addresses are
# resolved by control_unit.v/cpu_core.v from these small selector
# bits, not instruction-encoded directly (same style as BARYON's
# implicit rr/gg/bb). ====================

OP_QHAD = 0b01110
OP_QCNOT = 0b01111


def qhad(qubit, half):
    return (OP_QHAD << 27) | (qubit << 26) | (half << 25)


def qcnot(ctrl):
    return (OP_QCNOT << 27) | (ctrl << 26)


# QMEASURE - third member of the same extension (see docs/ISA.md's
# QMEASURE section). Unlike QHAD, no `half`-equivalent bit - measuring
# a qubit inherently sums a probability over BOTH amplitudes sharing
# that qubit's value, so 1 bit fully determines both outcome groups.
# `nd` is a bare N-bank index (same shape as PTB's own `nreg`) - the
# 1-bit measurement outcome is written there.

OP_QMEASURE = 0b10000


def qmeasure(qubit, nd):
    return (OP_QMEASURE << 27) | (qubit << 26) | (nd << 23)


# v2.0 step 4: STRING - color flux tube between two same-color quarks
OP_STRING = 0b10001


def string(nd, bank, qa, qb):
    return (OP_STRING << 27) | (nd << 24) | (bank << 22) | (qa << 19) | (qb << 16)


# v2.0 step 5: SU3MUL - psi' = U * psi (U in memory at N[ns])
OP_SU3MUL = 0b10010


def su3mul(ns, dst, src):
    return (OP_SU3MUL << 27) | (ns << 24) | (dst << 21) | (src << 18)


# v2.1 step 1: MTAG - memory tagging (IRG=0, STG=1, LDG=2)
OP_MTAG = 0b10011


def mtag(funct, nd, ns):
    return (OP_MTAG << 27) | (funct << 25) | (nd << 22) | (ns << 19)


# v2.1 step 2: JALR nd, ns, imm - nd = PC+4, PC = (ns + imm) & ~3
OP_JALR = 0b10100


def jalr(nd, ns, imm):
    assert -(1 << 20) <= imm < (1 << 20)
    return (OP_JALR << 27) | (nd << 24) | (ns << 21) | (imm & 0x1FFFFF)


# v2.1 step 3: REGGE - Regge trajectories (SPIN.M/SPIN.B/MASS.M/MASS.B)
OP_REGGE = 0b10101


def regge(funct, nd, ns):
    return (OP_REGGE << 27) | (funct << 25) | (nd << 22) | (ns << 19)



# v2.2: PLAQ nd, ns - lattice plaquette of the 4 links at N[ns]
OP_PLAQ = 0b10110


def plaq(nd, ns):
    return (OP_PLAQ << 27) | (nd << 24) | (ns << 21)



# v2.2 step 2: METRO ACCEPT|WEIGHT, nd, na, nb, nbeta - the Metropolis step
OP_METRO = 0b10111


def metro(weight, nd, na, nb, nbeta):
    return (OP_METRO << 27) | (weight << 26) | (nd << 23) | (na << 20) | (nb << 17) | (nbeta << 14)



# v2.3 step 1: LINKMUL nc, na[^], nb[^] - C = A' * B' (3x3 complex, in memory)
OP_LINKMUL = 0b11000


def linkmul(daga, dagb, nc, na, nb):
    return (OP_LINKMUL << 27) | (daga << 26) | (dagb << 25) | (nc << 22) | (na << 19) | (nb << 16)



# v2.3 step 2: REUNIT ns - pull the matrix at N[ns] back onto SU(3)
OP_REUNIT = 0b11001


def reunit(ns):
    return (OP_REUNIT << 27) | (ns << 24)



# v2.3 step 3: SWEEP nd, ns, L - average plaquette of a periodic L x L lattice
OP_SWEEP = 0b11010


def sweep(nd, ns, l):
    assert 1 <= l <= 4
    return (OP_SWEEP << 27) | (nd << 24) | (ns << 21) | ((l - 1) << 19)



# v2.3 step 4: HOP - nearest-neighbour links (SEND 0, RECV 1, SENDL 2, RECVL 3;
# dir 0 +x, 1 -x, 2 +y, 3 -y)
OP_HOP = 0b11011


def hop(funct, d, reg):
    return (OP_HOP << 27) | (funct << 25) | (d << 23) | (reg << 20)


# v2.4: CIM - compute-in-memory block. funct 0 PUT 1 GET 2 ADD 3 FINDEQ
# 4 FINDLT 5 FIRST 6 SUM 7 SUMF; v2.5 (ext bit 14): 8 NBR 9 MULS 10 ADDAT;
# nd = result, ns = index, nt = value (all N)
OP_CIM = 0b11100


def cim(funct, nd, ns, nt):
    return (OP_CIM << 27) | ((funct & 7) << 24) | (nd << 21) | (ns << 18) | (nt << 15) | ((funct >> 3) << 14)


# v2.6: LAT - quarks on the lattice (rtl/lat.v). funct 0 DSLASH 1 AXPY 2 DOT
# 3 DIV; a b c d = N registers; L = 1..4; f1 = D^dag / minus, f2 = XPAY / slice
OP_LAT = 0b11101


def lat(funct, a, b, c, d=0, l=1, f1=0, f2=0):
    assert 0 <= funct <= 3 and 1 <= l <= 4
    return ((OP_LAT << 27) | (funct << 24) | (a << 21) | (b << 18) | (c << 15) | (d << 12) |
            ((l - 1) << 10) | (f1 << 9) | (f2 << 8))


def write_hex(program, out_path):
    with open(out_path, "w") as f:
        for word in program:
            f.write("%08x\n" % (word & 0xFFFFFFFF))
    print("wrote", len(program), "words to", out_path)


if __name__ == "__main__":
    # Milestone-1 smoke test: real arithmetic independently in R, G, B
    # (verified by the testbench peeking each bank's registers directly,
    # since milestone 1 has no cross-bank move instruction yet - that's
    # GLUON/BARYON/MESON, milestone 2), plus N-bank arithmetic AND a
    # real taken branch, reported via HALT/tohost.
    program = [
        addi(R, 1, 0, 5),
        addi(R, 2, 0, 7),
        add(R, 3, 1, 2),          # r3 = 12

        addi(G, 1, 0, 3),
        addi(G, 2, 0, 4),
        add(G, 3, 1, 2),          # g3 = 7

        addi(B, 1, 0, 10),
        addi(B, 2, 0, 20),
        add(B, 3, 1, 2),          # b3 = 30

        addi(N, 1, 0, 100),
        addi(N, 2, 0, 100),
        beq(N, 1, 2, 8),          # taken - skip the next instruction
        addi(N, 1, 0, 999),       # must be SKIPPED
        add(N, 3, 1, 2),          # n3 = 200 (only correct if branch worked)

        halt(3),                  # tohost = n3 = 200
    ]

    out_path = sys.argv[1] if len(sys.argv) > 1 else "test1.hex"
    write_hex(program, out_path)
