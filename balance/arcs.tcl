read_liberty $env(LIB)
read_verilog $env(NETLIST)
link_design $env(TOP)
set_cmd_units -time ns
create_clock -period 10 [get_ports clk]
read_spef $env(PARASITICS)
set_input_transition 0.1 [get_ports clk]
set_propagated_clock [all_clocks]
report_checks -path_delay min_max -digits 6 > critical.rpt
set f [open arcs.tsv w]
foreach pin [get_pins -of_objects [get_cells *]] {
    foreach e [get_timing_edges -from $pin] {
        set hdr [list [get_property $pin full_name] [get_property [$e to_pin] full_name] [$e role]]
        foreach a [$e timing_arcs] {
            puts $f [join [concat $hdr [list [$a from_edge] [$a to_edge] [sta::timing_arc_disabled $e $a]] [$e arc_delays $a]] "\t"]
        }
    }
}
close $f
set f [open library.tsv w]
foreach inst [get_cells *] {
    set name [get_property $inst full_name]
    foreach arcset [[$inst liberty_cell] timing_arc_sets] {
        if {[$arcset role] ni {combinational {Reg Clk to Q} setup hold}} { continue }
        set src [get_property [$arcset from] name]
        set dst [get_property [$arcset to] name]
        foreach a [$arcset timing_arcs] {
            puts $f [join [list $name/$src $name/$dst [$arcset role] [$a from_edge] [$a to_edge]] "\t"]
        }
    }
}
close $f
