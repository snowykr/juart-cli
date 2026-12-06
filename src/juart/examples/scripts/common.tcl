# SPDX-License-Identifier: MIT
# Example scripts use Quartus APIs; the vendor tools and IP are installed separately.
namespace eval ::juart_examples {}

proc ::juart_examples::transfer {operation arguments} {
    if {[llength $arguments] != 2} {
        error "Usage: $::argv0 <instance> <filename>"
    }
    lassign $arguments name filename
    if {$name eq ""} { error "Instance name must not be empty" }
    set extension [file extension $filename]
    if {$extension ni {".mif" ".hex"}} {
        error "Filename must end in lowercase .mif or .hex"
    }
    if {$operation eq "write" && ![file isfile $filename]} {
        error "Input file does not exist: $filename"
    }
    set cables [get_hardware_names]
    if {[llength $cables] != 1} { error "Exactly one JTAG cable is required" }
    set cable [lindex $cables 0]
    set devices [get_device_names -hardware_name $cable]
    if {[llength $devices] != 1} { error "Exactly one FPGA device is required" }
    set device [lindex $devices 0]
    set matches {}
    set found {}
    foreach entry [get_editable_mem_instances -hardware_name $cable -device_name $device] {
        lappend found "[lindex $entry 0]: [lindex $entry 5] ([lindex $entry 1] x [lindex $entry 2])"
        if {[llength $entry] >= 6 && [lindex $entry 5] eq $name} {
            lappend matches $entry
        }
    }
    if {[llength $matches] != 1} {
        if {![llength $found]} { set found none }
        error "[llength $matches] instances are named '$name'; exactly one is required.\
            Instances found, as index: name (depth x width): [join $found {, }]"
    }
    set entry [lindex $matches 0]
    set index [lindex $entry 0]
    puts "hardware : $cable"
    puts "device   : $device"
    puts "instance : $entry"
    begin_memory_edit -hardware_name $cable -device_name $device
    set result_code [catch {
        set format [string range $extension 1 end]
        switch -- $operation {
            write {
                update_content_to_memory_from_file -instance_index $index \
                    -mem_file_path $filename -mem_file_type $format
            }
            read {
                save_content_from_memory_to_file -instance_index $index \
                    -mem_file_path $filename -mem_file_type $format
            }
            default { error "Unknown transfer operation: $operation" }
        }
    } result options]
    set cleanup_code [catch {end_memory_edit} cleanup_result cleanup_options]
    if {$result_code} { return -options $options $result }
    if {$cleanup_code} { return -options $cleanup_options $cleanup_result }
}
