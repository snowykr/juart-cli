"""Macro files are immutable data, never command-line templates or scripts."""

import json
from dataclasses import FrozenInstanceError

import pytest

from juart.commands import (
    command_invocation,
    completion_candidates,
    history_allowed,
    parse_command,
    tokenize_arguments,
)
from juart.macros import (
    MAX_ARGUMENT_BYTES,
    MAX_FILE_BYTES,
    MacroDefinition,
    MacroError,
    MacroStep,
    load_macros,
    parse_macros,
)


def macro_source(steps, parameters=(), name="example"):
    def encode(value):
        if isinstance(value, dict):
            return "{ " + ", ".join(f"{key} = {encode(item)}" for key, item in value.items()) + " }"
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(encode(item) for item in value) + "]"
        return json.dumps(value, ensure_ascii=False)

    return (
        f"version = 1\n[macros.{name}]\n"
        f"parameters = {encode(parameters)}\nsteps = {encode(steps)}\n"
    )


def step(command="status", *args):
    return {"command": command, "args": args}


def test_binding_preserves_whole_values_without_expansion_or_reparsing():
    definition = parse_macros(
        macro_source(
            [step("mset", {"param": "memory"}, {"param": "file"})],
            ("memory", "file"),
        )
    ).get("example")
    filename = "C:\\images\\a 'single' and \"double\"; $(touch owned) $HOME.hex"
    (invocation,) = definition.bind(("RAM 0", filename))
    assert invocation.name == "memeset"
    assert invocation.args == ("RAM 0", filename)
    assert definition.steps[0].command == "memeset"
    assert definition.parameters == ("memory", "file")
    with pytest.raises(FrozenInstanceError):
        definition.name = "changed"


def test_literal_shell_text_and_both_quote_types_are_data():
    filename = "'\"; :! rm -rf /; ${HOME} `command` \\path.hex"
    definition = parse_macros(macro_source([step("memget", "ram", filename)])).get("example")
    assert definition.bind(())[0].args == ("ram", filename)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            r'load "RAM 0" "C:\files\input image.hex"',
            ("load", "RAM 0", r"C:\files\input image.hex"),
        ),
        ("'one two' literal\\backslash ''", ("one two", "literal\\backslash", "")),
        ("  x\ty  ", ("x", "y")),
    ],
)
def test_tokenizer(text, expected):
    assert tokenize_arguments(text) == expected


@pytest.mark.parametrize(
    "text", ['"unfinished', "'unfinished", 'a"b"', '"a"b', "'a'\"b\"", "x\ny", "x\ry", "x\x00y"]
)
def test_tokenizer_rejects_ambiguous_or_multiline_values(text):
    with pytest.raises(ValueError):
        tokenize_arguments(text)


@pytest.mark.parametrize("command", ["!", "q", "quit", "macro"])
def test_forbidden_commands_after_alias_normalization(command):
    with pytest.raises(MacroError):
        parse_macros(macro_source([step(command)]))


@pytest.mark.parametrize(
    "source",
    [
        "version = true\n[macros]",
        "version = 2\n[macros]",
        "version = 1\nextra = 2\n[macros]",
        "version = 1",
        "version = 1\nmacros = []",
        "not TOML",
        macro_source([step()], name="Uppercase"),
        macro_source([step()], name="x" * 33),
        macro_source([step()], parameters=("unused",)),
        macro_source([step("view", {"param": "x"})], parameters=("x", "x")),
        macro_source([step("view", {"param": "missing"})]),
        macro_source([step("view", {"param": "x", "extra": "bad"})], parameters=("x",)),
        macro_source([step("view", 1)]),
        macro_source([step("status", "unexpected")]),
        macro_source([step("unknown")]),
        macro_source([step("view", "wrong")]),
        macro_source([step("hex", "gg")]),
        macro_source([step("mset", "ram*", "file.hex")]),
        macro_source([step("log", "start")]),
        macro_source([step("log", "stop", "path")]),
        macro_source([step("memget", "ram", "bad\nfile")]),
        macro_source([{"command": "status", "args": [], "extra": 1}]),
        macro_source([{"command": "status", "args": "not an array"}]),
        macro_source([{"command": 1, "args": []}]),
    ],
)
def test_invalid_schema_and_static_arguments(source):
    with pytest.raises(MacroError):
        parse_macros(source)


@pytest.mark.parametrize("command", ["!", "q", "quit", "macro"])
def test_programmatic_definition_cannot_bypass_forbidden_commands(command):
    definition = MacroDefinition("example", (), (MacroStep(command, ()),))
    with pytest.raises(MacroError):
        definition.bind(())


@pytest.mark.parametrize("count", [4096, 4097])
def test_hex_payload_limit_after_binding(count):
    definition = parse_macros(macro_source([step("hex", {"param": "bytes"})], ("bytes",))).get(
        "example"
    )
    argument = " ".join(["00"] * count)
    if count == 4096:
        assert definition.bind((argument,))[0].payload == bytes(count)
    else:
        with pytest.raises(MacroError, match="4096"):
            definition.bind((argument,))


def test_all_bound_steps_validate_before_returning_any_invocation():
    definition = parse_macros(
        macro_source([step("buffer"), step("view", {"param": "view"})], ("view",))
    ).get("example")
    with pytest.raises(MacroError, match="step 2"):
        definition.bind(("not-a-view",))
    with pytest.raises(MacroError, match="requires 1"):
        definition.bind(())


def test_schema_fields_and_types_are_strict():
    sources = [
        'version = 1\n[macros.x]\nparameters = "x"\nsteps = []',
        'version = 1\n[macros.x]\nparameters = []\nsteps = "x"',
        "version = 1\n[macros.x]\nparameters = []\nsteps = []\nextra = 1",
    ]
    for source in sources:
        with pytest.raises(MacroError):
            parse_macros(source)


def test_file_size_exact_boundary_and_one_over(tmp_path):
    source = macro_source([step()]).encode()
    source += b"#" + b" " * (MAX_FILE_BYTES - len(source) - 1)
    assert len(source) == MAX_FILE_BYTES
    path = tmp_path / "macros.toml"
    path.write_bytes(source)
    assert load_macros(path).names == ("example",)
    path.write_bytes(source + b" ")
    with pytest.raises(MacroError, match="256 KiB"):
        load_macros(path)
    with pytest.raises(MacroError, match="256 KiB"):
        parse_macros(source + b" ")


def test_size_bounded_deep_toml_reports_macro_error():
    source = "version = 1\nmacros = " + "[" * 2000 + "0" + "]" * 2000
    assert len(source.encode()) < MAX_FILE_BYTES
    with pytest.raises(MacroError):
        parse_macros(source)


def test_loader_snapshot_and_errors(tmp_path):
    path = tmp_path / "macros.toml"
    path.write_text(macro_source([step("view", "hex")]), encoding="utf-8")
    registry = load_macros(path)
    path.write_text("broken", encoding="utf-8")
    assert registry.get("example").bind(())[0].args == ("hex",)
    assert registry.get("missing") is None
    with pytest.raises(MacroError):
        load_macros(path)
    with pytest.raises(MacroError, match="Cannot read"):
        load_macros(tmp_path / "missing")
    with pytest.raises(MacroError):
        parse_macros(b"\xff")


@pytest.mark.parametrize("count", [0, 1, 64, 65])
def test_macro_count_limit(count):
    source = "version = 1\n[macros]\n" + "".join(
        macro_source([step()], name=f"m{index}").split("\n", 1)[1] for index in range(count)
    )
    if count <= 64:
        assert len(parse_macros(source).names) == count
    else:
        with pytest.raises(MacroError, match="64 macros"):
            parse_macros(source)


@pytest.mark.parametrize("count", [0, 1, 64, 65])
def test_step_count_limit(count):
    source = macro_source([step()] * count)
    if 1 <= count <= 64:
        assert len(parse_macros(source).get("example").steps) == count
    else:
        with pytest.raises(MacroError, match="1–64"):
            parse_macros(source)


@pytest.mark.parametrize("count", [0, 16, 17])
def test_parameter_count_limit(count):
    parameters = tuple(f"p{index}" for index in range(count))
    steps = [step("view", {"param": parameter}) for parameter in parameters] or [step()]
    source = macro_source(steps, parameters)
    if count <= 16:
        definition = parse_macros(source).get("example")
        assert len(definition.bind(("hex",) * count)) == max(1, count)
    else:
        with pytest.raises(MacroError, match="16 parameters"):
            parse_macros(source)


@pytest.mark.parametrize("character", ["x", "é"])
def test_literal_and_bound_argument_byte_limits(character):
    value = character * (MAX_ARGUMENT_BYTES // len(character.encode()))
    assert len(value.encode()) == MAX_ARGUMENT_BYTES
    registry = parse_macros(macro_source([step("memget", "ram", value)]))
    assert registry.get("example").bind(())[0].args[1] == value
    with pytest.raises(MacroError, match="16 KiB"):
        parse_macros(macro_source([step("memget", "ram", value + "x")]))
    definition = parse_macros(
        macro_source([step("memget", "ram", {"param": "file"})], ("file",))
    ).get("example")
    assert definition.bind((value,))[0].args[1] == value
    with pytest.raises(MacroError, match="16 KiB"):
        definition.bind((value + "x",))


@pytest.mark.parametrize("length", [1, 32, 33])
def test_macro_and_parameter_name_length(length):
    name = "a" * length
    source = macro_source([step("view", {"param": name})], (name,), name)
    if length <= 32:
        assert parse_macros(source).names == (name,)
    else:
        with pytest.raises(MacroError):
            parse_macros(source)


def test_interactive_and_macro_validation_share_typed_values():
    interactive = command_invocation(parse_command(':mset "RAM 0" "C:\\input file.hex"'))
    bound = (
        parse_macros(macro_source([step("mset", "RAM 0", "C:\\input file.hex")]))
        .get("example")
        .bind(())[0]
    )
    assert interactive == bound
    assert command_invocation(parse_command(":hex 61 62")).payload == b"ab"
    assert command_invocation(parse_command(":macro run example 'a b'")).args == (
        "run",
        "example",
        "a b",
    )
    assert not history_allowed(parse_command(":macro run example secret"))
    assert completion_candidates("macro ") == ["macro list", "macro show", "macro run"]
    assert completion_candidates("macro run e", ("example", "other")) == ["macro run example"]
    assert completion_candidates("macro run example secret", ("example",)) == []
