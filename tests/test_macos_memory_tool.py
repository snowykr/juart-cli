"""The macOS memory tool runs the unchanged guard and scripts on simulated hardware."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

if sys.platform == "win32":
    # The tool runs only on Darwin, one interpreter per process. On Windows a new
    # embedded interpreter fails to load init.tcl once an earlier one in the same
    # process has run the guard, so these in-process tests cannot run there.
    pytest.skip("macOS memory tool tests run on Darwin and Linux", allow_module_level=True)
# A Python built without Tk libraries raises ImportError, not ModuleNotFoundError.
tkinter = pytest.importorskip("tkinter", exc_type=ImportError)

from test_macos_ismce import SimHubChain, SimMemory, node_word, pattern  # noqa: E402

from juart import _memfile  # noqa: E402
from juart.backends import _macos_memory as tool  # noqa: E402

PACKAGE = Path(tool.__file__).resolve().parent.parent
GUARD = PACKAGE / "_memory_guard.tcl"
SCRIPTS = PACKAGE / "examples" / "scripts"
CABLE = "usbblaster:6001:1:3:3931643238343038"


OTHER_CABLE = "usbblaster:6001:1:4:AAAA"


class Hardware:
    def __init__(self, *nodes, cables=(CABLE,), extra=(), chains=None):
        self.cables = list(cables)
        self.chain = SimHubChain(nodes, extra=extra)
        # Chains of cables other than the default one, by cable name.
        self.chains = dict(chains or {})
        self.connects = []

    def native(self, timeout=30.0):
        def enumerate_cables(deadline):
            assert deadline > time.monotonic()
            return list(self.cables)

        def connect(hardware, deadline):
            self.connects.append(hardware)
            return self.chains.get(hardware, self.chain)

        return tool.Native(
            time.monotonic() + timeout, enumerate_cables=enumerate_cables, connect=connect
        )

    def run(self, script, *arguments, timeout=30.0):
        native = self.native(timeout)
        try:
            return tool.Tool(native).run(str(GUARD), [str(script), *arguments])
        finally:
            native.close()


def data_scans(node):
    return [scan for scan in node.scans if scan[0] in {2, 4}]


def test_bundled_memget_dumps_the_exact_instance(tmp_path, capfd):
    words = pattern(32, 256, 1)
    dmem = SimMemory("DMEM", 32, 256, words=words)
    other = SimMemory("DMEX", 32, 256, instance=1, words=pattern(32, 256, 2))
    hardware = Hardware(dmem, other)
    output = tmp_path / "dump.mif"
    assert hardware.run(SCRIPTS / "memget.tcl", "DMEM", str(output), CABLE, "1") == 0
    assert _memfile.parse(output.read_bytes(), ".mif", 32, 256) == words
    out = capfd.readouterr().out
    assert f"hardware : {CABLE}" in out
    assert "device   : @1: 5CE(BA4|FA4) (0x02B050DD)" in out
    assert "instance : 0 256 32 RW ROM/RAM DMEM" in out
    assert not data_scans(other)


@pytest.mark.parametrize("suffix", [".mif", ".hex"])
def test_bundled_memset_writes_every_word(tmp_path, suffix):
    words = pattern(32, 256, 3)
    source = tmp_path / ("input" + suffix)
    source.write_bytes(_memfile.serialize(words, suffix, 32))
    dmem = SimMemory("DMEM", 32, 256)
    hardware = Hardware(dmem)
    assert hardware.run(SCRIPTS / "memset.tcl", "DMEM", str(source), CABLE, "1") == 0
    assert dmem.words == words


def test_hex_dump_round_trips_through_memset(tmp_path):
    words = pattern(32, 256, 4)
    source = SimMemory("DMEM", 32, 256, words=words)
    dump = tmp_path / "dump.hex"
    assert Hardware(source).run(SCRIPTS / "memget.tcl", "DMEM", str(dump), CABLE, "1") == 0
    target = SimMemory("DMEM", 32, 256)
    assert Hardware(target).run(SCRIPTS / "memset.tcl", "DMEM", str(dump), CABLE, "1") == 0
    assert target.words == words


@pytest.mark.parametrize(
    ("instance", "cable", "device", "cables", "message"),
    [
        (
            "NOPE",
            CABLE,
            "1",
            (CABLE,),
            "juart memory guard: No editable memory instance is named 'NOPE' (names are "
            "case-sensitive). Instances found, as index: name (depth x width):\n"
            "  0: DMEM (256 x 32)\n",
        ),
        ("dmem", CABLE, "1", (CABLE,), "No editable memory instance is named 'dmem'"),
        (
            "DMEM",
            "usbblaster:6001:1:4:-",
            "1",
            (CABLE,),
            "juart memory guard: Memory cable 'usbblaster:6001:1:4:-' (the session's selected "
            f"cable) was not found. Cables found:\n  {CABLE}\n",
        ),
        (
            "DMEM",
            "",
            "1",
            (CABLE, OTHER_CABLE),
            "juart memory guard: Memory operations without a selected cable require exactly "
            "one hardware cable; a session connected with --cable selects one. Cables found:\n"
            f"  {CABLE}\n  {OTHER_CABLE}\n",
        ),
        (
            "DMEM",
            CABLE,
            "1",
            (CABLE, OTHER_CABLE, CABLE),
            f"juart memory guard: 2 cables are named '{CABLE}'; the name must be unique.",
        ),
        ("DMEM", CABLE, "2", (CABLE,), "sole device"),
        ("DM*", CABLE, "1", (CABLE,), "exact nonempty name"),
    ],
)
def test_guard_rejections_never_touch_memory_data(
    tmp_path, capfd, instance, cable, device, cables, message
):
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize([7] * 256, ".mif", 32))
    dmem = SimMemory("DMEM", 32, 256)
    hardware = Hardware(dmem, cables=cables)
    status = hardware.run(SCRIPTS / "memset.tcl", instance, str(source), cable, device)
    assert status == 3
    assert message in capfd.readouterr().err
    assert not data_scans(dmem)
    assert dmem.words == [0] * 256


@pytest.mark.parametrize("cables", [(CABLE, OTHER_CABLE), (OTHER_CABLE, CABLE)])
@pytest.mark.parametrize("selected", [CABLE, OTHER_CABLE])
def test_selected_cable_is_used_when_several_are_attached(tmp_path, capfd, cables, selected):
    nodes = {
        CABLE: SimMemory("DMEM", 8, 4, words=[1, 2, 3, 4]),
        OTHER_CABLE: SimMemory("DMEM", 8, 4, words=[9, 8, 7, 6]),
    }
    hardware = Hardware(
        cables=cables, chains={name: SimHubChain([node]) for name, node in nodes.items()}
    )
    (unselected,) = set(nodes) - {selected}
    expected = list(nodes[selected].words)
    output = tmp_path / "dump.hex"
    assert hardware.run(SCRIPTS / "memget.tcl", "DMEM", str(output), selected, "1") == 0
    assert _memfile.parse(output.read_bytes(), ".hex", 8, 4) == expected
    assert f"hardware : {selected}" in capfd.readouterr().out
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize([5, 6, 7, 8], ".mif", 8))
    assert hardware.run(SCRIPTS / "memset.tcl", "DMEM", str(source), selected, "1") == 0
    assert nodes[selected].words == [5, 6, 7, 8]
    # The other cable is enumerated by name only: never opened, never scanned.
    assert hardware.connects == [selected, selected]
    assert not nodes[unselected].scans
    assert nodes[unselected].words != [5, 6, 7, 8]


def test_duplicate_names_are_rejected_by_the_guard(tmp_path, capfd):
    first, second = SimMemory("DMEM", 32, 8), SimMemory("DMEM", 32, 8, instance=1)
    hardware = Hardware(first, second)
    output = tmp_path / "dump.mif"
    assert hardware.run(SCRIPTS / "memget.tcl", "DMEM", str(output), CABLE, "1") == 3
    assert (
        "juart memory guard: 2 editable memory instances are named 'DMEM'; the name must be "
        "unique. Instances found, as index: name (depth x width):\n"
        "  0: DMEM (8 x 32)\n  1: DMEM (8 x 32)\n"
    ) in capfd.readouterr().err
    assert not output.exists()
    assert not data_scans(first) and not data_scans(second)


def test_guard_names_the_instances_it_found(tmp_path, capfd):
    unnamed = SimMemory("", 8, 16, flags=0b0010)
    hardware = Hardware(unnamed, SimMemory("AB", 16, 4, instance=1))
    assert hardware.run(SCRIPTS / "memget.tcl", "DMEM", "x.mif", CABLE, "1") == 3
    assert "  0: (unnamed) (16 x 8)\n  1: AB (4 x 16)\n" in capfd.readouterr().err
    empty = Hardware(extra=(node_word(0, 0x80, 1),))
    assert empty.run(SCRIPTS / "memget.tcl", "DMEM", "x.mif", CABLE, "1") == 3
    assert capfd.readouterr().err == (
        "juart memory guard: The design has no editable memory instances; cannot select 'DMEM'\n"
    )


def test_memset_rejects_geometry_mismatch_before_writing(tmp_path, capfd):
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize([1] * 256, ".mif", 16))
    dmem = SimMemory("DMEM", 32, 256)
    assert Hardware(dmem).run(SCRIPTS / "memset.tcl", "DMEM", str(source), CABLE, "1") == 3
    assert "configuration does not match" in capfd.readouterr().err
    assert not data_scans(dmem)


def test_memset_smaller_file_depth_fills_the_rest_with_zero(tmp_path):
    # Quartus writes a DEPTH=128 file into a 256-word memory and zeroes the rest.
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize([7] * 128, ".mif", 32))
    dmem = SimMemory("DMEM", 32, 256, words=[0xFFFFFFFF] * 256)
    assert Hardware(dmem).run(SCRIPTS / "memset.tcl", "DMEM", str(source), CABLE, "1") == 0
    assert dmem.words == [7] * 128 + [0] * 128


def custom(tmp_path, body):
    script = tmp_path / "custom.tcl"
    script.write_text(
        "lassign $argv name filename\n"
        "set cable [lindex [get_hardware_names] 0]\n"
        "set device [lindex [get_device_names -hardware_name $cable] 0]\n" + body
    )
    return script


def test_guard_accepts_selection_options_in_either_order(tmp_path, capfd):
    words = pattern(8, 16, 6)
    node = SimMemory("AB", 8, 16, words=words)
    body = (
        "set entry [lindex [get_editable_mem_instances -device_name $device "
        "-hardware_name $cable] 0]\n"
        "begin_memory_edit -device_name $device -hardware_name $cable\n"
        "puts [read_content_from_memory -instance_index [lindex $entry 0] -start_address 0 "
        "-word_count 1 -content_in_hex]\n"
        "end_memory_edit\n"
    )
    assert Hardware(node).run(custom(tmp_path, body), "AB", "x.mif", CABLE, "1") == 0
    assert capfd.readouterr().out.splitlines()[-1] == f"{words[0]:02X}"


def test_script_error_reports_its_tcl_stack(tmp_path, capfd):
    node = SimMemory("AB", 8, 16)
    script = custom(tmp_path, "proc transfer {} {\n  error {transfer failed}\n}\ntransfer\n")
    assert Hardware(node).run(script, "AB", "x.mif", CABLE, "1") == 3
    err = capfd.readouterr().err
    assert err.startswith("juart memory script error: transfer failed\n")
    assert '(procedure "transfer" line 2)' in err
    # custom() writes three lines before the body; the failing call is the body's line 4.
    assert f'(file "{script}" line 7)' in err
    assert "juart_memory_guard" not in err and "juart memory guard:" not in err


def test_guard_refusal_inside_a_script_stays_a_short_guard_error(tmp_path, capfd):
    node = SimMemory("AB", 8, 16)
    script = custom(tmp_path, "get_editable_mem_instances -hardware_name $cable\n")
    assert Hardware(node).run(script, "AB", "x.mif", CABLE, "1") == 3
    assert capfd.readouterr().err == (
        "juart memory guard: Unexpected memory hardware/device selection\n"
    )


def test_long_script_error_stack_is_truncated(tmp_path, capfd):
    script = custom(tmp_path, "error [string repeat x 100000]\n")
    assert Hardware(SimMemory("AB", 8, 16)).run(script, "AB", "x.mif", CABLE, "1") == 3
    err = capfd.readouterr().err
    assert err.startswith("juart memory script error: xxx")
    assert err.endswith("\n    ... (stack truncated)\n") and len(err) < 4100


def test_quartus_stp_script_preamble_runs(tmp_path, capfd):
    words = pattern(8, 16, 7)
    script = tmp_path / "custom.tcl"
    script.write_text(
        "package require ::quartus::insystem_memory_edit\n"
        'puts "package [package require ::quartus::insystem_memory_edit 1.0]"\n'
        "lassign $argv name filename\n"
        "set cable [lindex [get_hardware_names] 0]\n"
        "set device [lindex [get_device_names -hardware_name $cable] 0]\n"
        'post_message "reading $name"\n'
        "post_message -type info {plain info}\n"
        "post_message -type extra_info {extra info}\n"
        "post_message -type warning {a warning}\n"
        "post_message {a critical warning} -type critical_warning\n"
        "post_message -type error {an error}\n"
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        "puts [read_content_from_memory -instance_index 0 -start_address 0 -word_count 1 "
        "-content_in_hex]\n"
        "end_memory_edit\n"
        # A script that branches on the Quartus version sees that this is not Quartus.
        'puts "quartus [info exists quartus(version)] [info exists ::quartus]"\n'
    )
    node = SimMemory("AB", 8, 16, words=words)
    assert Hardware(node).run(script, "AB", "x.mif", CABLE, "1") == 0
    captured = capfd.readouterr()
    assert captured.out.splitlines() == [
        "package 1.0",
        "reading AB",
        "plain info",
        "extra info",
        "a warning",
        "a critical warning",
        f"{words[0]:02X}",
        "quartus 0 0",
    ]
    assert captured.err == "an error\n"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (
            "package require ::quartus::jtag",
            "package ::quartus::jtag is not available in juart's macOS memory tool",
        ),
        (
            "package require ::quartus::insystem_memory_edit 2.0",
            'version conflict for package "::quartus::insystem_memory_edit": have 1.0, need 2.0',
        ),
        ("package require juart_no_such_package", "can't find package juart_no_such_package"),
        ("post_message", "post_message: expected ?-type"),
        ("post_message one two", "post_message: expected ?-type"),
        ("post_message -type fatal text", "post_message: expected ?-type"),
    ],
)
def test_unsupported_quartus_tcl_is_a_clear_script_error(tmp_path, capfd, command, message):
    node = SimMemory("AB", 8, 16)
    script = custom(tmp_path, command + "\nputs unreachable\n")
    assert Hardware(node).run(script, "AB", "x.mif", CABLE, "1") == 3
    captured = capfd.readouterr()
    assert captured.err.startswith(f"juart memory script error: {message}")
    assert f'(file "{script}" line 4)' in captured.err
    assert "unreachable" not in captured.out and not data_scans(node)


def test_ordinary_tcl_packages_still_load(tmp_path, capfd):
    package = tmp_path / "packages" / "juart_sample"
    package.mkdir(parents=True)
    (package / "pkgIndex.tcl").write_text(
        "package ifneeded juart_sample 1.2 {package provide juart_sample 1.2}\n"
    )
    script = custom(
        tmp_path,
        f"lappend auto_path {{{package.parent.as_posix()}}}\n"
        'puts "sample [package require juart_sample]"\n',
    )
    assert Hardware(SimMemory("AB", 8, 16)).run(script, "AB", "x.mif", CABLE, "1") == 0
    assert capfd.readouterr().out.splitlines()[-1] == "sample 1.2"


def test_custom_script_content_strings_follow_quartus_order(tmp_path, capfd):
    node = SimMemory("mem0", 8, 1024)
    body = (
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        'write_content_to_memory -instance_index 0 -start_address 575 -word_count 2 -content "1000000000000001"\n'
        "puts [read_content_from_memory -instance_index 0 -start_address 575 -word_count 2 -content_in_hex]\n"
        'write_content_to_memory -instance_index 0 -start_address 0 -word_count 2 -content "E2F1" -content_in_hex\n'
        "puts [read_content_from_memory -instance_index 0 -start_address 0 -word_count 2]\n"
        "end_memory_edit\n"
    )
    script = custom(tmp_path, body)
    assert Hardware(node).run(script, "mem0", str(tmp_path / "x.mif"), CABLE, "1") == 0
    assert node.words[575:577] == [1, 128]
    assert node.words[0:2] == [0xF1, 0xE2]
    assert capfd.readouterr().out.splitlines()[-2:] == ["8001", "1110001011110001"]


def test_hex_content_for_non_nibble_widths_is_zero_padded(tmp_path, capfd):
    node = SimMemory("W7", 7, 100, words=[0x7F, 0x01] + [0] * 98)
    body = (
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        "puts [read_content_from_memory -instance_index 0 -start_address 0 -word_count 2 -content_in_hex]\n"
        "end_memory_edit\n"
    )
    assert Hardware(node).run(custom(tmp_path, body), "W7", "x.mif", CABLE, "1") == 0
    assert capfd.readouterr().out.splitlines()[-1] == "00FF"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "read_content_from_memory -instance_index 0 -start_address 0 -word_count 1\n",
            "not been started",
        ),
        (
            "begin_memory_edit -hardware_name $cable -device_name $device\n"
            "begin_memory_edit -hardware_name $cable -device_name $device\n",
            "has been started",
        ),
        (
            "begin_memory_edit -hardware_name $cable -device_name $device\n"
            "read_content_from_memory -instance_index 3 -start_address 0 -word_count 1\n",
            "index is invalid",
        ),
        (
            "begin_memory_edit -hardware_name $cable -device_name $device\n"
            "read_content_from_memory -instance_index 0 -start_address 255 -word_count 2\n",
            "exceed",
        ),
        (
            "begin_memory_edit -hardware_name $cable -device_name $device\n"
            'write_content_to_memory -instance_index 0 -start_address 0 -word_count 1 -content "101"\n',
            "does not match the number of bits",
        ),
        ("get_device_names -hardware_name nothing\n", "hardware is not found"),
        ("get_device_names -hardware_name $cable -bogus 1\n", "unknown option"),
    ],
)
def test_command_errors_are_tcl_errors_with_quartus_wording(tmp_path, body, message):
    node = SimMemory("DMEM", 32, 256)
    script = custom(tmp_path, f'if {{[catch {{{body}}} m]}} {{ puts "caught: $m"; exit 4 }}\n')
    hardware = Hardware(node)
    native = hardware.native()
    lines = []
    try:
        runner = tool.Tool(native)
        runner.tcl.createcommand("puts", lambda *args: lines.append(args[-1]))
        # Direct evaluation: these are native command errors, not guard pinning.
        status = runner.run(str(script), ["DMEM", "x.mif"])
    finally:
        native.close()
    assert status == 4
    assert any(message in line for line in lines), lines
    assert not [scan for scan in node.scans if scan[0] == 4]


@pytest.mark.parametrize(("option", "status"), [("-success", 0), ("-error", 3), ("", 0)])
def test_qexit_matches_quartus_exit_codes(tmp_path, capfd, option, status):
    script = custom(tmp_path, f"puts before\nqexit {option}\nputs unreachable\n")
    hardware = Hardware(SimMemory("DMEM", 32, 8))
    assert hardware.run(script, "DMEM", "x.mif", CABLE, "1") == status
    out = capfd.readouterr().out
    assert "before" in out and "unreachable" not in out


def test_script_exit_status_is_the_tool_status(tmp_path):
    script = custom(tmp_path, "exit 7\nputs unreachable\n")
    assert Hardware(SimMemory("DMEM", 32, 8)).run(script, "DMEM", "x.mif", CABLE, "1") == 7


def test_failed_write_reports_partial_progress(tmp_path, capfd):
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize(list(range(256)), ".mif", 32))
    dmem = SimMemory("DMEM", 32, 256)
    original = dmem.dr

    def failing(bits, value):
        if dmem.instruction == 4 and dmem.address == 5:
            raise OSError("USB transfer failed")
        return original(bits, value)

    dmem.dr = failing
    assert Hardware(dmem).run(SCRIPTS / "memset.tcl", "DMEM", str(source), CABLE, "1") == 3
    err = capfd.readouterr().err
    # Counts cover completed cable writes only, so they never overstate progress.
    assert "Memory write stopped after 0 of 256 words" in err and "partially modified" in err
    assert dmem.words[:5] == [0, 1, 2, 3, 4] and dmem.words[5:] == [0] * 251


def test_expired_tool_deadline_stops_before_data_scans(tmp_path, capfd):
    dmem = SimMemory("DMEM", 32, 256)
    hardware = Hardware(dmem)
    status = hardware.run(
        SCRIPTS / "memget.tcl", "DMEM", str(tmp_path / "d.mif"), CABLE, "1", timeout=1e-9
    )
    assert status == 3
    assert not data_scans(dmem)


def test_unlisted_fpga_idcode_gets_a_generic_name_the_guard_accepts(tmp_path, capfd):
    words = pattern(8, 16, 4)
    hardware = Hardware(SimMemory("AB", 8, 16, words=words))
    hardware.chain.devices = [0x020F30DD]  # an Intel IDCODE without a curated name
    destination = tmp_path / "ab.hex"
    assert hardware.run(SCRIPTS / "memget.tcl", "AB", str(destination), CABLE, "1") == 0
    assert _memfile.parse(destination.read_bytes(), ".hex", 8, 16) == words
    assert "device   : @1: JTAG device (0x020F30DD)" in capfd.readouterr().out


def test_explicit_command_timeout_bounds_only_that_command(tmp_path, capfd):
    node = SimMemory("AB", 8, 16, words=list(range(16)))
    body = (
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        "set rc [catch {read_content_from_memory -instance_index 0 -start_address 0 "
        "-word_count 1 -timeout 0} message]\n"
        'puts "first $rc $message"\n'
        "puts [read_content_from_memory -instance_index 0 -start_address 1 -word_count 1 "
        "-content_in_hex -timeout 5000]\n"
        "puts [read_content_from_memory -instance_index 0 -start_address 2 -word_count 1 "
        "-content_in_hex]\n"
        "end_memory_edit\n"
    )
    assert Hardware(node).run(custom(tmp_path, body), "AB", "x.mif", CABLE, "1") == 0
    lines = capfd.readouterr().out.splitlines()[-3:]
    assert lines[0].startswith("first 1 ") and "deadline expired" in lines[0]
    assert lines[1:] == ["01", "02"]


def test_unrelated_uart_node_does_not_shift_memory_indexes(tmp_path):
    words = pattern(32, 256, 9)
    uart = node_word(0, 0x80, 1)
    hardware = Hardware(SimMemory("DMEM", 32, 256, words=words), extra=(uart,))
    output = tmp_path / "dump.hex"
    assert hardware.run(SCRIPTS / "memget.tcl", "DMEM", str(output), CABLE, "1") == 0
    assert _memfile.parse(output.read_bytes(), ".hex", 32, 256) == words


def test_tool_argument_validation():
    assert tool.main(["1", "only"]) == 2
    assert tool.main(["-1", "g", "s", "i", "f", "c", "d"]) == 2


def test_other_hardware_cannot_replace_the_chain_during_an_edit(tmp_path):
    other = "usbblaster:6001:1:4:-"
    node = SimMemory("DMEM", 32, 8, words=list(range(8)))
    body = (
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        f'if {{![catch {{get_device_names -hardware_name "{other}"}} m]}} {{ exit 5 }}\n'
        'if {![string match "*different hardware*" $m]} { exit 6 }\n'
        "puts [read_content_from_memory -instance_index 0 -start_address 7 -word_count 1 -content_in_hex]\n"
        "end_memory_edit\n"
    )
    hardware = Hardware(node, cables=(CABLE, other))
    script = custom(tmp_path, body)
    native = hardware.native()
    try:
        status = tool.Tool(native).run(str(script), [])
    finally:
        native.close()
    assert status == 0
    assert hardware.connects == [CABLE]


def _edit(body):
    return (
        "begin_memory_edit -hardware_name $cable -device_name $device\n"
        + body
        + "end_memory_edit\n"
    )


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (
            "write_content_to_memory -instance_index 0 -start_address 0 -word_count 2 "
            "-content 0x1F -content_in_hex",
            "does not match the number of bits",
        ),
        (
            "write_content_to_memory -instance_index 0 -start_address 15 -word_count 2 "
            "-content 0000 -content_in_hex",
            "exceed the memory size",
        ),
        ("read_content_from_memory -instance_index 0 -start_address 0 -word_count 0", ""),
        (
            "read_content_from_memory -instance_index 0 -start_address 0 -word_count 1 "
            "-timeout " + "9" * 400,
            "",
        ),
    ],
)
def test_refusals_are_specific_nonempty_errors_without_data_scans(
    tmp_path, capfd, command, message
):
    node = SimMemory("AB", 8, 16, words=list(range(16)))
    body = _edit(f'if {{[catch {{{command}}} m]}} {{ puts "ERR<$m>" }}\n')
    assert Hardware(node).run(custom(tmp_path, body), "AB", "x.mif", CABLE, "1") == 0
    line = [item for item in capfd.readouterr().out.splitlines() if item.startswith("ERR<")][0]
    assert line != "ERR<>" and message in line
    assert "partially modified" not in line and "JTAG communication" not in line
    assert not [scan for scan in node.scans if scan[0] in (2, 4)]
    assert node.words == list(range(16))


def test_closed_cable_reconnects_on_the_next_command():
    class Closed:
        _opened = False

        def close(self):
            pass

    hardware = Hardware(SimMemory("AB", 8, 16))
    native = hardware.native()
    try:
        native.get_device_names("-hardware_name", CABLE)
        native._transport = Closed()  # as UsbBlaster after a failed transfer
        native.get_device_names("-hardware_name", CABLE)
        assert hardware.connects == [CABLE, CABLE]
    finally:
        native.close()


def test_closed_cable_reconnects_inside_an_edit_sequence(tmp_path):
    class Closed:
        _opened = False

        def close(self):
            pass

    words = pattern(8, 16, 5)
    hardware = Hardware(SimMemory("AB", 8, 16, words=words))
    native = hardware.native()
    try:
        native.get_hardware_names()
        device = native.get_device_names("-hardware_name", CABLE)[0]
        native.begin_memory_edit("-hardware_name", CABLE, "-device_name", device)
        native._transport = Closed()  # a -timeout expired mid-transfer
        value = native.read_content_from_memory(
            "-instance_index", "0", "-start_address", "0", "-word_count", "1", "-content_in_hex"
        )
        assert value == f"{words[0]:02X}"
        assert hardware.connects == [CABLE, CABLE]
        native.end_memory_edit()
    finally:
        native.close()


def test_reconnect_refuses_changed_instances(tmp_path):
    class Closed:
        _opened = False

        def close(self):
            pass

    hardware = Hardware(SimMemory("AB", 8, 16))
    native = hardware.native()
    try:
        device = native.get_device_names("-hardware_name", CABLE)[0]
        native.begin_memory_edit("-hardware_name", CABLE, "-device_name", device)
        native._transport = Closed()
        hardware.chain = SimHubChain([SimMemory("AB", 8, 32)])  # a different design
        with pytest.raises(tool.ToolError, match="changed after reconnecting"):
            native.read_content_from_memory(
                "-instance_index", "0", "-start_address", "0", "-word_count", "1"
            )
    finally:
        native.close()


@pytest.mark.parametrize(
    "command",
    [
        "memget",
        "memset",
        "read_content_from_memory -instance_index 0 -start_address 0 -word_count 1",
        "write_content_to_memory -instance_index 0 -start_address 0 -word_count 1 -content 1",
    ],
)
def test_oversized_reported_geometry_is_refused_before_any_data_scan(tmp_path, capfd, command):
    # A device can report up to 2**24 words; a 1-bit dump of that depth exceeds 64 MiB.
    node = SimMemory("BIG", 1, 1 << 24, words=[])
    hardware = Hardware(node)
    output = tmp_path / "dump.mif"
    if command in {"memget", "memset"}:
        if command == "memset":
            output.write_bytes(_memfile.serialize([1], ".mif", 1))
        script = SCRIPTS / f"{command}.tcl"
        assert hardware.run(script, "BIG", str(output), CABLE, "1") == 3
        assert "too large for this tool" in capfd.readouterr().err
        assert command == "memset" or not output.exists()
    else:
        body = _edit(f'if {{[catch {{{command}}} m]}} {{ puts "ERR<$m>" }}\n')
        assert hardware.run(custom(tmp_path, body), "BIG", "x.mif", CABLE, "1") == 0
        assert "ERR<ERROR: The memory instance is too large" in capfd.readouterr().out
    assert not data_scans(node)


def test_input_file_over_the_codec_limit_is_refused_as_too_large(monkeypatch, tmp_path, capfd):
    # One limit for the tool and the codec: the file is not read past it.
    source = tmp_path / "input.mif"
    source.write_bytes(_memfile.serialize([7] * 16, ".mif", 8))
    monkeypatch.setattr(_memfile, "MAX_FILE_BYTES", source.stat().st_size - 1)
    node = SimMemory("AB", 8, 1)
    assert Hardware(node).run(SCRIPTS / "memset.tcl", "AB", str(source), CABLE, "1") == 3
    assert "ERROR: The specified memory file is too large." in capfd.readouterr().err
    assert not data_scans(node)


@pytest.mark.parametrize("suffix", [".mif", ".hex"])
def test_geometry_limit_admits_the_largest_dump_that_fits(monkeypatch, tmp_path, suffix):
    limit = max(_memfile.dump_bound(8, 16, kind) for kind in (".mif", ".hex"))
    monkeypatch.setattr(_memfile, "MAX_FILE_BYTES", limit)
    words = [index % 2 for index in range(16)]
    output = tmp_path / ("dump" + suffix)
    node = SimMemory("AB", 8, 16, words=words)
    assert Hardware(node).run(SCRIPTS / "memget.tcl", "AB", str(output), CABLE, "1") == 0
    assert _memfile.parse(output.read_bytes(), suffix, 8, 16) == words
    larger = SimMemory("AB", 8, 17, words=[0] * 17)
    assert Hardware(larger).run(SCRIPTS / "memget.tcl", "AB", str(output), CABLE, "1") == 3
    assert not data_scans(larger)


def test_write_range_is_refused_before_converting_the_content(tmp_path, capfd):
    import tracemalloc

    node = SimMemory("AB", 32, 16, words=list(range(16)))
    count = 1 << 18
    body = _edit(
        f"set c [string repeat 0123ABCD {count}]\n"
        f"if {{[catch {{write_content_to_memory -instance_index 0 -start_address 0 "
        f'-word_count {count} -content $c -content_in_hex}} m]}} {{ puts "ERR<$m>" }}\n'
    )
    script = custom(tmp_path, body)
    tracemalloc.start()
    try:
        assert Hardware(node).run(script, "AB", "x.mif", CABLE, "1") == 0
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert "ERR<ERROR: The specified word count and the starting address exceed" in (
        capfd.readouterr().out
    )
    # Only the script's own content string reaches Python; no word list is built.
    assert peak < 3 * 8 * count
    assert not data_scans(node) and node.words == list(range(16))


def test_content_strings_round_trip_in_both_radixes(tmp_path, capfd):
    words = [(index * 0x9E3779B1) & 0x7F for index in range(48)]
    node = SimMemory("AB", 7, 48, words=words)
    body = _edit(
        "set b [read_content_from_memory -instance_index 0 -start_address 0 -word_count 48]\n"
        "set h [read_content_from_memory -instance_index 0 -start_address 0 -word_count 48 "
        "-content_in_hex]\n"
        "write_content_to_memory -instance_index 0 -start_address 0 -word_count 48 "
        "-content $h -content_in_hex\n"
        "write_content_to_memory -instance_index 0 -start_address 0 -word_count 48 -content $b\n"
        'puts "B<$b>"\nputs "H<$h>"\n'
    )
    assert Hardware(node).run(custom(tmp_path, body), "AB", "x.mif", CABLE, "1") == 0
    out = capfd.readouterr().out
    binary = out.split("B<", 1)[1].split(">", 1)[0]
    expected = "".join(format(word, "07b") for word in reversed(words))
    assert binary == expected
    assert out.split("H<", 1)[1].split(">", 1)[0] == format(int(expected, 2), "084X")
    assert node.words == words


def _run_with_hook(hardware, script, hook, *arguments):
    # A Tcl command the script calls to change the simulated SLD topology mid-script.
    native = hardware.native()
    try:
        runner = tool.Tool(native)
        runner.tcl.createcommand("change_topology", hook)
        return runner.run(str(GUARD), [str(script), *arguments])
    finally:
        native.close()


def test_edit_refuses_instances_that_changed_since_they_were_listed(tmp_path, capfd):
    first = SimMemory("AB", 8, 16, words=list(range(16)))
    second = SimMemory("CD", 8, 16, instance=1, words=[7] * 16)
    hardware = Hardware(first, second)

    def swap():
        # Another design: the two nodes now report each other's identity.
        first.name, second.name = "CD", "AB"

    body = (
        "set listed [get_editable_mem_instances -hardware_name $cable -device_name $device]\n"
        "change_topology\n"
        "if {[catch {begin_memory_edit -hardware_name $cable -device_name $device} m]} "
        '{ puts "ERR<$m>" }\n'
    )
    status = _run_with_hook(hardware, custom(tmp_path, body), swap, "AB", "x.mif", CABLE, "1")
    assert status == 0
    assert "ERR<ERROR: Editable memory instances changed since they were listed" in (
        capfd.readouterr().out
    )
    assert not data_scans(first) and not data_scans(second)


@pytest.mark.parametrize(
    "command",
    [
        "read_content_from_memory -instance_index 0 -start_address 0 -word_count 1",
        "write_content_to_memory -instance_index 0 -start_address 0 -word_count 1 -content 00 "
        "-content_in_hex",
        "save_content_from_memory_to_file -instance_index 0 -mem_file_path $f -mem_file_type mif",
        "update_content_to_memory_from_file -instance_index 0 -mem_file_path $f -mem_file_type mif",
    ],
)
def test_data_command_refuses_a_node_that_changed_during_the_edit(tmp_path, capfd, command):
    node = SimMemory("AB", 8, 16, words=list(range(16)))
    source = tmp_path / "in.mif"
    source.write_bytes(_memfile.serialize([0] * 16, ".mif", 8))

    def change():
        node.width = 16  # a different design at the same hub address

    body = _edit(
        f"set f {{{source}}}\n"
        "change_topology\n"
        f'if {{[catch {{{command}}} m]}} {{ puts "ERR<$m>" }}\n'
    )
    status = _run_with_hook(Hardware(node), custom(tmp_path, body), change, "AB", "x", CABLE, "1")
    assert status == 0
    assert "ERR<ERROR: Editable memory instance 0 changed during the memory edit sequence" in (
        capfd.readouterr().out
    )
    assert not data_scans(node) and node.words == list(range(16))


@pytest.mark.parametrize("stage", ["parse", "range"])
def test_write_rechecks_the_node_after_processing_its_input(tmp_path, capfd, monkeypatch, stage):
    # The design changes while the tool is still processing input, after resolution.
    node = SimMemory("AB", 8, 16, words=list(range(16)))
    source = tmp_path / "in.mif"
    source.write_bytes(_memfile.serialize([9] * 16, ".mif", 8))

    def change(original):
        def wrapper(*args, **kwargs):
            result = original(*args, **kwargs)
            node.width = 16
            return result

        return wrapper

    if stage == "parse":
        monkeypatch.setattr(tool._memfile, "parse", change(_memfile.parse))
        command = (
            f"update_content_to_memory_from_file -instance_index 0 -mem_file_path {{{source}}} "
            "-mem_file_type mif"
        )
    else:
        monkeypatch.setattr(
            tool.ismce.MemoryNodeAccess,
            "_range",
            staticmethod(change(tool.ismce.MemoryNodeAccess._range)),
        )
        command = (
            "write_content_to_memory -instance_index 0 -start_address 0 -word_count 1 "
            "-content 09 -content_in_hex"
        )
    body = _edit(f'if {{[catch {{{command}}} m]}} {{ puts "ERR<$m>" }}\n')
    assert Hardware(node).run(custom(tmp_path, body), "AB", "x", CABLE, "1") == 0
    assert "ERR<ERROR: Editable memory instance 0 changed during the memory edit" in (
        capfd.readouterr().out
    )
    assert not data_scans(node) and node.words == list(range(16))


class _Cable:
    """A cable that records what the tool sends it at the end of a session."""

    def __init__(self, *, opened=True, failure=None):
        self._opened = opened
        self.failure = failure
        self.events = []

    def set_deadline(self, deadline):
        self.events.append(("deadline", round(deadline - time.monotonic(), 1)))

    def exchange(self, commands, read_count):
        if not self._opened:
            raise OSError("USB-Blaster connection is closed or disconnected")
        self.events.append(("exchange", commands, read_count))
        if self.failure is not None:
            self._opened = False
            raise self.failure
        return b""

    def close(self):
        self._opened = False
        self.events.append("close")


def test_end_of_session_releases_the_outputs_before_closing_the_cable():
    hardware = Hardware(SimMemory("AB", 8, 16))
    native = hardware.native()
    native.get_device_names("-hardware_name", CABLE)
    cable = native._transport = _Cable()
    native.close()
    assert cable.events == [("deadline", 0.1), ("exchange", b"\x0c", 0), "close"]
    assert native._transport is None and native._chain is None
    native.close()
    assert cable.events[-1] == "close" and cable.events.count("close") == 1


def test_failed_release_still_closes_the_cable_and_raises_nothing():
    native = Hardware(SimMemory("AB", 8, 16)).native()
    cable = native._transport = _Cable(failure=OSError("Cannot write cable: device disconnected"))
    native.close()
    assert cable.events == [("deadline", 0.1), ("exchange", b"\x0c", 0), "close"]


def test_cable_closed_by_a_failed_transfer_gets_no_release_write():
    hardware = Hardware(SimMemory("AB", 8, 16))
    native = hardware.native()
    try:
        native.get_device_names("-hardware_name", CABLE)
        cable = native._transport = _Cable(opened=False)  # as UsbBlaster after a failure
        native.get_device_names("-hardware_name", CABLE)
        assert hardware.connects == [CABLE, CABLE]
        assert [event for event in cable.events if event[0] == "exchange"] == []
        assert cable.events[-1] == "close"
    finally:
        native.close()


def test_script_exit_releases_the_outputs_before_the_process_ends(tmp_path, monkeypatch):
    script = custom(tmp_path, "exit 7\nputs unreachable\n")
    native = Hardware(SimMemory("DMEM", 32, 8)).native()
    cable = native._transport = _Cable(failure=OSError("device disconnected"))
    ended = []
    monkeypatch.setattr(tool.os, "_exit", lambda status: ended.append((status, cable.events[:])))
    arguments = [str(script), "DMEM", "x.mif", CABLE, "1"]
    assert tool.Tool(native, hard_exit=True).run(str(GUARD), arguments) == 7
    # A failed final write does not keep the tool from ending with the script's status.
    ((status, events),) = ended
    assert status == 7
    assert events[-3:] == [("deadline", 0.1), ("exchange", b"\x0c", 0), "close"]
    assert [event for event in events if event[0] == "exchange"] == [events[-2]]
