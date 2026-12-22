// CIM - compute-in-memory block (AxISA v2.4 + v2.5, docs/ISA.md "CIM").
//
// A von Neumann core moves every word through one port: to add x to 64
// words it LOADs, adds and STOREs 64 times. Here the memory does it
// itself: each of the 64 words has its own adder and comparators, so
// CIM.ADD changes all 64 words in one cycle, CIM.FINDEQ/FINDLT compare
// all 64 at once (an associative memory: one match flag per word), and
// CIM.SUM/SUMF add them up through a 4-ary adder tree in 3 cycles.
// Only N registers talk to it (like memory - the confinement rule).
//
// funct = {instr[14], instr[26:24]}:
//   0 PUT    w[ns] = nt                       (ns >= 64 -> ILLEGAL)
//   1 GET    nd = w[ns]                       (ns >= 64 -> ILLEGAL)
//   2 ADD    w[i] += nt for every i
//   3 FINDEQ flag[i] = (w[i] == nt); nd = number of flags set
//   4 FINDLT flag[i] = (w[i] <  nt), signed; nd = number of flags set
//   5 FIRST  nd = lowest i with flag[i], or 0xFFFFFFFF if none
//   6 SUM    nd = sum of all w[i] (mod 2^32), 3 cycles
//   7 SUMF   nd = sum of the flagged w[i], 3 cycles
// v2.5 - the 64 words as a periodic 8x8 lattice, i = 8y + x:
//   8 NBR    w[x,y] = w[x-1,y] + w[x+1,y] + w[x,y-1] + w[x,y+1]
//            (mod 8 - a torus; every word at once, from the old values),
//            1 + 32/NBR_DIGIT cycles (9 with 4-bit digits)
//   9 MULS   w[i] = floor(w[i] * c / 2^16), c = nt[15:0] (Q0.16, 0 <= c < 1),
//            16 cycles  (nt[31:16] != 0 -> ILLEGAL)
//  10 ADDAT  w[ns] += nt, one word        (ns >= 64 -> ILLEGAL)
// (11..15 are rejected by the decoder.)
//
// The words and flags are cleared by reset (not by `initial`, which
// synthesis drops - the MTE tag-memory lesson). The words and flags
// change only on `commit` (the instruction really retires: not stalled,
// not trapped); NBR/MULS work in the accumulators `a` while the core is
// stalled and write the words on their last cycle, which is the commit.
//
// NBR is digit-serial: a word does not see its neighbours' whole 32-bit
// values, only NBR_DIGIT bits of them per cycle. Step 0 copies every word
// into its accumulator; each later step, every accumulator shifts right
// by one digit, its lowest digit going out to the four neighbours, and
// the digit of the sum (four incoming digits + a 2-bit carry) coming in
// at the top. After 32/NBR_DIGIT steps the accumulator holds the sum mod
// 2^32 - bit for bit what a 32-bit adder gives. Why: with whole words a
// word takes 4 x 32 wires from four other words (8,192 across the block,
// the torus' wrap-around ones spanning it), and on sky130 that did not
// route (GRT-0118 twice, 2026-12-18/19); 4-bit digits need 16 per word.
//
// Clock gating (clock_gate.v): each word, the flags, the accumulators and
// each SUM tree level get the clock only in a cycle that writes them -
// PUT/ADDAT wake one word, ADD/NBR/MULS all 64, FINDEQ/FINDLT the flags,
// SUM the tree, NBR/MULS the accumulators. In a program that never uses
// CIM its flip-flops see no clock edge at all.
`timescale 1ns/1ps

module cim #(
    parameter NBR_DIGIT = 4      // bits a word gets from each neighbour per NBR cycle: 1, 2, 4, 8, 16 or 32
) (
    input  wire        clk,
    input  wire        reset,
    input  wire        active,   // a CIM instruction is in the execute cycle
    input  wire [3:0]  funct,
    input  wire        commit,   // ... and it retires this cycle
    input  wire        run,      // the core is not halted (multi-cycle ops may advance)
    input  wire [31:0] idx,      // N[ns]: word index for PUT/GET/ADDAT
    input  wire [31:0] val,      // N[nt]: value for PUT/ADD/FINDEQ/FINDLT/ADDAT, c for MULS
    output wire [31:0] result,   // for GET/FINDEQ/FINDLT/FIRST/SUM/SUMF
    output wire        bad,      // PUT/GET/ADDAT index out of range, MULS c >= 1
    output wire        stall     // SUM/SUMF/NBR/MULS still working
);
    localparam WORDS = 64;
    localparam D = NBR_DIGIT, NDIG = 32 / NBR_DIGIT;
    localparam F_PUT = 4'd0, F_GET = 4'd1, F_ADD = 4'd2, F_FINDEQ = 4'd3,
               F_FINDLT = 4'd4, F_FIRST = 4'd5, F_SUM = 4'd6, F_SUMF = 4'd7,
               F_NBR = 4'd8, F_MULS = 4'd9, F_ADDAT = 4'd10;

    wire [31:0]     w [0:WORDS-1];  // g_word[i].q
    wire [31:0]     a [0:WORDS-1];  // g_word[i].acc
    wire [WORDS-1:0] flag;

    // ---- the NBR / MULS sequencer ----
    // step 0 is the instruction's first cycle (from idle); the last step
    // (NDIG for NBR, 15 for MULS) is the commit cycle that writes the words.
    wire       is_nbr  = active && (funct == F_NBR);
    wire       is_muls = active && (funct == F_MULS);
    wire       is_seq  = is_nbr || is_muls;
    reg        sq_busy;
    reg  [5:0] sq_k;
    wire [5:0] step    = sq_busy ? sq_k : 6'd0;
    wire [5:0] last    = is_nbr ? NDIG[5:0] : 6'd15;
    wire       sq_last = (step == last);
    // a MULS with an illegal c traps instead: it must not start (or stall)
    wire       sq_go   = is_seq && !sq_busy && run && !bad;
    always @(posedge clk or posedge reset) begin
        if (reset) begin
            sq_busy <= 1'b0; sq_k <= 6'd0;
        end else if (run) begin
            if (sq_go)                  begin sq_busy <= 1'b1; sq_k <= 6'd1; end
            else if (sq_busy && sq_last) sq_busy <= 1'b0;
            else if (sq_busy)            sq_k <= sq_k + 6'd1;
        end
    end

    // ---- every word computes on itself, at once ----
    // One 33-bit adder per word does every job:
    //   ADD/ADDAT  w + val           FINDLT  w - val (the sign of the
    //   difference, corrected for overflow, is w < val, signed)
    //   MULS       a + (c_k ? w : 0)   (step 0: 0 + ...); a = sum >>> 1
    // (NBR has its own small digit adder, below.)
    // MULS takes c's bits lowest first; after 16 halvings a holds exactly
    // floor(w * c / 2^16) - each step's floor composes into the total's.
    wire sub = !(funct == F_ADD || funct == F_ADDAT);
    wire [31:0] opnd = sub ? ~val : val;
    wire        c_k  = val[step[4:0]];
    wire [WORDS-1:0] eq, lt;
    wire [32:0] sum33 [0:WORDS-1];
    wire [D+1:0] dsum [0:WORDS-1];   // NBR: this step's digit sum, with its carry out
    wire [1:0]  cy   [0:WORDS-1];    // NBR: the carry into it
    genvar gi;
    generate
        for (gi = 0; gi < WORDS; gi = gi + 1) begin: g_cmp
            localparam X = gi % 8, Y = gi / 8;
            localparam N0 = 8 * Y + (X + 7) % 8, N1 = 8 * Y + (X + 1) % 8,
                       N2 = 8 * ((Y + 7) % 8) + X, N3 = 8 * ((Y + 1) % 8) + X;
            // the neighbours' lowest accumulator digits: at step k their digit k-1
            assign dsum[gi] = {2'd0, a[N0][D-1:0]} + {2'd0, a[N1][D-1:0]} +
                              {2'd0, a[N2][D-1:0]} + {2'd0, a[N3][D-1:0]} + {{D{1'b0}}, cy[gi]};
            wire [31:0] xa = !is_seq ? w[gi] : (step == 6'd0) ? 32'd0 : a[gi];
            wire [31:0] yb = !is_seq ? opnd  : (c_k ? w[gi] : 32'd0);
            wire        ci = !is_seq && sub;
            wire [32:0] r  = {xa[31], xa} + {yb[31], yb} + {32'd0, ci};
            assign sum33[gi] = r;
            assign eq[gi] = (w[gi] == val);
            // overflow of w - val: the operands' signs differ and the result's differs from w's
            assign lt[gi] = r[31] ^ ((w[gi][31] ^ val[31]) & (r[31] ^ w[gi][31]));
        end
    endgenerate

    wire [WORDS-1:0] hits = (funct == F_FINDEQ) ? eq : lt;
    reg  [6:0] hit_count;
    integer k;
    always @(*) begin
        hit_count = 7'd0;
        for (k = 0; k < WORDS; k = k + 1) hit_count = hit_count + {6'd0, hits[k]};
    end

    // lowest flagged word
    reg [31:0] first;
    integer kf;
    always @(*) begin
        first = 32'hFFFF_FFFF;
        for (kf = WORDS - 1; kf >= 0; kf = kf - 1) if (flag[kf]) first = kf;
    end

    // ---- SUM / SUMF: 64 -> 16 -> 4 -> 1, a register after each 4:1 level ----
    localparam S_IDLE = 2'd0, S_L2 = 2'd1, S_L3 = 2'd2;
    reg [1:0]  st;
    wire [31:0] p1 [0:15];
    wire [31:0] p2 [0:3];
    wire is_sum = active && (funct == F_SUM || funct == F_SUMF);
    wire sum_go = is_sum && (st == S_IDLE) && run;

    wire [31:0] m [0:WORDS-1];     // the words the sum takes
    generate
        for (gi = 0; gi < WORDS; gi = gi + 1) begin: g_mask
            assign m[gi] = (funct == F_SUM || flag[gi]) ? w[gi] : 32'd0;
        end
    endgenerate
    wire [31:0] total = (p2[0] + p2[1]) + (p2[2] + p2[3]);

    // in the terminal cycle (S_L3 / the last step) the result is ready: no stall
    assign stall = ((st == S_IDLE) ? sum_go : (st != S_L3)) ||
                   (sq_busy ? !sq_last : sq_go);

    always @(posedge clk or posedge reset) begin
        if (reset) st <= S_IDLE;
        else if (run) begin
            case (st)
                S_IDLE:  if (sum_go) st <= S_L2;
                S_L2:    st <= S_L3;
                default: st <= S_IDLE;      // S_L3: result taken this cycle
            endcase
        end
    end

    // level 1 is written on the SUM's first cycle, level 2 on its second
    wire en_p1 = sum_go;
    wire en_p2 = run && (st == S_L2);
    // One gate per 32-bit register, never a shared one: a gate in front of
    // hundreds of flip-flops sits on a deep clock subtree whose leaves get
    // the edge ~1-3 ns after the core's - and a word gated on its own
    // launches into them faster than that (the 2026-12-18 sky130 run: all
    // 305 hold violations were captures behind such shared gates). Small
    // gates give every gated register the same shallow subtree as a word.
    generate
        for (gi = 0; gi < 16; gi = gi + 1) begin: g_p1
            wire gck;
            reg  [31:0] q;
            (* keep *) clock_gate cg (.clk(clk), .en(en_p1), .gclk(gck));
            always @(posedge gck or posedge reset) begin
                if (reset)      q <= 32'd0;
                else if (en_p1) q <= (m[4*gi] + m[4*gi+1]) + (m[4*gi+2] + m[4*gi+3]);
            end
            assign p1[gi] = q;
        end
        for (gi = 0; gi < 4; gi = gi + 1) begin: g_p2
            wire gck;
            reg  [31:0] q;
            (* keep *) clock_gate cg (.clk(clk), .en(en_p2), .gclk(gck));
            always @(posedge gck or posedge reset) begin
                if (reset)      q <= 32'd0;
                else if (en_p2) q <= (p1[4*gi] + p1[4*gi+1]) + (p1[4*gi+2] + p1[4*gi+3]);
            end
            assign p2[gi] = q;
        end
    endgenerate

    // ---- the words themselves ----
    wire [5:0] wi = idx[5:0];
    assign bad = active && (((funct == F_PUT || funct == F_GET || funct == F_ADDAT) && (idx >= WORDS)) ||
                            ((funct == F_MULS) && (val[31:16] != 16'd0)));

    // the accumulators: written on every NBR/MULS step but the last
    wire en_a = run && is_seq && (sq_go || (sq_busy && !sq_last));

    // one clock gate per word: PUT/ADDAT wake only the word they write
    generate
        for (gi = 0; gi < WORDS; gi = gi + 1) begin: g_word
            reg  [31:0] q, acc;
            reg  [1:0]  carry;
            // NBR: the accumulator one digit on, the sum's digit coming in on top
            wire [31:0] shifted;
            if (D == 32) begin: g_whole
                assign shifted = dsum[gi][31:0];
            end else begin: g_digit
                assign shifted = {dsum[gi][D-1:0], acc[31:D]};
            end
            wire en = commit && (funct == F_ADD || funct == F_NBR || funct == F_MULS ||
                                 ((funct == F_PUT || funct == F_ADDAT) && wi == gi));
            wire gck, gck_a;
            (* keep *) clock_gate cg   (.clk(clk), .en(en),   .gclk(gck));
            (* keep *) clock_gate cg_a (.clk(clk), .en(en_a), .gclk(gck_a));
            always @(posedge gck or posedge reset) begin
                if (reset)   q <= 32'd0;
                else if (en) q <= (funct == F_PUT)  ? val :
                                  (funct == F_MULS) ? sum33[gi][32:1] :
                                  (funct == F_NBR)  ? shifted :
                                                      sum33[gi][31:0];   // ADD, ADDAT
            end
            always @(posedge gck_a or posedge reset) begin
                if (reset) begin
                    acc <= 32'd0; carry <= 2'd0;
                end else if (en_a) begin
                    acc   <= is_muls ? sum33[gi][32:1] : (step == 6'd0) ? q : shifted;
                    carry <= (step == 6'd0) ? 2'd0 : dsum[gi][D+1:D];
                end
            end
            assign cy[gi] = carry;
            assign w[gi] = q;
            assign a[gi] = acc;
        end
    endgenerate

    wire en_f = commit && (funct == F_FINDEQ || funct == F_FINDLT);
    generate
        for (gi = 0; gi < 2; gi = gi + 1) begin: g_flag
            wire gck;
            reg  [31:0] q;
            (* keep *) clock_gate cg (.clk(clk), .en(en_f), .gclk(gck));
            always @(posedge gck or posedge reset) begin
                if (reset)     q <= 32'd0;
                else if (en_f) q <= hits[32*gi +: 32];
            end
            assign flag[32*gi +: 32] = q;
        end
    endgenerate

    assign result = (funct == F_GET)                        ? w[wi] :
                    (funct == F_FINDEQ || funct == F_FINDLT) ? {25'd0, hit_count} :
                    (funct == F_FIRST)                      ? first :
                                                              total;
endmodule
