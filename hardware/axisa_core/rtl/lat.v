// AxISA v2.6: LAT - quarks on the lattice (docs/ISA.md "LAT").
//
// Staggered (Kogut-Susskind) fermions on a periodic-in-x, antiperiodic-
// in-t L x L lattice (L = 1..4) with SU(NC) links, NC a parameter:
//   funct 0 DSLASH  [a] = D [b]   (f1: D^dag), links [c], mass N[d]
//       (D chi)(x) = m chi(x) + 1/2 sum_mu eta_mu(x) [U_mu(x) chi(x+mu)
//                                            - U_mu(x-mu)^dag chi(x-mu)]
//   funct 1 AXPY    [a] = [a] +/- N[b] [c]    (f1: minus; f2: XPAY,
//                   [a] = [c] +/- N[b] [a])
//   funct 2 DOT     N[a] = sum Re(conj([b]) [c])   (f2: one time slice)
//   funct 3 DIV     N[a] = N[b] / N[c]
// A field is L^2 sites of NC complex binary32 (site s = y L + x, color c
// at words 2(NC s + c), Re then Im); links are in SWEEP's layout, U_mu at
// words 2 NC^2 (2 s + mu), element (r, c) at 2(NC r + c).
//
// Everything runs on the core's shared fp_mul2 / fp_addsub2 (and fp_div for
// DIV): cpu_core.v muxes lat's operands in while `busy`. The exact rounding
// order is the one in tools/lat_model.py.
//
// DSLASH and DOT use one token pipeline: a complex multiply-accumulate term
// is issued every 4 cycles. Relative to its issue cycle r0:
//   r0 address A.re  r1 A.im   r2 B.re   r3 B.im   (data one cycle later)
//   r4 snapshot (a, b, c, d) - a = A.re, b = A.im (conj), c = B.re, d = B.im
//   r5 mul a*c   r6 mul b*d   r7 mul a*d   r8 mul b*c
//   r8 add tRe = p1 -/+ p2 (DOT: +)   r10 add tIm = p3 + p4
//   r11 add accRe +/-= tRe            r13 add accIm +/-= tIm
// Memory slots r0..r3, multiplier r5..r8 and adder r8, r10, r11, r13 are
// all different mod 4, so terms 4 cycles apart never collide, and every
// register is read before the next term rewrites it. A DSLASH row (one
// site, one color: 4 hops x NC terms) then finalizes, overlapping the
// pipeline's tail: F0..F9 read chi_i(x), m chi, 1/2 acc, add, write 2 words.
// AXPY runs its own 7-stage pipeline, one word every 4 cycles:
//   r0 read x  r1 read y  r3 mul alpha*(x or y)  r5 add  r7 write y
`timescale 1ns/1ps

module lat #(
    parameter NC = 3,
    parameter DMEM_BYTES = 8192,
    parameter [31:0] UART_LO = 32'h0000_1000,
    parameter [31:0] UART_HI = 32'h0000_100C
) (
    input  wire        clk,
    input  wire        reset,
    input  wire        en,          // !halted && !fa_wait
    input  wire        active,      // the instruction in execute is LAT
    input  wire        dec_trap,
    input  wire [2:0]  funct,
    input  wire        f1, f2,
    input  wire [1:0]  l1,          // L - 1
    input  wire [31:0] pa, pb, pc,  // N[a], N[b], N[c]; pa = N[d] in S_MASS
    output wire        bad,         // ILLEGAL: base or overlap check failed
    output wire        stall,
    output wire        busy,
    output wire        need_mass,   // cpu_core routes N port A to d
    // data memory (physical)
    output wire [31:0] mem_addr,
    output wire        mem_we,
    output wire [31:0] mem_wdata,
    input  wire [31:0] mem_rdata,
    // shared FPU
    output wire [31:0] mul_a, mul_b,
    output wire [31:0] add_a, add_b,
    output wire        add_sub,
    input  wire [31:0] mul_res, add_res,
    output wire        div_req,
    output wire [31:0] div_a, div_b,
    input  wire [31:0] div_res,
    input  wire        div_done,
    output wire [31:0] result
);
    localparam CW = (NC > 2) ? 2 : 1;        // color counter width (NC = 2..4)
    localparam NW = 2 * NC;                  // words per site
    localparam LW = 2 * NC * NC;             // words per link
    localparam [31:0] HALF = 32'h3F000000;   // 0.5f

    localparam F_DSLASH = 3'd0, F_AXPY = 3'd1, F_DOT = 3'd2, F_DIV = 3'd3;

    localparam S_IDLE = 4'd0, S_MASS = 4'd1, S_RUN = 4'd2, S_DRAIN = 4'd3,
               S_F0 = 4'd4, S_DV = 4'd14, S_TERM = 4'd15;   // S_F0..S_F9 = 4..13

    reg [3:0]  st;
    reg [2:0]  fn;
    reg        dg, xp;          // f1 (D^dag / minus), f2 (XPAY / slice)
    reg [1:0]  lm1;             // L - 1
    reg [31:0] ba, bb, bc, sc;  // bases a, b, c; scalar (mass, alpha)
    reg [31:0] res_r;

    // ---------------- sizes and the decode-cycle checks ----------------
    wire [2:0]  lval  = {1'b0, l1} + 3'd1;
    wire [4:0]  l2    = lval * lval;
    wire [32:0] fb    = l2 * (8 * NC);                 // field bytes
    wire [32:0] lb    = l2 * (16 * NC * NC);           // link bytes
    wire [32:0] sb    = lval * (8 * NC);               // one time slice

    function inmem(input [31:0] base, input [32:0] size);
        reg [32:0] e;
        begin
            e = {1'b0, base} + size;
            inmem = (base[1:0] == 2'b00) &&
                    ((e <= {1'b0, UART_LO}) || ((base >= UART_HI) && (e <= DMEM_BYTES)));
        end
    endfunction
    function disjoint(input [31:0] x, input [32:0] sx, input [31:0] y, input [32:0] sy);
        disjoint = (({1'b0, x} + sx) <= {1'b0, y}) || (({1'b0, y} + sy) <= {1'b0, x});
    endfunction

    wire bad_dslash = !inmem(pa, fb) || !inmem(pb, fb) || !inmem(pc, lb) ||
                      !disjoint(pa, fb, pb, fb) || !disjoint(pa, fb, pc, lb);
    wire bad_axpy   = !inmem(pa, fb) || !inmem(pc, fb) || !((pa == pc) || disjoint(pa, fb, pc, fb));
    wire bad_dot    = f2 ? (!inmem(pb, sb) || !inmem(pc, sb)) : (!inmem(pb, fb) || !inmem(pc, fb));
    assign bad = active && (st == S_IDLE) &&
                 ((funct == F_DSLASH) ? bad_dslash : (funct == F_AXPY) ? bad_axpy :
                  (funct == F_DOT) ? bad_dot : 1'b0);

    wire go = active && (st == S_IDLE) && !dec_trap && !bad;
    assign stall     = (st == S_IDLE) ? go : (st != S_TERM);
    assign busy      = (st != S_IDLE);
    assign need_mass = (st == S_MASS);
    assign result    = (fn == F_DOT) ? accre : res_r;   // DOT: the sum is ready in S_TERM

    // ---------------- DSLASH / DOT term counters ----------------
    reg [1:0]    sx, sy, h;
    reg [CW-1:0] ci, cj;        // row color i, term color j
    reg [6:0]    k;             // DOT term (complex word) index
    reg [1:0]    cnt;           // issue slot
    reg          issuing;       // terms of this row / dot still to issue
    reg [3:0]    dcnt;          // drain counter

    wire [6:0] dot_n  = xp ? (({5'd0, lm1} + 7'd1) * NC) : (({5'd0, lm1} + 7'd1) * ({5'd0, lm1} + 7'd1) * NC);
    wire       is_mac = (fn == F_DSLASH) || (fn == F_DOT);
    wire       issue  = (st == S_RUN) && is_mac && issuing && (cnt == 2'd0);
    wire       t_last = (fn == F_DOT) ? (k == dot_n - 7'd1) : ((h == 2'd3) && (cj == NC - 1));

    // the neighbour of this term
    wire       mu  = h[1], bwd = h[0];
    wire [1:0] xp1 = (sx == lm1) ? 2'd0 : sx + 2'd1, xm1 = (sx == 2'd0) ? lm1 : sx - 2'd1;
    wire [1:0] yp1 = (sy == lm1) ? 2'd0 : sy + 2'd1, ym1 = (sy == 2'd0) ? lm1 : sy - 2'd1;
    wire [1:0] nx  = mu ? sx : (bwd ? xm1 : xp1);
    wire [1:0] ny  = mu ? (bwd ? ym1 : yp1) : sy;
    wire [3:0] s_here = sy * ({1'b0, lm1} + 3'd1) + {2'b00, sx};
    wire [3:0] s_nb   = ny * ({1'b0, lm1} + 3'd1) + {2'b00, nx};
    wire [3:0] s_link = bwd ? s_nb : s_here;
    wire [CW-1:0] urow = bwd ? cj : ci, ucol = bwd ? ci : cj;
    wire [31:0] u_addr = bc + ((LW * ({s_link, 1'b0} + mu) + 2 * (NC * urow + ucol)) << 2);
    wire [31:0] x_addr = bb + ((NW * s_nb + 2 * cj) << 2);
    wire        eta_neg = mu & sx[0];
    wire        wrap    = mu & (bwd ? (sy == 2'd0) : (sy == lm1));
    wire        t_neg   = bwd ? !(eta_neg ^ wrap) : (eta_neg ^ wrap);
    wire        t_first = (fn == F_DOT) ? (k == 7'd0) : ((h == 2'd0) && (cj == 0));
    wire [31:0] a_addr  = (fn == F_DOT) ? bb + {22'd0, k, 3'b000} : u_addr;   // DOT: x_k
    wire [31:0] b_addr  = (fn == F_DOT) ? bc + {22'd0, k, 3'b000} : x_addr;   // DOT: y_k

    // ---------------- the MAC token pipeline ----------------
    reg [14:1] tv, tconj, tneg, tfirst;
    reg [31:0] ta_r, tb_r;                       // this term's A / B element address
    reg [31:0] ra, rb, rc, ma, mb, mc, md, p1, p2, p3, p4, tre, tim, accre, accim;

    // ---------------- AXPY ----------------
    reg [7:1]  av;
    reg [31:0] ax_rd_x, ax_rd_y, ax_wr;          // pointers
    reg [7:0]  ax_n;                             // words still to issue
    reg [31:0] xv, yv, aq, ao;
    wire       ax_issue = (st == S_RUN) && (fn == F_AXPY) && (ax_n != 8'd0) && (cnt == 2'd0);
    wire [7:0] ax_words = l2 * NW;

    // ---------------- DSLASH finalize ----------------
    reg [31:0] fxr, fxi, q1, q2, q3, q4, ore, oim;
    wire [3:0]  fs     = st - S_F0;                // finalize step 0..9
    wire        in_fin = (st >= S_F0) && (st <= S_F0 + 4'd9);
    wire [31:0] row_off = (NW * s_here + 2 * ci) << 2;

    // ---------------- memory ----------------
    reg [31:0] maddr;
    always @(*) begin
        maddr = 32'b0;
        if (issue)              maddr = a_addr;                 // r0
        else if (tv[1])         maddr = ta_r + 32'd4;           // r1
        else if (tv[2])         maddr = tb_r;                   // r2
        else if (tv[3])         maddr = tb_r + 32'd4;           // r3
        else if (ax_issue)      maddr = ax_rd_x;                // AXPY r0
        else if (av[1])         maddr = ax_rd_y - 32'd4;        // AXPY r1 (pointer already moved on)
        else if (av[7])         maddr = ax_wr;                  // AXPY r7
        else if (in_fin && fs == 4'd0) maddr = bb + row_off;
        else if (in_fin && fs == 4'd1) maddr = bb + row_off + 32'd4;
        else if (in_fin && fs == 4'd8) maddr = ba + row_off;
        else if (in_fin && fs == 4'd9) maddr = ba + row_off + 32'd4;
    end
    assign mem_addr  = maddr;
    assign mem_we    = av[7] || (in_fin && (fs == 4'd8 || fs == 4'd9));
    assign mem_wdata = av[7] ? ao : (fs == 4'd8) ? ore : oim;

    // ---------------- FPU operands ----------------
    reg [31:0] mua, mub, ada, adb;
    reg        ads;
    always @(*) begin
        mua = 32'b0; mub = 32'b0; ada = 32'b0; adb = 32'b0; ads = 1'b0;
        // multiplier: one user per cycle
        if (tv[5])       begin mua = ma; mub = mc; end
        else if (tv[6])  begin mua = mb; mub = md; end
        else if (tv[7])  begin mua = ma; mub = md; end
        else if (tv[8])  begin mua = mb; mub = mc; end
        else if (av[3])  begin mua = sc; mub = xp ? yv : xv; end
        else if (in_fin && fs == 4'd2) begin mua = sc;   mub = fxr; end
        else if (in_fin && fs == 4'd3) begin mua = sc;   mub = fxi; end
        else if (in_fin && fs == 4'd4) begin mua = HALF; mub = accre; end
        else if (in_fin && fs == 4'd5) begin mua = HALF; mub = accim; end
        // adder: one user per cycle
        if (tv[8])       begin ada = p1; adb = p2; ads = (fn != F_DOT); end
        else if (tv[10]) begin ada = p3; adb = p4; ads = 1'b0; end
        else if (tv[11]) begin ada = tfirst[11] ? 32'b0 : accre; adb = tre; ads = tneg[11]; end
        else if (tv[13]) begin ada = tfirst[13] ? 32'b0 : accim; adb = tim; ads = tneg[13]; end
        else if (av[5])  begin ada = xp ? xv : yv; adb = aq; ads = dg; end
        else if (in_fin && fs == 4'd6) begin ada = q1; adb = q3; ads = dg; end
        else if (in_fin && fs == 4'd7) begin ada = q2; adb = q4; ads = dg; end
    end
    assign mul_a = mua; assign mul_b = mub;
    assign add_a = ada; assign add_b = adb; assign add_sub = ads;
    assign div_req = (st == S_DV);
    assign div_a = sc; assign div_b = bc;

    // ---------------- sequencing ----------------
    wire row_last_site = (sx == lm1) && (sy == lm1);

    always @(posedge clk or posedge reset) begin
        if (reset) begin
            st <= S_IDLE; fn <= 3'd0; dg <= 1'b0; xp <= 1'b0; lm1 <= 2'd0;
            ba <= 32'b0; bb <= 32'b0; bc <= 32'b0; sc <= 32'b0; res_r <= 32'b0;
            sx <= 2'd0; sy <= 2'd0; h <= 2'd0; ci <= 0; cj <= 0; k <= 7'd0;
            cnt <= 2'd0; issuing <= 1'b0; dcnt <= 4'd0;
            tv <= 14'b0; tconj <= 14'b0; tneg <= 14'b0; tfirst <= 14'b0;
            ta_r <= 32'b0; tb_r <= 32'b0;
            ra <= 32'b0; rb <= 32'b0; rc <= 32'b0; ma <= 32'b0; mb <= 32'b0; mc <= 32'b0; md <= 32'b0;
            p1 <= 32'b0; p2 <= 32'b0; p3 <= 32'b0; p4 <= 32'b0;
            tre <= 32'b0; tim <= 32'b0; accre <= 32'b0; accim <= 32'b0;
            av <= 7'b0; ax_rd_x <= 32'b0; ax_rd_y <= 32'b0; ax_wr <= 32'b0; ax_n <= 8'd0;
            xv <= 32'b0; yv <= 32'b0; aq <= 32'b0; ao <= 32'b0;
            fxr <= 32'b0; fxi <= 32'b0; q1 <= 32'b0; q2 <= 32'b0; q3 <= 32'b0; q4 <= 32'b0;
            ore <= 32'b0; oim <= 32'b0;
        end else if (en) begin
            // ---- MAC pipeline ----
            tv     <= {tv[13:1], issue};
            tconj  <= {tconj[13:1], (fn == F_DSLASH) && bwd};
            tneg   <= {tneg[13:1], (fn == F_DSLASH) && t_neg};
            tfirst <= {tfirst[13:1], t_first};
            if (issue) begin ta_r <= a_addr; tb_r <= b_addr; end
            if (tv[1]) ra <= mem_rdata;                                        // A.re
            if (tv[2]) rb <= {mem_rdata[31] ^ tconj[2], mem_rdata[30:0]};      // A.im (conj)
            if (tv[3]) rc <= mem_rdata;                                        // B.re
            if (tv[4]) begin ma <= ra; mb <= rb; mc <= rc; md <= mem_rdata; end
            if (tv[6])  p1 <= mul_res;
            if (tv[7])  p2 <= mul_res;
            if (tv[8])  p3 <= mul_res;
            if (tv[9])  begin p4 <= mul_res; tre <= add_res; end
            if (tv[11]) tim <= add_res;
            if (tv[12]) accre <= add_res;
            if (tv[14]) accim <= add_res;

            // ---- AXPY pipeline ----
            av <= {av[6:1], ax_issue};
            if (av[1]) xv <= mem_rdata;
            if (av[2]) yv <= mem_rdata;
            if (av[4]) aq <= mul_res;
            if (av[6]) ao <= add_res;
            if (av[7]) ax_wr <= ax_wr + 32'd4;

            // ---- finalize ----
            if (in_fin && fs == 4'd1) fxr <= mem_rdata;
            if (in_fin && fs == 4'd2) fxi <= mem_rdata;
            if (in_fin && fs == 4'd3) q1 <= mul_res;
            if (in_fin && fs == 4'd4) q2 <= mul_res;
            if (in_fin && fs == 4'd5) q3 <= mul_res;
            if (in_fin && fs == 4'd6) q4 <= mul_res;
            if (in_fin && fs == 4'd7) ore <= add_res;
            if (in_fin && fs == 4'd8) oim <= add_res;

            if (st == S_RUN || st == S_DRAIN) cnt <= cnt + 2'd1;

            case (st)
                S_IDLE: if (go) begin
                    fn <= funct; dg <= f1; xp <= f2; lm1 <= l1;
                    ba <= pa; bb <= pb; bc <= pc; sc <= pb;
                    sx <= 2'd0; sy <= 2'd0; h <= 2'd0; ci <= 0; cj <= 0; k <= 7'd0;
                    cnt <= 2'd0; issuing <= 1'b1;
                    ax_rd_x <= pc; ax_rd_y <= pa; ax_wr <= pa; ax_n <= ax_words;
                    st <= (funct == F_DSLASH) ? S_MASS : (funct == F_DIV) ? S_DV : S_RUN;
                end
                S_MASS: begin sc <= pa; st <= S_RUN; end
                S_RUN: begin
                    if (ax_issue) begin
                        ax_rd_x <= ax_rd_x + 32'd4; ax_rd_y <= ax_rd_y + 32'd4;
                        ax_n <= ax_n - 8'd1;
                        if (ax_n == 8'd1) begin dcnt <= 4'd0; st <= S_DRAIN; end
                    end
                    if (issue) begin
                        if (t_last) begin
                            issuing <= 1'b0; dcnt <= 4'd0; st <= S_DRAIN;
                            h <= 2'd0; cj <= 0;
                        end else if (fn == F_DOT) k <= k + 7'd1;
                        else if (cj == NC - 1) begin cj <= 0; h <= h + 2'd1; end
                        else cj <= cj + 1'b1;
                    end
                end
                // after the last issue at t0: DSLASH finalizes from t0+11, DOT's
                // sum is ready at t0+13, AXPY's last write is at t0+7
                S_DRAIN: begin
                    dcnt <= dcnt + 4'd1;
                    if (fn == F_DSLASH && dcnt == 4'd9) st <= S_F0;
                    if (fn == F_DOT    && dcnt == 4'd11) st <= S_TERM;
                    if (fn == F_AXPY   && dcnt == 4'd5) st <= S_TERM;
                end
                S_DV: if (div_done) begin res_r <= div_res; st <= S_TERM; end
                S_TERM: st <= S_IDLE;
                default: begin                                  // S_F0 .. S_F9
                    if (fs != 4'd9) st <= st + 4'd1;
                    else begin
                        cnt <= 2'd0; issuing <= 1'b1;
                        if (ci != NC - 1) begin ci <= ci + 1'b1; st <= S_RUN; end
                        else begin
                            ci <= 0;
                            if (row_last_site) st <= S_TERM;
                            else begin
                                st <= S_RUN;
                                sx <= (sx == lm1) ? 2'd0 : sx + 2'd1;
                                if (sx == lm1) sy <= sy + 2'd1;
                            end
                        end
                    end
                end
            endcase
        end
    end
endmodule
