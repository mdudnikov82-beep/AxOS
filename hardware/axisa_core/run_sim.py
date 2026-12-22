#!/usr/bin/env python3
# AxISA simulation suite - the single source of truth for which tests
# exist, run both locally (run_sim.bat is now a thin wrapper around this)
# and in CI (.github/workflows/axisa-sim.yml, ubuntu-latest + apt iverilog).
# It used to live only in run_sim.bat, which no CI job ran - that is how
# QMEASURE taking opcode 10000 silently broke trap_illegal for weeks.
#
# Usage:
#   python run_sim.py            all fast tests (everything except the mesh)
#   python run_sim.py --mesh     ONLY a generated 1023-core 8x8x16 mesh (several minutes)
#   python run_sim.py --long     ONLY the long physics runs (SU(3) CG, about 5 minutes)
#   python run_sim.py --all      fast tests, the long ones, then the mesh
#   python run_sim.py qmeasure   only tests whose name contains "qmeasure"
#
# Finds iverilog/vvp on PATH, falling back to C:\iverilog\bin (the local
# Windows install run_sim.bat always used).

import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

CORE = [
    "rtl/alu.v", "rtl/regbank.v", "rtl/instr_mem.v", "rtl/data_mem.v",
    "rtl/control_unit.v", "rtl/fp_addsub.v", "rtl/fp_addsub2.v", "rtl/fp_mul.v", "rtl/fp_mul2.v", "rtl/reunit_rom.v", "rtl/fp_sqrt.v",
    "rtl/fp_div.v", "rtl/lfsr.v", "rtl/cim.v", "rtl/clock_gate.v", "rtl/lat.v", "rtl/cpu_core.v", "rtl/mmu.v",
]
NOC = ["rtl/shared_mem_backing.v", "rtl/router.v",
       "rtl/noc_core_adapter.v", "rtl/noc_mem_adapter.v"]


def T(name, tb, expect, ok, asm=(), src=CORE, plusargs=(), defines=(), cwd="."):
    return dict(name=name, tb=tb, expect=expect, ok=ok, asm=asm, src=src,
                plusargs=plusargs, defines=defines, cwd=cwd)


def axasm(stem):
    return ["sw/axasm.py", f"sw/{stem}.axasm", f"sw/{stem}.hex"]


FAST_TESTS = [
    T("milestone1", "tb/tb_cpu.v", "ALL AXISA MILESTONE-1 TESTS PASSED",
      "tohost=200, all 4 register banks verified independently",
      asm=[["sw/asm_test1.py", "sw/test1.hex"]]),
    T("milestone2", "tb/tb_cpu2.v", "ALL AXISA MILESTONE-2 TESTS PASSED",
      "tohost=332 - chained BARYON+MESON+GLUON+LOAD/STORE+JAL",
      asm=[["sw/asm_test2.py", "sw/test2.hex"]]),
    T("collider", "tb/tb_run.v", "PASS: tohost matches expected value",
      "tohost=28 - backward-branch loop, BARYON collisions, STORE/LOAD",
      asm=[["sw/axasm.py", "sw/demo_collider.axasm", "sw/collider.hex"]],
      plusargs=["+EXPECT_TOHOST=28"], defines=['INSTR_HEX="sw/collider.hex"']),
    T("noc_link", "tb/tb_noc_link.v", "ALL AXISA NOC LINK TESTS PASSED",
      "router + adapters bus protocol", src=NOC),
    T("noc_single", "tb/tb_noc_single.v", "ALL AXISA NOC SINGLE-CORE TESTS PASSED",
      "tohost=99 - STORE then LOAD round trip through the NoC",
      asm=[axasm("noc_single_test")], src=CORE + NOC),
    T("uart_shell", "tb/tb_uart_shell.v", "ALL AXISA UART SHELL TESTS PASSED",
      '"hi" recognized - prompt+echo+"OK" byte-exact', asm=[axasm("mini_shell")]),
    T("uart_shell_nomatch", "tb/tb_uart_shell_nomatch.v",
      "ALL AXISA UART SHELL NOMATCH TESTS PASSED",
      '"xy" correctly NOT recognized', asm=[axasm("mini_shell")]),
    # Run from tinytapeout/ so the wrapper's INSTR_INIT_FILE("../sw/...")
    # resolves the same way it does under OpenLane (see run_sim.bat history).
    T("tt_um", "../tb/tb_tt_um_axisa_core.v", "ALL AXISA TT_UM WRAPPER TESTS PASSED",
      "3 round trips through the 24-pin tt_um interface",
      asm=[axasm("mini_shell_loop")],
      src=["../" + s for s in CORE] + ["tt_um_axisa_core.v"], cwd="tinytapeout"),
    T("gluon", "tb/tb_gluon.v", "ALL AXISA GLUON TESTS PASSED",
      "v2.0: all 8 gluons, both color round trips, traceless L3/L8, 2 color-rule traps",
      asm=[axasm("gluon_test")]),
    T("hadron_combine", "tb/tb_hadron_combine.v", "ALL AXISA HADRON-COMBINE TESTS PASSED",
      "v2.0: BARYON MAJ/EPS, ANTI + MESON SINGLET, 4 illegal combines",
      asm=[axasm("hadron_combine_test")]),
    T("hadrons", "tb/tb_hadrons.v", "ALL AXISA HADRONS TESTS PASSED",
      "v2.0: QN of 8 baryons (p, n, Delta++, Omega-, Lambda...) + 6 mesons, 7 illegal",
      asm=[axasm("hadrons_test")]),
    T("string", "tb/tb_string.v", "ALL AXISA STRING TESTS PASSED",
      "v2.0: STRING results + per-instruction cycle counts, string breaking, illegal N",
      asm=[axasm("string_test")]),
    T("trap_irq_string_0", "tb/tb_trap_irq_string.v", "ALL AXISA TRAP-IRQ-STRING TESTS PASSED",
      "IRQ on STRING's first cycle deferred until it commits, EPC=0x28",
      asm=[axasm("trap_irq_string")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_string_1", "tb/tb_trap_irq_string.v", "ALL AXISA TRAP-IRQ-STRING TESTS PASSED",
      "IRQ on STRING's mid-stall deferred until it commits, EPC=0x28",
      asm=[axasm("trap_irq_string")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_string_2", "tb/tb_trap_irq_string.v", "ALL AXISA TRAP-IRQ-STRING TESTS PASSED",
      "IRQ on STRING's terminal cycle deferred until it commits, EPC=0x28",
      asm=[axasm("trap_irq_string")], plusargs=["+IRQ_PHASE=2"]),
    T("su3mul", "tb/tb_su3mul.v", "ALL AXISA SU3MUL TESTS PASSED",
      "v2.0: bit-exact U*psi for real SU(3) matrices, chained + in place, 4 traps, 79 cycles",
      asm=[axasm("su3mul_test")]),
    T("trap_irq_su3mul_0", "tb/tb_trap_irq_su3mul.v", "ALL AXISA TRAP-IRQ-SU3MUL TESTS PASSED",
      "IRQ on SU3MUL's first cycle deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_su3mul")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_su3mul_1", "tb/tb_trap_irq_su3mul.v", "ALL AXISA TRAP-IRQ-SU3MUL TESTS PASSED",
      "IRQ on SU3MUL's mid-sequence deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_su3mul")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_su3mul_2", "tb/tb_trap_irq_su3mul.v", "ALL AXISA TRAP-IRQ-SU3MUL TESTS PASSED",
      "IRQ on SU3MUL's terminal write-back cycle deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_su3mul")], plusargs=["+IRQ_PHASE=2"]),
    T("plaq", "tb/tb_plaq.v", "ALL AXISA PLAQ TESTS PASSED",
      "v2.2: bit-exact lattice plaquettes - cold/hot/gauge-transformed/warm, 3 traps, 534 cycles",
      asm=[axasm("plaq_test")]),
    T("trap_irq_plaq_0", "tb/tb_trap_irq_plaq.v", "ALL AXISA TRAP-IRQ-PLAQ TESTS PASSED",
      "IRQ on PLAQ's first cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_plaq")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_plaq_1", "tb/tb_trap_irq_plaq.v", "ALL AXISA TRAP-IRQ-PLAQ TESTS PASSED",
      "IRQ on PLAQ's mid-sequence deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_plaq")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_plaq_2", "tb/tb_trap_irq_plaq.v", "ALL AXISA TRAP-IRQ-PLAQ TESTS PASSED",
      "IRQ on PLAQ's terminal write cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_plaq")], plusargs=["+IRQ_PHASE=2"]),
    T("linkmul", "tb/tb_linkmul.v", "ALL AXISA LINKMUL TESTS PASSED",
      "v2.3: C = A' B' bit-exact - all daggers, in place on either side, 4 traps, cycles",
      asm=[axasm("linkmul_test")]),
    T("trap_irq_linkmul_0", "tb/tb_trap_irq_linkmul.v", "ALL AXISA TRAP-IRQ-LINKMUL TESTS PASSED",
      "IRQ on LINKMUL's first cycle deferred until C is written, EPC=0x28",
      asm=[axasm("trap_irq_linkmul")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_linkmul_1", "tb/tb_trap_irq_linkmul.v", "ALL AXISA TRAP-IRQ-LINKMUL TESTS PASSED",
      "IRQ on LINKMUL's mid-sequence deferred until C is written, EPC=0x28",
      asm=[axasm("trap_irq_linkmul")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_linkmul_2", "tb/tb_trap_irq_linkmul.v", "ALL AXISA TRAP-IRQ-LINKMUL TESTS PASSED",
      "IRQ on LINKMUL's last result write deferred until C is written, EPC=0x28",
      asm=[axasm("trap_irq_linkmul")], plusargs=["+IRQ_PHASE=2"]),
    T("reunit", "tb/tb_reunit.v", "ALL AXISA REUNIT TESTS PASSED",
      "v2.3: matrices back onto SU(3) bit-exact (microcode model), drift after 30 LINKMULs, 3 traps",
      asm=[axasm("reunit_test")]),
    T("trap_irq_reunit_0", "tb/tb_trap_irq_reunit.v", "ALL AXISA TRAP-IRQ-REUNIT TESTS PASSED",
      "IRQ on REUNIT's first cycle deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_reunit")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_reunit_1", "tb/tb_trap_irq_reunit.v", "ALL AXISA TRAP-IRQ-REUNIT TESTS PASSED",
      "IRQ on REUNIT's square root deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_reunit")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_reunit_2", "tb/tb_trap_irq_reunit.v", "ALL AXISA TRAP-IRQ-REUNIT TESTS PASSED",
      "IRQ on REUNIT's last write deferred until it finishes, EPC=0x28",
      asm=[axasm("trap_irq_reunit")], plusargs=["+IRQ_PHASE=2"]),
    T("sweep", "tb/tb_sweep.v", "ALL AXISA SWEEP TESTS PASSED",
      "v2.3: one instruction, a whole lattice - bit-exact <P> of 4x4/2x2/1x1, 3 traps, cycles",
      asm=[axasm("sweep_test")]),
    T("trap_irq_sweep_0", "tb/tb_trap_irq_sweep.v", "ALL AXISA TRAP-IRQ-SWEEP TESTS PASSED",
      "IRQ on SWEEP's first cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_sweep")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_sweep_1", "tb/tb_trap_irq_sweep.v", "ALL AXISA TRAP-IRQ-SWEEP TESTS PASSED",
      "IRQ on SWEEP's move to the next site deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_sweep")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_sweep_2", "tb/tb_trap_irq_sweep.v", "ALL AXISA TRAP-IRQ-SWEEP TESTS PASSED",
      "IRQ on SWEEP's terminal write deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_sweep")], plusargs=["+IRQ_PHASE=2"]),
    T("hop", "tb/tb_hop.v", "ALL AXISA HOP TESTS PASSED",
      "v2.3: 2x2 torus of cores - words in 4 directions, back-pressure, SU(3) link halo + LINKMUL",
      asm=[axasm("hop_test_c0"), axasm("hop_test_c1"), axasm("hop_test_c2"), axasm("hop_test_c3")]),
    T("metro", "tb/tb_metro.v", "ALL AXISA METRO TESTS PASSED",
      "v2.2: Metropolis step - bit-exact Boltzmann weights, accept rates, cycle counts",
      asm=[axasm("metro_test")]),
    T("metro_chain", "tb/tb_metro_chain.v", "ALL AXISA METRO-CHAIN TESTS PASSED",
      "v2.2: a Metropolis chain at beta=6 samples Boltzmann's distribution over 8 links",
      asm=[axasm("metro_chain")]),
    T("trap_irq_metro_0", "tb/tb_trap_irq_metro.v", "ALL AXISA TRAP-IRQ-METRO TESTS PASSED",
      "IRQ on METRO's first cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_metro")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_metro_1", "tb/tb_trap_irq_metro.v", "ALL AXISA TRAP-IRQ-METRO TESTS PASSED",
      "IRQ on METRO's polynomial deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_metro")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_metro_2", "tb/tb_trap_irq_metro.v", "ALL AXISA TRAP-IRQ-METRO TESTS PASSED",
      "IRQ on METRO's terminal write cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_metro")], plusargs=["+IRQ_PHASE=2"]),
    T("mte", "tb/tb_mte.v", "ALL AXISA MTE TESTS PASSED",
      "v2.1: memory tagging - overflow + use-after-free caught, LDG, UART untagged, 8 traps",
      asm=[axasm("mte_test")]),
    T("mte_mmu", "tb/tb_mte_mmu.v", "ALL AXISA MTE-MMU TESTS PASSED",
      "v2.1: tag check uses the translated PHYSICAL granule in user mode",
      asm=[axasm("mte_mmu_test")]),
    T("jalr", "tb/tb_jalr.v", "ALL AXISA JALR TESTS PASSED",
      "v2.1: JALR - one function returns to 2 call sites, call through a pointer",
      asm=[axasm("jalr_test")]),
    T("hmalloc", "tb/tb_hmalloc.v", "ALL AXISA HMALLOC TESTS PASSED",
      "v2.1: hardened malloc on MTE - overflow/UAF/double free caught, heap invariants",
      asm=[axasm("hmalloc_test")]),
    T("regge", "tb/tb_regge.v", "ALL AXISA REGGE TESTS PASSED",
      "v2.1: Regge trajectories - real hadron spins/masses bit-exact, NaN, timing",
      asm=[axasm("regge_test")]),
    T("trap_irq_regge_0", "tb/tb_trap_irq_regge.v", "ALL AXISA TRAP-IRQ-REGGE TESTS PASSED",
      "IRQ on REGGE's first cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_regge")], plusargs=["+IRQ_PHASE=0"]),
    T("trap_irq_regge_1", "tb/tb_trap_irq_regge.v", "ALL AXISA TRAP-IRQ-REGGE TESTS PASSED",
      "IRQ on REGGE's mid-sqrt deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_regge")], plusargs=["+IRQ_PHASE=1"]),
    T("trap_irq_regge_2", "tb/tb_trap_irq_regge.v", "ALL AXISA TRAP-IRQ-REGGE TESTS PASSED",
      "IRQ on REGGE's terminal cycle deferred until it writes, EPC=0x28",
      asm=[axasm("trap_irq_regge")], plusargs=["+IRQ_PHASE=2"]),
    # The ASIC wrapper at RTL level: program loaded through the instr_mem
    # load port, 128-word memories - the same testbench later runs on
    # OpenLane's gate-level netlist (openlane-axisa-synth.yml).
    T("asic_top", "tb_gatelevel_power.v", "ALL AXISA GATE-LEVEL POWER TESTS PASSED",
      "ASIC wrapper (RTL): test1.hex loaded via the load port, 128-word memories",
      asm=[["sw/asm_test1.py", "sw/test1.hex"]],
      src=["../" + f for f in CORE] + ["cpu_core_top.v"], cwd="asic"),
    T("trap_illegal", "tb/tb_trap_illegal.v", "ALL AXISA TRAP-ILLEGAL TESTS PASSED",
      "tohost=88, CAUSE/EPC captured, R/G/B/N survived", asm=[axasm("trap_illegal")]),
    T("trap_syscall", "tb/tb_trap_syscall.v", "ALL AXISA TRAP-SYSCALL TESTS PASSED",
      "tohost=110, SYSCALL cause=1, PRIV_VIOLATION cause=3", asm=[axasm("trap_syscall")]),
    T("trap_irq", "tb/tb_trap_irq.v", "ALL AXISA TRAP-IRQ TESTS PASSED",
      "tohost=42, IRQ preempted a spin loop", asm=[axasm("trap_irq")]),
    T("trap_irq_squash", "tb/tb_trap_irq_squash.v", "ALL AXISA TRAP-IRQ-SQUASH TESTS PASSED",
      "IRQ on a post-branch squash cycle - EPC=0x28", asm=[axasm("trap_irq")]),
    T("trap_irq_stall", "tb/tb_trap_irq_stall.v", "ALL AXISA TRAP-IRQ-STALL TESTS PASSED",
      "IRQ mid-mem_stall deferred until the STORE completed", asm=[axasm("trap_irq_stall")]),
    T("qcnot", "tb/tb_qcnot.v", "ALL AXISA QCNOT TESTS PASSED",
      "amp1<->amp3 swap byte-exact", asm=[axasm("qcnot_test")]),
    T("qhad_cplx", "tb/tb_qhad_cplx.v", "ALL AXISA QHAD-CPLX TESTS PASSED",
      "v2.2: QHAD on complex amplitudes bit-exact; the next instruction sees all 4 writes",
      asm=[axasm("qhad_cplx_test")]),
    T("qhad", "tb/tb_qhad.v", "ALL AXISA QHAD TESTS PASSED",
      "Hadamard on |00>: both amplitudes = 1/sqrt(2)", asm=[axasm("qhad_test")]),
    T("trap_irq_qhad", "tb/tb_trap_irq_qhad.v", "ALL AXISA TRAP-IRQ-QHAD TESTS PASSED",
      "IRQ on QHAD's terminal cycle deferred, EPC=0x28", asm=[axasm("trap_irq_qhad")]),
    T("qmeasure_p1", "tb/tb_qmeasure_p1.v", "ALL AXISA QMEASURE P1 TESTS PASSED",
      "P0=1.0: outcome forced 0", asm=[axasm("qmeasure_test_p1")]),
    T("qmeasure_p0", "tb/tb_qmeasure_p0.v", "ALL AXISA QMEASURE P0 TESTS PASSED",
      "P0=0.0: outcome forced 1", asm=[axasm("qmeasure_test_p0")]),
    T("qmeasure_5050", "tb/tb_qmeasure_5050.v", "ALL AXISA QMEASURE 5050 TESTS PASSED",
      "real 50/50 branch: invariants hold", asm=[axasm("qmeasure_test_5050")]),
    T("trap_irq_qmeasure", "tb/tb_trap_irq_qmeasure.v",
      "ALL AXISA TRAP-IRQ-QMEASURE TESTS PASSED",
      "IRQ on QMEASURE's terminal cycle deferred, EPC=0x28", asm=[axasm("trap_irq_qmeasure")]),
    T("mmu", "tb/tb_mmu.v", "ALL AXISA MMU TESTS PASSED",
      "tohost=342, translated STORE/LOAD + recoverable page fault", asm=[axasm("mmu_test")]),
    T("cim_fuzz", "tb/tb_cim_fuzz.v", "ALL AXISA CIM FUZZ TESTS PASSED",
      "rtl/cim.v vs a behavioral model, 20000 random ops incl. signed-overflow compares",
      src=["rtl/cim.v", "rtl/clock_gate.v"]),
    T("cim_0", "tb/tb_cim.v", "ALL AXISA CIM TESTS PASSED",
      "v2.4: compute-in-memory - all 8 ops on 64 words, ILLEGAL index, IRQ in SUM cycle 0",
      asm=[axasm("cim_test")], plusargs=("+IRQ_PHASE=0",)),
    T("cim_1", "tb/tb_cim.v", "ALL AXISA CIM TESTS PASSED",
      "v2.4: compute-in-memory - all 8 ops on 64 words, ILLEGAL index, IRQ in SUM cycle 1",
      asm=[axasm("cim_test")], plusargs=("+IRQ_PHASE=1",)),
    T("cim_2", "tb/tb_cim.v", "ALL AXISA CIM TESTS PASSED",
      "v2.4: compute-in-memory - all 8 ops on 64 words, ILLEGAL index, IRQ in SUM cycle 2",
      asm=[axasm("cim_test")], plusargs=("+IRQ_PHASE=2",)),
] + [
    # v2.5: the CIM block as an 8x8 lattice - Jacobi solve of a particle's
    # propagator (tools/gen_cim_prop.py), 128 values bit for bit, IRQ in NBR/MULS
    T(f"cim_prop_{op}_{ph}", "tb/tb_cim_prop.v", "ALL AXISA CIM PROPAGATOR TESTS PASSED",
      f"v2.5: lattice propagator in CIM, m^2 = 1/4 and 1, IRQ in {op} cycle {ph}",
      asm=[axasm("cim_prop_test")], plusargs=(f"+IRQ_OP={8 if op == 'nbr' else 9}", f"+IRQ_PHASE={ph}"))
    for op, ph in (("nbr", 0), ("nbr", 4), ("nbr", 8), ("muls", 0), ("muls", 7), ("muls", 15))
]
# v2.6 LAT - quarks on the lattice (tools/gen_lat_unit.py, gen_lat_test.py,
# gen_lat_cg.py): staggered fermions with SU(N) links, N = 2, 3 (QCD) and 4
LAT_UNIT_SRC = ["rtl/lat.v", "rtl/fp_mul2.v", "rtl/fp_addsub2.v", "rtl/fp_div.v"]
FAST_TESTS += [
    T(f"lat_unit_N{n}", "tb/tb_lat_unit.v", "ALL AXISA LAT UNIT TESTS PASSED",
      f"v2.6: rtl/lat.v alone, SU({n}) - 63 DSLASH/AXPY/DOT/DIV ops + ILLEGAL checks, every word and cycle",
      asm=[["tools/gen_lat_unit.py"]], src=LAT_UNIT_SRC, defines=(f"LAT_NC={n}",))
    for n in (2, 3, 4)
] + [
    T(f"lat_N{n}", "tb/tb_lat.v", "ALL AXISA LAT TESTS PASSED",
      f"v2.6: every LAT op through the core, SU({n}) - bit-exact memory, cycles, 3 ILLEGAL + 1 PRIV trap",
      asm=[["tools/gen_lat_test.py"], axasm("lat_test")], defines=(f"LAT_NC={n}",))
    for n in (2, 3, 4)
] + [
    T(f"trap_irq_lat_{ph}", "tb/tb_trap_irq_lat.v", "ALL AXISA TRAP-IRQ-LAT TESTS PASSED",
      f"IRQ on LAT.DSLASH's {where} deferred until the field is written, EPC=0x2C",
      asm=[["tools/gen_lat_test.py"], axasm("trap_irq_lat")], plusargs=(f"+IRQ_PHASE={ph}",))
    for ph, where in ((0, "decode cycle"), (1, "middle row"), (2, "terminal cycle"))
] + [
    T(f"lat_cg_N{n}", "tb/tb_lat_cg.v", "ALL AXISA LAT CG TESTS PASSED",
      f"v2.6: quark propagator by CG + pion correlator, SU({n}) {l}x{l} - U, gauge-transformed U, free; every word",
      asm=[["tools/gen_lat_cg.py"], axasm(f"lat_cg_N{n}")], defines=(f"LAT_NC={n}", f'INSTR_HEX="sw/lat_cg_N{n}.hex"'))
    for n, l in ((2, 4), (4, 2))
]
# SU(3) on 4x4 - QCD itself - is ~1.1M cycles (about 5 minutes): python run_sim.py --long
LONG_TESTS = [
    T("lat_cg_N3", "tb/tb_lat_cg.v", "ALL AXISA LAT CG TESTS PASSED",
      "v2.6: quark propagator by CG + pion correlator, SU(3) 4x4 - U, gauge-transformed U, free; SWEEP <P>",
      asm=[["tools/gen_lat_cg.py"], axasm("lat_cg_N3")], defines=("LAT_NC=3", 'INSTR_HEX="sw/lat_cg_N3.hex"')),
]
# The same core with PREDECODE=0 (registered fetch, decode in the execute
# cycle - the form FPGA builds use, see fpga/). With PREDECODE=1 the
# default, nothing else would run that form. Picked to cover branches,
# the squash bubble, stalls, IRQs on squash and stall cycles, a sequencer
# and the MMU; on 2026-11-24 a per-cycle trace of all 64 tests was also
# identical between the two forms.
FAST_TESTS += [dict(t, name=t["name"] + "_predecode0", defines=(*t["defines"], "AXISA_PREDECODE0"))
               for t in FAST_TESTS if t["name"] in
               ("milestone2", "su3mul", "trap_irq_squash", "trap_irq_stall", "trap_irq_su3mul_1", "mmu")]

# CI-sized mesh, generated fresh into a temp dir. The committed
# rtl/soc_top.v is the 22x11x19 (4597-core) scale record, which no longer
# fits a GitHub runner's RAM since the core grew (FPU, QHAD/QCNOT,
# fp_div/fp_sqrt/QMEASURE) - the runner gets shut down mid-compile. Use
# .github/workflows/axisa-mesh.yml for big-mesh experiments instead.
MESH_DIMS = ("8", "8", "16")  # 1023 cores + 1 memory node
MESH_DIR = os.path.join(tempfile.gettempdir(), "axisa_mesh_%sx%sx%s" % MESH_DIMS)
MESH_SOC = os.path.join(MESH_DIR, "soc_top.v")
MESH_TB = os.path.join(MESH_DIR, "tb_soc.v")

MESH_TESTS = [
    T("mesh_1023", MESH_TB, "PASS: cross-core communication verified",
      "c0=127, c1=77, c2-c1022=200 - 1023 cores, real X+Y+Z routing",
      asm=[axasm("shared_producer"), axasm("shared_consumer"),
           ["sw/asm_test1.py", "sw/test1.hex"],
           ["tools/gen_soc_top.py", *MESH_DIMS, MESH_SOC],
           ["tools/gen_tb_soc.py", *MESH_DIMS, MESH_TB]],
      src=CORE + NOC + [MESH_SOC]),
]


def find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    win = os.path.join(r"C:\iverilog\bin", name + ".exe")
    if os.path.exists(win):
        return win
    sys.exit(f"ERROR: {name} not found on PATH or in C:\\iverilog\\bin")


def check_illegal_opcode_is_free():
    # trap_illegal.axasm needs a genuinely reserved opcode, but every new
    # instruction claims the lowest free one - exactly the one this test
    # tends to use (happened with QCNOT, then QMEASURE). Fail loudly here
    # instead of with an opaque "core never halted".
    cu = open(os.path.join(HERE, "rtl/control_unit.v"), encoding="utf-8").read()
    used = {int(b, 2): n for n, b in re.findall(r"localparam\s+(OP_\w+)\s*=\s*5'b([01]{5})", cu)}
    asm = open(os.path.join(HERE, "sw/trap_illegal.axasm"), encoding="utf-8").read()
    words = re.findall(r"^\s*\.word\s+(0x[0-9a-fA-F]+)", asm, re.M)
    if len(used) < 10 or len(words) != 1:
        sys.exit("ERROR: opcode guard could not parse control_unit.v / trap_illegal.axasm")
    op = int(words[0], 16) >> 27
    if op in used:
        free = sorted(set(range(32)) - set(used))
        sys.exit(f"ERROR: trap_illegal.axasm's .word {words[0]} has opcode {op:05b}, "
                 f"which is now {used[op]} in control_unit.v - pick a free one "
                 f"(free: {', '.join(f'{f:05b}' for f in free)})")
    print(f"opcode guard: trap_illegal uses {op:05b}, not claimed by any OP_* - OK")


def run_test(t, iverilog, vvp, outdir):
    cwd = os.path.join(HERE, t["cwd"])
    for a in t["asm"]:
        r = subprocess.run([sys.executable, *a], cwd=HERE, capture_output=True, text=True)
        if r.returncode != 0:
            return False, f"assembler failed: {' '.join(a)}\n{r.stdout}{r.stderr}"
    out = os.path.join(outdir, f"out_{t['name']}.vvp")
    cmd = [iverilog, "-o", out, *[f"-D{d}" for d in t["defines"]], *t["src"], t["tb"]]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"iverilog failed:\n{r.stdout}{r.stderr}"
    r = subprocess.run([vvp, out, *t["plusargs"]], cwd=cwd, capture_output=True, text=True)
    if t["expect"] not in r.stdout:
        return False, r.stdout + r.stderr
    return True, ""


def main():
    args = sys.argv[1:]
    if "--mesh" in args:
        tests = MESH_TESTS
    elif "--long" in args:
        tests = LONG_TESTS
    elif "--all" in args:
        tests = FAST_TESTS + LONG_TESTS + MESH_TESTS
    else:
        tests = FAST_TESTS
    filters = [a for a in args if not a.startswith("--")]
    if filters:
        tests = [t for t in tests if any(f in t["name"] for f in filters)]
        tests += [t for t in LONG_TESTS if t["name"] in filters and t not in tests]   # named exactly
        if not tests:
            sys.exit(f"ERROR: no test matches {filters}")

    iverilog, vvp = find_tool("iverilog"), find_tool("vvp")
    check_illegal_opcode_is_free()
    if any(t in MESH_TESTS for t in tests):
        os.makedirs(MESH_DIR, exist_ok=True)
    outdir = HERE  # out_*.vvp are gitignored, same place run_sim.bat put them

    failed = []
    for t in tests:
        print(f"===== {t['name']} =====", flush=True)
        ok, log = run_test(t, iverilog, vvp, outdir)
        if ok:
            print(f"  OK ({t['ok']})", flush=True)
        else:
            print(f"  FAILED: {t['name']}\n{log}", flush=True)
            failed.append(t["name"])

    print()
    if failed:
        print(f"===== {len(failed)} SIMULATION(S) FAILED: {', '.join(failed)} =====")
        sys.exit(1)
    print(f"===== ALL {len(tests)} SIMULATIONS PASSED =====")


if __name__ == "__main__":
    main()
