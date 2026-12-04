# SPDX-License-Identifier: MIT
# Run with: quartus_sh -t build.tcl echo|echo_memory
# Creates projects locally; never programs a device.
if {$argc != 1 || [lindex $argv 0] ni {echo echo_memory}} {
    error "Usage: quartus_sh -t build.tcl <echo|echo_memory>"
}
set design [lindex $argv 0]
set root [file dirname [file normalize [info script]]]
set output [file join $root build $design]
package require ::quartus::project
package require ::quartus::flow
file mkdir $output
cd $output
project_new $design -overwrite
set result_code [catch {
    set_global_assignment -name FAMILY "Cyclone V"
    set_global_assignment -name DEVICE 5CEBA4F23C7
    set_global_assignment -name TOP_LEVEL_ENTITY juart_echo
    set_global_assignment -name PROJECT_OUTPUT_DIRECTORY output_files
    set_global_assignment -name NUM_PARALLEL_PROCESSORS 4
    set_global_assignment -name RESERVE_ALL_UNUSED_PINS "AS INPUT TRI-STATED"
    foreach source {juart.sv JTAG.sv FIFO.sv d7seg.sv} {
        set_global_assignment -name SYSTEMVERILOG_FILE [file join $root common $source]
    }
    if {$design eq "echo_memory"} {
        set_global_assignment -name SYSTEMVERILOG_FILE [file join $root common ram.sv]
        file copy -force [file join $root echo_memory DMEM.mif] [file join $output DMEM.mif]
        set_global_assignment -name MIF_FILE DMEM.mif
    }
    set_global_assignment -name SYSTEMVERILOG_FILE [file join $root $design juart_echo.sv]
    set_global_assignment -name SDC_FILE [file join $root clock.sdc]
    # DE0-CV board pins for exactly the ports used by these examples.
    foreach {port pin} {
        clock M9 KEY[0] U7 KEY[1] W9
        SW[0] U13 SW[1] V13 SW[2] T13 SW[3] T12 SW[4] AA15
        SW[5] AB15 SW[6] AA14 SW[7] AA13 SW[8] AB13 SW[9] AB12
        LEDR[0] AA2 LEDR[1] AA1 LEDR[2] W2 LEDR[3] Y3 LEDR[4] N2
        LEDR[5] N1 LEDR[6] U2 LEDR[7] U1 LEDR[8] L2 LEDR[9] L1
        HEX0[0] U21 HEX0[1] V21 HEX0[2] W22 HEX0[3] W21
        HEX0[4] Y22 HEX0[5] Y21 HEX0[6] AA22
        HEX1[0] AA20 HEX1[1] AB20 HEX1[2] AA19 HEX1[3] AA18
        HEX1[4] AB18 HEX1[5] AA17 HEX1[6] U22
    } {
        set_location_assignment PIN_$pin -to $port
        set_instance_assignment -name IO_STANDARD "3.3-V LVTTL" -to $port
    }
    export_assignments
    execute_flow -compile
} result options]
project_close
if {$result_code} {
    puts stderr "Example build failed: $result"
    qexit -error
}
puts "Built [file join $output output_files ${design}.sof]"
