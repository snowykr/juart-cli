"""Command grammar, privacy decisions, and completion independent of I/O."""

import pytest

from juart.commands import (
    CommandResult,
    complete_command,
    completion_candidates,
    history_allowed,
    parse_command,
    parse_hex,
    parse_log,
    parse_memory,
)


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("c", "connect"),
        ("d", "disconnect"),
        ("r", "reconnect"),
        ("q", "quit"),
        ("s", "status"),
        ("i", "info"),
        ("h", "help"),
        ("mset", "memeset"),
        ("memset", "memeset"),
        ("mget", "memget"),
    ],
)
def test_aliases(alias, canonical):
    assert parse_command(f":{alias}").name == canonical
    assert parse_command(canonical).name == canonical


@pytest.mark.parametrize("line", ["no-such-command", "connect extra", "view\nhex", "quit\x00"])
def test_reject_invalid_commands(line):
    with pytest.raises(ValueError):
        parse_command(line)


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        (":memst ram a.mif", "memst"),
        ("no-such-command extra", "no-such-command"),
        (":\x1b[2J\x07", "\\x1B[2J\\x07"),
        (":caf\u00e9\u3042", "caf\\xE9\\u3042"),
        (":" + "x" * 40, "x" * 32 + "..."),
    ],
)
def test_unknown_command_echoes_the_typed_name_safely(line, shown):
    with pytest.raises(ValueError) as raised:
        parse_command(line)
    assert str(raised.value) == f"Unknown command: {shown}. Use :help for available commands."
    assert str(raised.value).isascii() and str(raised.value).isprintable()


def test_shell_text_preserves_windows_paths_quotes_and_trailing_whitespace():
    command = r'"C:\Program Files\tool.exe" --file "C:\work\design.sof"' + "  "
    parsed = parse_command(":! " + command)
    assert parsed.name == "!"
    assert parsed.argument == command
    assert parse_command(":!").argument == ""
    assert parse_command(":!echo x").argument == "echo x"


@pytest.mark.parametrize("payload", ["61 62 00 FF", "  61  62 00 ff  "])
def test_hex_exact_bytes(payload):
    assert parse_hex(payload) == b"ab\x00\xff"


@pytest.mark.parametrize("payload", ["", "a", "001", "0x61", "61,62", "61\t62", "61\n62", "gg"])
def test_hex_is_all_or_nothing(payload):
    with pytest.raises(ValueError):
        parse_hex(payload)


def test_hex_limit():
    assert parse_hex("00 " * 4096) == bytes(4096)
    with pytest.raises(ValueError):
        parse_hex("00 " * 4097)


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        (r'start "C:\Program Files\logs\uart.jsonl"', r"C:\Program Files\logs\uart.jsonl"),
        (r"start C:\logs\uart.jsonl", r"C:\logs\uart.jsonl"),
        (r'start "C:\logs\"', "C:\\logs\\"),
        ("start '/tmp/a b.jsonl'", "/tmp/a b.jsonl"),
    ],
)
def test_log_path_preserves_backslashes(argument, expected):
    assert parse_log(argument) == ("start", expected)
    assert parse_log("stop") == ("stop", None)


@pytest.mark.parametrize(
    "argument",
    ["start", 'start ""', 'start "a" "b"', "start a b", "stop extra", 'start "unterminated'],
)
def test_log_accepts_exactly_one_path(argument):
    with pytest.raises(ValueError):
        parse_log(argument)


def test_completion_fixed_commands_and_subcommands_only():
    assert complete_command("con")[0] == "connect "
    assert complete_command("view h")[0] == "view hex"
    assert completion_candidates("log st") == ["log start", "log stop"]
    assert completion_candidates("log start secret") == []
    assert completion_candidates("hex ") == []
    assert {"help", "hex"} <= set(completion_candidates("h"))


@pytest.mark.parametrize(
    "line",
    [
        ":! secret command",
        ":hex 73 65 63",
        ":log start secret",
        ":mset ram secret.mif",
        ":memset ram secret.mif",
        ":memeset ram secret.mif",
        ":memget ram secret.hex",
    ],
)
def test_sensitive_commands_excluded_from_history(line):
    assert not history_allowed(parse_command(line))
    assert history_allowed(parse_command(":view hex"))


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ('ram "C:\\Memory Files\\input.mif"', ("ram", "C:\\Memory Files\\input.mif")),
        ("'memory one' 'data file.hex'", ("memory one", "data file.hex")),
        (r"ram C:\data\input.hex", ("ram", r"C:\data\input.hex")),
        ("ram data.mif", ("ram", "data.mif")),
    ],
)
def test_memory_arguments_preserve_paths(argument, expected):
    assert parse_memory(argument) == expected


@pytest.mark.parametrize(
    "argument",
    [
        "",
        "ram",
        "ram a b",
        'ram "unterminated',
        '"" a.mif',
        'ram ""',
        'ram "a"b',
        "r* a.mif",
        "r? a.mif",
        "r[0] a.mif",
        r"r\0 a.mif",
        'ram "a\tb"',
    ],
)
def test_memory_arguments_reject_ambiguity(argument):
    with pytest.raises(ValueError):
        parse_memory(argument)


def test_memory_completion():
    assert completion_candidates("mem") == ["memeset", "memget", "memset"]
    assert complete_command("mems")[0] == "memset "
    assert complete_command("meme")[0] == "memeset "
    assert complete_command("mse")[0] == "mset "
    assert completion_candidates("mget ram ") == []


def test_command_result_can_distinguish_interactive_shell_from_no_request():
    request = CommandResult(shell_requested=True)
    assert request.shell_command is None
    assert request != CommandResult()
