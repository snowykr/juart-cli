"""Exercise the shipped Tcl resources without installing Quartus or opening hardware."""

import shutil
import subprocess
from pathlib import Path

import pytest

from juart import memory

EXAMPLES = Path(memory.__file__).parent / "examples"


@pytest.fixture
def tclsh():
    executable = shutil.which("tclsh")
    if executable is None:
        pytest.skip("tclsh unavailable")
    return executable


@pytest.mark.parametrize("script,marker", [("memset.tcl", "WRITE"), ("memget.tcl", "READ")])
@pytest.mark.parametrize("suffix", [".mif", ".hex"])
@pytest.mark.parametrize(
    "case", ["ok", "cables", "devices", "missing", "duplicate", "transfer_error", "close_error"]
)
def test_bundled_script_guarded_transfer(tclsh, tmp_path, script, marker, suffix, case):
    data = tmp_path / ("input with spaces" + suffix)
    data.write_bytes(b"example data")
    harness = tmp_path / "script_harness.tcl"
    harness.write_text(
        """
set case [lindex $argv 0]
set script [lindex $argv 1]
set filename [lindex $argv 2]
set guard [lindex $argv 3]
proc get_hardware_names {} {
    if {$::case eq "cables"} { return {{Cable A} {Cable B}} }
    return {{Cable A}}
}
proc get_device_names {args} {
    if {$args ne {-hardware_name {Cable A}}} {error "wrong cable"}
    if {$::case eq "devices"} { return {{Device A} {Device B}} }
    return {{Device A}}
}
proc get_editable_mem_instances {args} {
    if {$args ne {-hardware_name {Cable A} -device_name {Device A}}} {
        error "wrong target"
    }
    if {$::case eq "missing"} { return {{0 256 32 RW RAM OTHER}} }
    if {$::case eq "duplicate"} {
        return {{0 256 32 RW RAM DMEM} {1 256 32 RW RAM DMEM}}
    }
    return {{0 256 32 RW RAM DMEM}}
}
proc begin_memory_edit {args} { puts BEGIN }
proc end_memory_edit {} {
    puts END
    if {$::case eq "close_error"} {error "close failed"}
}
proc transfer {kind args} {
    if {$args ne [list -instance_index 0 -mem_file_path $::filename \
            -mem_file_type [string range [file extension $::filename] 1 end]]} {
        error "wrong transfer arguments"
    }
    puts $kind
    if {$::case eq "transfer_error"} {error "transfer failed"}
}
proc update_content_to_memory_from_file {args} {transfer WRITE {*}$args}
proc save_content_from_memory_to_file {args} {transfer READ {*}$args}
proc qexit {args} {exit 7}
set argc 5
set argv [list $script DMEM $filename {Cable A} 1]
source $guard
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            tclsh,
            str(harness),
            case,
            str(EXAMPLES / "scripts" / script),
            str(data),
            str(memory._GUARD),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    lines = result.stdout.splitlines()
    if case in {"ok", "cables"}:
        # With several cables the guard selects the session's cable and pins it, so the
        # script's own one-cable check sees exactly that cable.
        assert result.returncode == 0, result.stderr
        assert lines[-3:] == ["BEGIN", marker, "END"]
        assert "hardware : Cable A" in lines
    else:
        assert result.returncode == 7, result.stderr
        if case in {"transfer_error", "close_error"}:
            assert lines[-3:] == ["BEGIN", marker, "END"]
            assert (
                "transfer failed" if case == "transfer_error" else "close failed"
            ) in result.stderr
        else:
            assert "BEGIN" not in lines and marker not in lines
    assert data.read_bytes() == b"example data"


@pytest.mark.parametrize(
    "script,case",
    [
        (script, case)
        for script in ("memset.tcl", "memget.tcl")
        for case in ("argc", "extension", "empty")
    ]
    + [("memset.tcl", "missing_input")],
)
def test_bundled_script_rejects_invalid_input(tclsh, tmp_path, script, case):
    harness = tmp_path / "invalid.tcl"
    harness.write_text(
        """
set script [lindex $argv 0]
set case [lindex $argv 1]
set filename [lindex $argv 2]
proc get_hardware_names {} {error "UNEXPECTED_HARDWARE_ACCESS"}
set argv [list DMEM $filename]
if {$case eq "argc"} {set argv {DMEM}}
if {$case eq "extension"} {set argv {DMEM invalid.MIF}}
if {$case eq "empty"} {set argv [list {} $filename]}
set argv0 $script
if {[catch {source $script} message]} {puts stderr $message; exit 7}
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            tclsh,
            str(harness),
            str(EXAMPLES / "scripts" / script),
            case,
            str(tmp_path / "absent.mif"),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 7
    assert "UNEXPECTED_HARDWARE_ACCESS" not in result.stderr
    assert result.stderr.strip()


@pytest.mark.parametrize("script", ["memset.tcl", "memget.tcl"])
@pytest.mark.parametrize(
    "records,message",
    [
        (
            "{0 256 32 RW ROM/RAM IMEM} {1 64 8 RW ROM/RAM dmem}",
            "0 instances are named 'DMEM'; exactly one is required. Instances found, as "
            "index: name (depth x width): 0: IMEM (256 x 32), 1: dmem (64 x 8)",
        ),
        (
            "{0 256 32 RW ROM/RAM DMEM} {1 64 8 RW ROM/RAM DMEM}",
            "2 instances are named 'DMEM'; exactly one is required. Instances found, as "
            "index: name (depth x width): 0: DMEM (256 x 32), 1: DMEM (64 x 8)",
        ),
        (
            "",
            "0 instances are named 'DMEM'; exactly one is required. Instances found, as "
            "index: name (depth x width): none",
        ),
    ],
)
def test_bundled_script_names_the_instances_it_found(tclsh, tmp_path, script, records, message):
    # Without the guard, as when a user runs the script directly with quartus_stp.
    data = tmp_path / "input.mif"
    data.write_bytes(b"example data")
    harness = tmp_path / "direct.tcl"
    harness.write_text(
        """
set script [lindex $argv 0]
set records [lindex $argv 2]
proc get_hardware_names {} { return {{Cable A}} }
proc get_device_names {args} { return {{Device A}} }
proc get_editable_mem_instances {args} { return $::records }
proc begin_memory_edit {args} { error "UNEXPECTED_MEMORY_EDIT" }
set argv0 $script
set argv [list DMEM [lindex $argv 1]]
if {[catch {source $script} message]} {puts stderr $message; exit 7}
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [tclsh, str(harness), str(EXAMPLES / "scripts" / script), str(data), records],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 7
    assert result.stderr == message + "\n"


@pytest.mark.parametrize("design", ["echo", "echo_memory"])
@pytest.mark.parametrize("failed", [False, True])
def test_example_build_configuration_is_self_contained(tclsh, tmp_path, design, failed):
    exported = tmp_path / "examples with spaces"
    shutil.copytree(EXAMPLES, exported)
    harness = tmp_path / "build_harness.tcl"
    harness.write_text(
        """
package provide ::quartus::project 1.0
package provide ::quartus::flow 1.0
set script [lindex $argv 0]
set design [lindex $argv 1]
set failed [lindex $argv 2]
proc project_new {args} {puts "PROJECT $args"}
proc project_close {} {puts CLOSED}
proc set_global_assignment {args} {
    set name [lindex $args 1]
    set value [lindex $args 2]
    if {$name in {SYSTEMVERILOG_FILE SDC_FILE MIF_FILE} && ![file isfile $value]} {
        error "missing resource $value"
    }
    puts "GLOBAL $name $value"
}
proc set_location_assignment {pin flag port} {puts "PIN $port $pin"}
proc set_instance_assignment {args} {}
proc export_assignments {} {}
proc execute_flow {args} {
    if {$args ne {-compile}} {error "unexpected build action"}
    if {$::failed} {error "compile failed"}
    puts COMPILED
}
proc qexit {args} {exit 7}
set argc 1
set argv [list $design]
source $script
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [tclsh, str(harness), str(exported / "fpga/build.tcl"), design, str(int(failed))],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == (7 if failed else 0), result.stderr
    assert "GLOBAL DEVICE 5CEBA4F23C7" in result.stdout
    assert "PIN clock PIN_M9" in result.stdout
    assert "PIN KEY[1] PIN_W9" in result.stdout
    assert "CLOSED" in result.stdout
    assert ("COMPILED" in result.stdout) != failed
    assert (exported / "fpga/build" / design / "DMEM.mif").exists() == (design == "echo_memory")
    if failed:
        assert "Example build failed: compile failed" in result.stderr
    else:
        assert f"{design}.sof" in result.stdout
