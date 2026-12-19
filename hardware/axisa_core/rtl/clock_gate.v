// clock_gate - an integrated clock gate (ICG): gclk pulses only in the
// cycles where `en` was high, so the flip-flops behind it see no clock
// edge (and burn no clock power) while they have nothing to do.
//
// A flip-flop's clock pin switches every cycle whether or not its value
// changes - on the 2026-11-25 sky130 run sequential + clock power was
// 95% of the core's 16.1 mW, and CIM's 2.8k flip-flops (idle in almost
// every program) had added 2.5 mW of it.
//
// The latch holds `en` while clk is high, so a change of `en` after the
// rising edge can never chop or stretch a gclk pulse (a plain AND gate
// would glitch). Gating must never change what the logic computes: the
// users keep their own enables too - the gate only removes edges that
// would have reloaded the same value.
//
// Three builds:
//   AXISA_SKY130_ICG (asic/, tinytapeout/ configs): the sky130 library's
//     own ICG cell, which STA and CTS know how to time;
//   other synthesis (FPGA flows) and Verilator (OpenLane's lint): gclk =
//     clk - FPGAs gate with clock enables, not on the clock net;
//   simulation: the latch + AND model, so every test runs with real
//     gating and a too-narrow enable shows up as a missed update.
`timescale 1ns/1ps

module clock_gate (
    input  wire clk,
    input  wire en,
    output wire gclk
);
`ifdef VERILATOR
    assign gclk = clk;
`elsif AXISA_SKY130_ICG
    (* keep *) sky130_fd_sc_hd__dlclkp_1 icg (.CLK(clk), .GATE(en), .GCLK(gclk));
`elsif SYNTHESIS
    assign gclk = clk;
`else
    reg en_l = 1'b0;
    always @(clk or en) if (!clk) en_l = en;
    assign gclk = clk & en_l;
`endif
endmodule
