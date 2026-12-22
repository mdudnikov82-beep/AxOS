// rtl/lat.v on its own, with the core's real FPU (fp_mul2, fp_addsub2,
// fp_div) and a synchronous-read memory - against tools/lat_model.py.
// tools/gen_lat_unit.py writes the memory image, the operations and every
// expected word, result and cycle count; -DLAT_NC=2/3/4 picks the colors.
`timescale 1ns/1ps
`ifndef LAT_NC
`define LAT_NC 3
`endif

module tb_lat_unit;
    localparam NC = `LAT_NC;
    localparam PREFIX = (NC == 2) ? "tb/lat_unit_N2" : (NC == 3) ? "tb/lat_unit_N3" : "tb/lat_unit_N4";

    reg clk = 0, reset = 1;
    always #5 clk = ~clk;

    reg  [31:0] mem [0:2047];
    reg  [31:0] want [0:2047];
    reg  [31:0] ops [0:4095];      // 10 words per operation
    wire [31:0] mem_addr, mem_wdata, mul_a, mul_b, add_a, add_b, mul_res, add_res, div_a, div_b, div_res, result;
    wire        mem_we, add_sub, div_req, div_busy, div_done, bad, stall, busy, need_mass;
    reg  [31:0] rdata;
    always @(posedge clk) begin
        rdata <= mem[mem_addr[12:2]];
        if (mem_we) mem[mem_addr[12:2]] <= mem_wdata;
    end

    reg        active;
    reg [2:0]  funct;
    reg        f1, f2;
    reg [1:0]  l1;
    reg [31:0] pa, pb, pc, pd;

    fp_mul2    m (.clk(clk), .reset(reset), .a(mul_a), .b(mul_b), .result(mul_res));
    fp_addsub2 a (.clk(clk), .reset(reset), .a(add_a), .b(add_b), .op_sub(add_sub), .result(add_res));
    fp_div     d (.clk(clk), .reset(reset), .start(div_req && !div_busy), .a(div_a), .b(div_b),
                  .busy(div_busy), .done(div_done), .result(div_res));
    lat #(.NC(NC)) dut (
        .clk(clk), .reset(reset), .en(1'b1), .active(active), .dec_trap(1'b0),
        .funct(funct), .f1(f1), .f2(f2), .l1(l1),
        .pa(need_mass ? pd : pa), .pb(pb), .pc(pc),
        .bad(bad), .stall(stall), .busy(busy), .need_mass(need_mass),
        .mem_addr(mem_addr), .mem_we(mem_we), .mem_wdata(mem_wdata), .mem_rdata(rdata),
        .mul_a(mul_a), .mul_b(mul_b), .add_a(add_a), .add_b(add_b), .add_sub(add_sub),
        .mul_res(mul_res), .add_res(add_res),
        .div_req(div_req), .div_a(div_a), .div_b(div_b), .div_res(div_res), .div_done(div_done),
        .result(result)
    );

    integer n_ops, i, w, cyc, errors;
    reg [31:0] info;
    initial begin
        $readmemh({PREFIX, "_mem.hex"}, mem);
        $readmemh({PREFIX, "_want.hex"}, want);
        $readmemh({PREFIX, "_ops.hex"}, ops);
        n_ops = ops[0];
        errors = 0; active = 0; funct = 0; f1 = 0; f2 = 0; l1 = 0; pa = 0; pb = 0; pc = 0; pd = 0;
        repeat (3) @(posedge clk);
        reset = 0;
        for (i = 0; i < n_ops; i = i + 1) begin
            @(negedge clk);
            info = ops[1 + 10 * i];
            funct = info[2:0]; f1 = info[3]; f2 = info[4]; l1 = info[6:5];
            pa = ops[2 + 10 * i]; pb = ops[3 + 10 * i]; pc = ops[4 + 10 * i]; pd = ops[5 + 10 * i];
            active = 1; cyc = 1;
            #1;
            if (bad !== ops[6 + 10 * i][0]) begin
                $display("op %0d: bad = %b, want %b", i, bad, ops[6 + 10 * i][0]); errors = errors + 1;
            end
            if (!bad) begin
                while (stall) begin @(negedge clk); cyc = cyc + 1; #1; end
                if (ops[8 + 10 * i] != 0 && result !== ops[7 + 10 * i]) begin
                    $display("op %0d: result %h, want %h", i, result, ops[7 + 10 * i]); errors = errors + 1;
                end
                if (ops[9 + 10 * i] != 0 && cyc != ops[9 + 10 * i]) begin
                    $display("op %0d: %0d cycles, want %0d", i, cyc, ops[9 + 10 * i]); errors = errors + 1;
                end
            end
            @(negedge clk);
            active = 0;
            @(negedge clk);
        end
        for (w = 0; w < 2048; w = w + 1)
            if (mem[w] !== want[w]) begin
                if (errors < 40) $display("mem[%0d] (0x%h) = %h, want %h", w, 4 * w, mem[w], want[w]);
                errors = errors + 1;
            end
        if (errors == 0) $display("ALL AXISA LAT UNIT TESTS PASSED (NC=%0d, %0d operations)", NC, n_ops);
        else             $display("%0d AXISA LAT UNIT TEST(S) FAILED (NC=%0d)", errors, NC);
        $finish;
    end
endmodule
