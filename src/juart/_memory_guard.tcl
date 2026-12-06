# Runs in the same interpreter as the selected memory script.
namespace eval ::juart_memory_guard {
    variable sourced 0
}

# The guard's own refusals carry this error code, so the report at the end of this
# file can tell them from errors raised by the memory script.
proc ::juart_memory_guard::fail {message} {
    return -code error -errorcode {JUART MEMORY_GUARD} $message
}

# Accept the expected options in any order: exactly those names, each once, with the
# validated values. Returns the canonical argument list for the original command.
proc ::juart_memory_guard::selection {arguments expected message} {
    if {[llength $arguments] != [llength $expected]} {
        ::juart_memory_guard::fail $message
    }
    set seen {}
    foreach {option value} $arguments {
        if {![dict exists $expected $option] || [dict exists $seen $option] ||
                $value ne [dict get $expected $option]} {
            ::juart_memory_guard::fail $message
        }
        dict set seen $option 1
    }
    return $expected
}

# Device-reported text is printed as bounded printable ASCII.
proc ::juart_memory_guard::printable {text} {
    if {[string length $text] > 64} {
        set text "[string range $text 0 63]..."
    }
    return [regsub -all {[^\x20-\x7E]} $text ?]
}

proc ::juart_memory_guard::listing {records} {
    set lines {}
    foreach record [lrange $records 0 31] {
        set name [lindex $record 5]
        if {$name eq ""} {
            set name "(unnamed)"
        }
        lappend lines "  [printable [lindex $record 0]]: [printable $name]\
            ([printable [lindex $record 1]] x [printable [lindex $record 2]])"
    }
    if {[llength $records] > 32} {
        lappend lines "  ... and [expr {[llength $records] - 32}] more"
    }
    return [join $lines \n]
}

proc ::juart_memory_guard::run {} {
    global argc argv argv0
    if {$argc != 5} {
        fail "Usage: memory guard <script> <instance> <filename> <cable> <device>"
    }
    lassign $argv script instance filename expected_cable expected_device
    if {$instance eq "" || [regexp {[\*\?\[\]\\]} $instance]} {
        fail "Memory instance must be an exact nonempty name"
    }
    if {$expected_device ne "" && $expected_device ne "1"} {
        fail "Memory operations require the sole device (device 1)"
    }
    set hardware_names [get_hardware_names]
    if {[llength $hardware_names] != 1} {
        fail "Memory operations require exactly one hardware cable"
    }
    set hardware [lindex $hardware_names 0]
    if {$expected_cable ne "" && $hardware ne $expected_cable} {
        fail "Memory cable does not match the selected UART cable"
    }
    set device_names [get_device_names -hardware_name $hardware]
    if {[llength $device_names] != 1} {
        fail "Memory operations require exactly one device"
    }
    set device [lindex $device_names 0]
    set candidates [get_editable_mem_instances -hardware_name $hardware -device_name $device]
    set matches {}
    foreach candidate $candidates {
        if {[llength $candidate] >= 6 && [lindex $candidate 5] eq $instance} {
            lappend matches $candidate
        }
    }
    if {[llength $matches] != 1} {
        set name [printable $instance]
        if {![llength $candidates]} {
            fail "The design has no editable memory instances; cannot select '$name'"
        }
        if {![llength $matches]} {
            set problem "No editable memory instance is named '$name' (names are case-sensitive)"
        } else {
            set problem "[llength $matches] editable memory instances are named '$name';\
                the name must be unique"
        }
        fail "$problem. Instances found, as index: name (depth x width):\n[listing $candidates]"
    }

    # The memory scripts select element zero; pin their later enumeration calls to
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
        ::juart_memory_guard::selection $args \
            [list -hardware_name $::juart_memory_guard::hardware] \
            "Unexpected memory cable selection"
        return [list $::juart_memory_guard::device]
    }
    proc ::get_editable_mem_instances {args} {
        set selection [::juart_memory_guard::selection $args \
            [list -hardware_name $::juart_memory_guard::hardware \
                -device_name $::juart_memory_guard::device] \
            "Unexpected memory hardware/device selection"]
        set matches {}
        foreach candidate \
                [::juart_memory_guard::original_get_editable_mem_instances {*}$selection] {
            if {[llength $candidate] >= 6 &&
                    [lindex $candidate 5] eq $::juart_memory_guard::instance} {
                lappend matches [list {*}$candidate]
            }
        }
        if {[llength $matches] != 1 ||
                [lindex $matches 0] ne $::juart_memory_guard::record} {
            ::juart_memory_guard::fail "Editable memory instance changed after validation"
        }
        return [list $::juart_memory_guard::record]
    }
    set argc 2
    set argv [list $instance $filename]
    set argv0 $script
    set ::juart_memory_guard::sourced 1
    uplevel #0 [list source $script]
}

# A guard refusal is one short line. An error from the memory script keeps its Tcl
# stack (file and line), without the guard's own frames and bounded in length.
proc ::juart_memory_guard::report {message options} {
    variable sourced
    if {!$sourced || [dict get $options -errorcode] eq {JUART MEMORY_GUARD}} {
        return "juart memory guard: $message"
    }
    set stack [dict get $options -errorinfo]
    set guard_frames [string last "\n    (\"uplevel\" body line 1)" $stack]
    if {$guard_frames >= 0} {
        set stack [string range $stack 0 [expr {$guard_frames - 1}]]
    }
    if {[string length $stack] > 4000} {
        set stack "[string range $stack 0 3999]\n    ... (stack truncated)"
    }
    return "juart memory script error: $stack"
}

if {[catch {::juart_memory_guard::run} message options]} {
    if {[catch {::juart_memory_guard::report $message $options} report]} {
        set report "juart memory guard: $message"
    }
    puts stderr $report
    # Quartus may otherwise report Tcl errors yet exit zero. qexit is its explicit
    # nonzero exit contract; exit also supports the hardware-free tclsh test harness.
    if {[llength [info commands qexit]]} {
        qexit -error
    }
    exit 1
}
