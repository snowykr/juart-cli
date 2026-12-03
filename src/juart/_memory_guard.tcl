# Runs in the same interpreter as the unmodified, externally installed teacher script.
namespace eval ::juart_memory_guard {}

proc ::juart_memory_guard::run {} {
    global argc argv argv0
    if {$argc != 5} {
        error "Usage: memory guard <teacher-script> <instance> <filename> <cable> <device>"
    }
    lassign $argv script instance filename expected_cable expected_device
    if {$instance eq "" || [regexp {[\*\?\[\]\\]} $instance]} {
        error "Memory instance must be an exact nonempty name"
    }
    if {$expected_device ne "" && $expected_device ne "1"} {
        error "Memory operations require the sole device (device 1)"
    }
    set hardware_names [get_hardware_names]
    if {[llength $hardware_names] != 1} {
        error "Memory operations require exactly one hardware cable"
    }
    set hardware [lindex $hardware_names 0]
    if {$expected_cable ne "" && $hardware ne $expected_cable} {
        error "Memory cable does not match the selected UART cable"
    }
    set device_names [get_device_names -hardware_name $hardware]
    if {[llength $device_names] != 1} {
        error "Memory operations require exactly one device"
    }
    set device [lindex $device_names 0]
    set matches {}
    foreach candidate [get_editable_mem_instances -hardware_name $hardware -device_name $device] {
        if {[llength $candidate] >= 6 && [lindex $candidate 5] eq $instance} {
            lappend matches $candidate
        }
    }
    if {[llength $matches] != 1} {
        error "Memory operation requires exactly one exact named editable instance"
    }

    # The teacher scripts select element zero; pin their later enumeration calls to
    # our validated names so a rescan cannot silently redirect an operation.
    set ::juart_memory_guard::hardware $hardware
    set ::juart_memory_guard::device $device
    set ::juart_memory_guard::instance $instance
    set ::juart_memory_guard::record [list {*}[lindex $matches 0]]
    rename ::get_editable_mem_instances ::juart_memory_guard::original_get_editable_mem_instances
    rename ::get_hardware_names ::juart_memory_guard::original_get_hardware_names
    rename ::get_device_names ::juart_memory_guard::original_get_device_names
    proc ::get_hardware_names {} {
        return [list $::juart_memory_guard::hardware]
    }
    proc ::get_device_names {args} {
        if {$args ne [list -hardware_name $::juart_memory_guard::hardware]} {
            error "Unexpected memory cable selection"
        }
        return [list $::juart_memory_guard::device]
    }
    proc ::get_editable_mem_instances {args} {
        if {$args ne [list -hardware_name $::juart_memory_guard::hardware \
                -device_name $::juart_memory_guard::device]} {
            error "Unexpected memory hardware/device selection"
        }
        set matches {}
        foreach candidate [::juart_memory_guard::original_get_editable_mem_instances {*}$args] {
            if {[llength $candidate] >= 6 &&
                    [lindex $candidate 5] eq $::juart_memory_guard::instance} {
                lappend matches [list {*}$candidate]
            }
        }
        if {[llength $matches] != 1 ||
                [lindex $matches 0] ne $::juart_memory_guard::record} {
            error "Editable memory instance changed after validation"
        }
        return [list $::juart_memory_guard::record]
    }
    set argc 2
    set argv [list $instance $filename]
    set argv0 $script
    uplevel #0 [list source $script]
}

if {[catch {::juart_memory_guard::run} message options]} {
    puts stderr "juart memory guard: $message"
    # Quartus may otherwise report Tcl errors yet exit zero. qexit is its explicit
    # nonzero exit contract; exit also supports the hardware-free tclsh test harness.
    if {[llength [info commands qexit]]} {
        qexit -error
    }
    exit 1
}
