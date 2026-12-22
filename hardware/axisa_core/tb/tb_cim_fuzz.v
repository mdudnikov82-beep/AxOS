// rtl/cim.v alone against a plain behavioral model: random operations
// on random (and edge-case) values - the shared adder/comparator, the
// signed overflow cases of FINDLT, the flags, FIRST and the SUM tree;
// v2.5: NBR on the 8x8 torus, MULS (floor of w*c/2^16), ADDAT, the
// stall cycles of every multi-cycle op, and the clock gates' edges.
`timescale 1ns/1ps

module tb_cim_fuzz;
    reg clk, reset, active, commit;
    reg [3:0] funct;
    reg [31:0] idx, val;
    wire [31:0] result;
    wire bad, stall;

    cim dut (.clk(clk), .reset(reset), .active(active), .funct(funct), .commit(commit),
             .run(1'b1), .idx(idx), .val(val), .result(result), .bad(bad), .stall(stall));

    always #5 clk = ~clk;

    reg [31:0] mw [0:63], old [0:63];
    reg [63:0] mflag;
    reg [31:0] expect_r, acc;
    reg [63:0] prod;
    integer n, i, x, y, errors, ops, cnt, stalls, want_stalls;

    // clock gating: word 5's gated clock and the flags' must pulse exactly
    // once per operation that writes them, and never otherwise
    integer edges_w5 = 0, edges_f = 0, want_w5 = 0, want_f = 0, edges_a = 0, want_a = 0;
    always @(posedge dut.g_word[5].gck) if (!reset) edges_w5 = edges_w5 + 1;
    always @(posedge dut.g_flag[1].gck) if (!reset) edges_f  = edges_f + 1;
    always @(posedge dut.g_word[5].gck_a) if (!reset) edges_a  = edges_a + 1;

    function [31:0] pick;
        input integer r;
        case (r % 8)
            0: pick = 32'h8000_0000;
            1: pick = 32'h7FFF_FFFF;
            2: pick = 32'hFFFF_FFFF;
            3: pick = 32'd0;
            4: pick = mw[$urandom % 64];          // makes FINDEQ hit
            default: pick = $urandom;
        endcase
    endfunction

    initial begin
        clk = 0; reset = 1; active = 0; commit = 0; funct = 0; idx = 0; val = 0;
        errors = 0; ops = 0;
        for (i = 0; i < 64; i = i + 1) mw[i] = 0;
        mflag = 0;
        @(posedge clk); @(negedge clk); reset = 0;
        for (n = 0; n < 20000; n = n + 1) begin
            funct = (n < 200) ? 4'd0 : $urandom % 11;   // fill first
            idx = ($urandom % 16 == 0) ? 64 + $urandom % 100 : $urandom % 64;
            val = pick($urandom);
            // MULS: c is Q0.16 - mostly a legal c (edges 0, 1/65536, 0xFFFF), sometimes not
            if (funct == 9 && $urandom % 8 != 0)
                case ($urandom % 6) 0: val = 0; 1: val = 1; 2: val = 32'hFFFF; default: val = $urandom % 65536; endcase
            active = 1;
            // the model's answer, before the clock edge
            case (funct)
                1: expect_r = mw[idx[5:0]];
                3, 4: begin
                    cnt = 0;
                    for (i = 0; i < 64; i = i + 1)
                        if (funct == 3 ? (mw[i] == val) : ($signed(mw[i]) < $signed(val))) cnt = cnt + 1;
                    expect_r = cnt;
                end
                5: begin
                    expect_r = 32'hFFFF_FFFF;
                    for (i = 63; i >= 0; i = i - 1) if (mflag[i]) expect_r = i;
                end
                6, 7: begin
                    acc = 0;
                    for (i = 0; i < 64; i = i + 1) if (funct == 6 || mflag[i]) acc = acc + mw[i];
                    expect_r = acc;
                end
                default: expect_r = 0;
            endcase
            #1;
            if (bad !== (((funct == 0 || funct == 1 || funct == 10) && idx >= 64) ||
                         (funct == 9 && val[31:16] != 0))) begin
                $display("FAIL n=%0d bad=%b funct=%0d idx=%0d", n, bad, funct, idx); errors = errors + 1;
            end
            commit = !bad;
            // SUM/SUMF/NBR/MULS: wait out the stall cycles (the CPU would be frozen)
            stalls = 0;
            want_stalls = (funct == 6 || funct == 7) ? 2 : (funct == 8) ? dut.NDIG : (funct == 9 && !bad) ? 15 : 0;
            while (stall) begin
                commit = 0;
                @(negedge clk);
                #1;
                stalls = stalls + 1;
            end
            if (stalls !== want_stalls) begin
                $display("FAIL n=%0d funct=%0d stalled %0d cycles, want %0d", n, funct, stalls, want_stalls);
                errors = errors + 1;
            end
            if (!bad && funct != 0 && funct != 2 && funct < 8 && result !== expect_r) begin
                $display("FAIL n=%0d funct=%0d val=%h got %h expected %h", n, funct, val, result, expect_r);
                errors = errors + 1;
            end
            commit = !bad;
            @(negedge clk);
            // the model's state change
            if (!bad && (funct == 2 || funct == 8 || funct == 9 ||
                         ((funct == 0 || funct == 10) && idx[5:0] == 5))) want_w5 = want_w5 + 1;
            if (!bad && (funct == 3 || funct == 4)) want_f = want_f + 1;
            if (!bad) want_a = want_a + want_stalls * (funct == 8 || funct == 9);
            for (i = 0; i < 64; i = i + 1) old[i] = mw[i];
            if (!bad) case (funct)
                0: mw[idx[5:0]] = val;
                2: for (i = 0; i < 64; i = i + 1) mw[i] = mw[i] + val;
                8: for (i = 0; i < 64; i = i + 1) begin
                    x = i % 8; y = i / 8;
                    mw[i] = old[8*y + (x+7)%8] + old[8*y + (x+1)%8] + old[8*((y+7)%8) + x] + old[8*((y+1)%8) + x];
                end
                9: for (i = 0; i < 64; i = i + 1) begin
                    prod = $signed({{32{mw[i][31]}}, mw[i]}) * $signed({48'd0, val[15:0]});
                    mw[i] = prod[47:16];   // floor: arithmetic shift of the exact 64-bit product
                end
                10: mw[idx[5:0]] = mw[idx[5:0]] + val;
                3: for (i = 0; i < 64; i = i + 1) mflag[i] = (mw[i] == val);
                4: for (i = 0; i < 64; i = i + 1) mflag[i] = ($signed(mw[i]) < $signed(val));
                default: ;
            endcase
            ops = ops + 1;
            active = 0; commit = 0;
            for (i = 0; i < 64; i = i + 1)
                if (dut.w[i] !== mw[i]) begin
                    if (errors < 10) $display("FAIL n=%0d word %0d = %h, model %h", n, i, dut.w[i], mw[i]);
                    errors = errors + 1;
                end
            if (dut.flag !== mflag) begin $display("FAIL n=%0d flags", n); errors = errors + 1; end
            if (errors > 20) n = 1 << 30;
        end
        if (edges_w5 !== want_w5 || edges_f !== want_f || edges_a !== want_a) begin
            $display("FAIL clock gating: word 5 got %0d edges (want %0d), flags %0d (want %0d), accumulators %0d (want %0d)",
                     edges_w5, want_w5, edges_f, want_f, edges_a, want_a);
            errors = errors + 1;
        end else
            $display("clock gating: word 5 clocked %0d times, flags %0d, accumulators %0d, in %0d operations",
                     edges_w5, edges_f, edges_a, ops);
        if (errors == 0) $display("ALL AXISA CIM FUZZ TESTS PASSED (%0d operations)", ops);
        else $display("%0d AXISA CIM FUZZ MISMATCHES", errors);
        $finish;
    end
endmodule
