# Reference model of AxISA v2.6 LAT (docs/ISA.md "LAT - quarks on the
# lattice"): staggered fermions on a periodic-in-x / antiperiodic-in-t
# L x L lattice with SU(N) links. Pure Python, no numpy (CI has none).
#
# Every binary32 operation goes through f32() in exactly the order the
# documentation fixes; rounding a double result once to binary32 is exact
# for +, -, *, / (double has >= 2*24+2 bits). The hardware flushes
# subnormal results to zero and does not handle NaN/inf; the tests never
# get there, and fz() asserts that.
#
# Layouts (word = binary32):
#   field: site s = y*L + x, color c -> words 2(N s + c) (Re), +1 (Im)
#   links: U_mu(x, y) at words 2N^2 (2 s + mu), element (r, c) at
#          2(N r + c) (Re), +1 (Im)   - SWEEP's layout for N = 3
import cmath
import math
import random
import struct

TINY = 2.0 ** -126


def f32(x):
    r = struct.unpack('<f', struct.pack('<f', x))[0]
    assert r == 0.0 or abs(r) >= TINY, "subnormal result - out of the hardware's scope"
    return r


def bits(x):
    return struct.unpack('<I', struct.pack('<f', x))[0]


def unbits(w):
    return struct.unpack('<f', struct.pack('<I', w))[0]


def term(a, b, c, d):
    """(a+bi)(c+di) the way the FPU does it (SU3MUL's term rounding)."""
    return f32(f32(a * c) - f32(b * d)), f32(f32(a * d) + f32(b * c))


# ---------------- geometry ----------------
def site(x, y, L):
    return y * L + x


def hop_terms(x, y, L):
    """The four hops of site (x, y) in the documented order:
    (mu, backward, neighbour site, link site, negative sign)."""
    eta_neg = (x & 1) == 1                    # eta_1(x, y) = (-1)^x; eta_0 = 1
    out = []
    for mu in (0, 1):
        for bwd in (0, 1):
            if mu == 0:
                nx, ny = ((x + 1) % L, y) if not bwd else ((x - 1) % L, y)
                wrap = False
                e = False
            else:
                nx, ny = (x, (y + 1) % L) if not bwd else (x, (y - 1) % L)
                wrap = (y == L - 1) if not bwd else (y == 0)   # antiperiodic in time
                e = eta_neg
            nb = site(nx, ny, L)
            lsite = site(x, y, L) if not bwd else nb
            # forward: +eta U chi(x+mu); backward: -eta U^dag chi(x-mu); a wrap in t flips
            neg = (e != wrap) if not bwd else not (e != wrap)
            out.append((mu, bwd, nb, lsite, neg))
    return out


# ---------------- the four LAT operations ----------------
def dslash(links, chi, m, L, N, dag=False):
    """out = m chi + 1/2 sum_mu eta [U chi(x+mu) - U^dag chi(x-mu)]  (D),
    or m chi - 1/2 (...)  (D^dag)."""
    out = [0.0] * (L * L * 2 * N)
    for y in range(L):
        for x in range(L):
            s = site(x, y, L)
            hops = hop_terms(x, y, L)
            for i in range(N):
                acc_re = acc_im = 0.0
                for mu, bwd, nb, lsite, neg in hops:
                    lb = 2 * N * N * (2 * lsite + mu)
                    for j in range(N):
                        if not bwd:
                            ur, ui = links[lb + 2 * (N * i + j)], links[lb + 2 * (N * i + j) + 1]
                        else:   # U^dag[i][j] = conj(U[j][i])
                            ur, ui = links[lb + 2 * (N * j + i)], -links[lb + 2 * (N * j + i) + 1]
                        cr, ci = chi[2 * (N * nb + j)], chi[2 * (N * nb + j) + 1]
                        t_re, t_im = term(ur, ui, cr, ci)
                        if neg:
                            acc_re, acc_im = f32(acc_re - t_re), f32(acc_im - t_im)
                        else:
                            acc_re, acc_im = f32(acc_re + t_re), f32(acc_im + t_im)
                xr, xi = chi[2 * (N * s + i)], chi[2 * (N * s + i) + 1]
                mr, mi = f32(m * xr), f32(m * xi)
                hr, hi = f32(0.5 * acc_re), f32(0.5 * acc_im)
                if dag:
                    out[2 * (N * s + i)], out[2 * (N * s + i) + 1] = f32(mr - hr), f32(mi - hi)
                else:
                    out[2 * (N * s + i)], out[2 * (N * s + i) + 1] = f32(mr + hr), f32(mi + hi)
    return out


def axpy(y, alpha, x, sub=False, xpay=False):
    """y = y +/- alpha x, or (XPAY) y = x +/- alpha y - word by word."""
    out = []
    for yk, xk in zip(y, x):
        p = f32(alpha * (yk if xpay else xk))
        base = xk if xpay else yk
        out.append(f32(base - p) if sub else f32(base + p))
    return out


def dot(x, y):
    """sum_k Re(conj(x_k) y_k) = sum (xr yr + xi yi), accumulated from +0."""
    acc = 0.0
    for k in range(0, len(x), 2):
        t = f32(f32(x[k] * y[k]) + f32(x[k + 1] * y[k + 1]))
        acc = f32(acc + t)
    return acc


def div(a, b):
    return f32(a / b)


# ---------------- cycle counts (derived from rtl/lat.v's schedule) ----------------
def cycles_dslash(L, N):
    # per row: 4N terms issued 4 cycles apart; finalize F0..F9 starts when the
    # last term is in stage 11, the next row 21 cycles after the last issue;
    # + decode, mass read, terminal
    return 3 + L * L * N * (4 * (4 * N - 1) + 21)


def cycles_axpy(L, N):
    return 4 * (2 * N * L * L - 1) + 8 + 1


def cycles_dot(L, N, slice_=False):
    n = N * (L if slice_ else L * L)
    return 4 * (n - 1) + 15


def cycles_div():
    # decode cycle + fp_div's 49 iterations and its start / done handshake + terminal
    return 53


# ---------------- float64 physics helpers ----------------
def mat_mul(a, b):
    n = len(a)
    return [[sum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)] for i in range(n)]


def mat_dag(a):
    n = len(a)
    return [[a[j][i].conjugate() for j in range(n)] for i in range(n)]


def det(a):
    n = len(a)
    m = [row[:] for row in a]
    d = 1 + 0j
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) == 0:
            return 0j
        if p != c:
            m[c], m[p] = m[p], m[c]
            d = -d
        d *= m[c][c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            for k in range(c, n):
                m[r][k] -= f * m[c][k]
    return d


def random_sun(N, rng, eps=1.0):
    """A float64 SU(N) element: Gram-Schmidt of 1 + eps*(random complex), det
    phase removed. Checked, not assumed."""
    g = [[(1.0 if i == j else 0.0) + eps * complex(rng.gauss(0, 1), rng.gauss(0, 1))
          for j in range(N)] for i in range(N)]
    cols = []
    for j in range(N):
        v = [g[i][j] for i in range(N)]
        for u in cols:
            p = sum(u[i].conjugate() * v[i] for i in range(N))
            v = [v[i] - p * u[i] for i in range(N)]
        nrm = math.sqrt(sum(abs(z) ** 2 for z in v))
        cols.append([z / nrm for z in v])
    m = [[cols[j][i] for j in range(N)] for i in range(N)]
    ph = cmath.phase(det(m))
    f = cmath.exp(-1j * ph / N)
    m = [[z * f for z in row] for row in m]
    uu = mat_mul(m, mat_dag(m))
    assert all(abs(uu[i][j] - (i == j)) < 1e-12 for i in range(N) for j in range(N))
    assert abs(det(m) - 1) < 1e-12
    return m


def identity(N):
    return [[complex(i == j) for j in range(N)] for i in range(N)]


def links_to_words(U, L, N):
    """U[s][mu] (float64 matrices) -> binary32 words in LAT's layout."""
    w = []
    for s in range(L * L):
        for mu in (0, 1):
            for r in range(N):
                for c in range(N):
                    z = U[s][mu][r][c]
                    w += [f32(z.real), f32(z.imag)]
    return w


def words_to_links(w, L, N):
    U = []
    for s in range(L * L):
        U.append([])
        for mu in (0, 1):
            b = 2 * N * N * (2 * s + mu)
            U[s].append([[complex(w[b + 2 * (N * r + c)], w[b + 2 * (N * r + c) + 1])
                          for c in range(N)] for r in range(N)])
    return U


def gauge_transform(U, g, L):
    """U'_mu(x) = g(x) U_mu(x) g(x+mu)^dag (float64)."""
    out = []
    for y in range(L):
        for x in range(L):
            s = site(x, y, L)
            fw = (site((x + 1) % L, y, L), site(x, (y + 1) % L, L))
            out.append([mat_mul(mat_mul(g[s], U[s][mu]), mat_dag(g[fw[mu]])) for mu in (0, 1)])
    return out


def dslash64(U, chi, m, L, N, dag=False):
    """The same operator in float64 on complex vectors chi[s][c] - an independent
    check of the binary32 model's signs and wiring."""
    out = []
    for y in range(L):
        for x in range(L):
            s = site(x, y, L)
            h = [0j] * N
            for mu, bwd, nb, lsite, neg in hop_terms(x, y, L):
                u = U[lsite][mu]
                for i in range(N):
                    t = sum((u[i][j] if not bwd else u[j][i].conjugate()) * chi[nb][j] for j in range(N))
                    h[i] += -t if neg else t
            out.append([m * chi[s][i] + (-0.5 if dag else 0.5) * h[i] for i in range(N)])
    return out


def field_to_words(chi, N):
    w = []
    for v in chi:
        for z in v:
            w += [f32(z.real), f32(z.imag)]
    return w


def words_to_field(w, L, N):
    return [[complex(w[2 * (N * s + c)], w[2 * (N * s + c) + 1]) for c in range(N)] for s in range(L * L)]


def rand_field(L, N, rng):
    return [[complex(rng.uniform(-1, 1), rng.uniform(-1, 1)) for _ in range(N)] for _ in range(L * L)]


if __name__ == "__main__":
    # self-check: the binary32 model agrees with the float64 operator, and
    # the staggered operator's anti-hermitian hop part K gives D^dag = m - K
    rng = random.Random(1)
    for N in (2, 3, 4):
        for L in (1, 2, 3, 4):
            U = [[random_sun(N, rng, 0.6) for _ in (0, 1)] for _ in range(L * L)]
            lw = links_to_words(U, L, N)
            U32 = words_to_links(lw, L, N)
            chi = rand_field(L, N, rng)
            cw = field_to_words(chi, N)
            c32 = words_to_field(cw, L, N)
            for dg in (False, True):
                a = words_to_field(dslash(lw, cw, 0.3, L, N, dg), L, N)
                b = dslash64(U32, c32, 0.3, L, N, dg)
                err = max(abs(a[s][i] - b[s][i]) for s in range(L * L) for i in range(N))
                assert err < 1e-5, (N, L, dg, err)
            # <psi, D chi> = <D^dag psi, chi>
            psi = rand_field(L, N, rng)
            d1 = dslash64(U32, c32, 0.3, L, N)
            d2 = dslash64(U32, psi, 0.3, L, N, True)
            l = sum(psi[s][i].conjugate() * d1[s][i] for s in range(L * L) for i in range(N))
            r = sum(d2[s][i].conjugate() * c32[s][i] for s in range(L * L) for i in range(N))
            assert abs(l - r) < 1e-12, (N, L, l, r)
    print("lat_model self-check OK: binary32 = float64 to 1e-5, D^dag is the adjoint of D (N = 2, 3, 4; L = 1..4)")
