"""Pure immutable, explicitly loaded command macros; no transport or shell access."""

import os
import re
import tomllib
from dataclasses import dataclass

from .commands import ALIASES, COMMANDS, NO_ARGUMENTS, CommandInvocation, validate_invocation

MAX_FILE_BYTES = 256 * 1024
MAX_MACROS = 64
MAX_STEPS = 64
MAX_PARAMETERS = 16
MAX_ARGUMENT_BYTES = 16 * 1024
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")


class MacroError(ValueError):
    """File, schema or parameter binding error, safe to report before connecting."""


def _name(value, label: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise MacroError(f"Invalid {label}; use [a-z][a-z0-9_-]{{0,31}}.")
    return value


def _argument(value) -> str:
    if not isinstance(value, str):
        raise MacroError("Macro arguments must be strings or parameter references.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise MacroError("Macro arguments must be valid UTF-8.") from error
    if size > MAX_ARGUMENT_BYTES:
        raise MacroError("Macro argument exceeds 16 KiB.")
    if any(character in value for character in "\x00\r\n"):
        raise MacroError("Macro arguments must be a single line without NUL.")
    return value


@dataclass(frozen=True)
class ParameterReference:
    name: str


@dataclass(frozen=True)
class MacroStep:
    command: str
    args: tuple[str | ParameterReference, ...]


@dataclass(frozen=True)
class MacroDefinition:
    name: str
    parameters: tuple[str, ...]
    steps: tuple[MacroStep, ...]

    def bind(self, arguments: tuple[str, ...]) -> tuple[CommandInvocation, ...]:
        if len(arguments) != len(self.parameters):
            raise MacroError(f"Macro {self.name} requires {len(self.parameters)} argument(s).")
        values = dict(zip(self.parameters, (_argument(value) for value in arguments), strict=True))
        invocations = []
        for index, step in enumerate(self.steps, 1):
            args = tuple(
                values[arg.name] if isinstance(arg, ParameterReference) else arg
                for arg in step.args
            )
            try:
                invocation = validate_invocation(step.command, args)
                if invocation.name in {"!", "quit", "macro"}:
                    raise ValueError("Shell, quit and nested macro commands are forbidden.")
                invocations.append(invocation)
            except ValueError as error:
                raise MacroError(
                    f"Macro {self.name} step {index} ({step.command}): {error}"
                ) from error
        return tuple(invocations)


@dataclass(frozen=True)
class MacroRegistry:
    definitions: tuple[MacroDefinition, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(definition.name for definition in self.definitions)

    def get(self, name: str) -> MacroDefinition | None:
        return next(
            (definition for definition in self.definitions if definition.name == name), None
        )


def _fields(value, expected: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise MacroError(f"{label} requires exactly: {', '.join(sorted(expected))}.")
    return value


def _validate_step(step: MacroStep) -> None:
    """Validate known literal values and shapes; referenced values are checked on binding."""
    args = step.args
    count = len(args)
    name = step.command
    if name in NO_ARGUMENTS:
        valid = count == 0
    elif name in {"hex", "view"}:
        valid = count == 1
    elif name in {"memeset", "memget"}:
        valid = count == 2
    elif name == "log":
        valid = count in {1, 2}
    else:
        valid = False
    if not valid:
        raise MacroError(f"Invalid argument shape for :{name}.")
    # Check each literal using a valid representative for unresolved arguments.
    samples = {
        "hex": ("00",),
        "view": ("text",),
        "memeset": ("memory", "file"),
        "memget": ("memory", "file"),
        "log": ("stop",) if count == 1 else ("start", "file"),
    }
    bound = tuple(
        arg if isinstance(arg, str) else samples[name][index] for index, arg in enumerate(args)
    )
    try:
        validate_invocation(name, bound)
    except ValueError as error:
        raise MacroError(str(error)) from error


def parse_macros(source: str | bytes) -> MacroRegistry:
    try:
        raw = source.encode("utf-8") if isinstance(source, str) else source
        if len(raw) > MAX_FILE_BYTES:
            raise MacroError("Macro file exceeds 256 KiB.")
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError, RecursionError) as error:
        raise MacroError(f"Invalid macro TOML: {error}") from error
    _fields(document, {"version", "macros"}, "Macro file")
    if type(document["version"]) is not int or document["version"] != 1:
        raise MacroError("Macro file version must be 1.")
    macros = document["macros"]
    if not isinstance(macros, dict) or len(macros) > MAX_MACROS:
        raise MacroError("Macro file must contain at most 64 macros.")
    definitions = []
    for name, body in macros.items():
        _name(name, "macro name")
        _fields(body, {"parameters", "steps"}, f"Macro {name}")
        parameters = body["parameters"]
        if not isinstance(parameters, list) or len(parameters) > MAX_PARAMETERS:
            raise MacroError(f"Macro {name} accepts at most 16 parameters.")
        parameters = tuple(_name(value, "parameter name") for value in parameters)
        if len(set(parameters)) != len(parameters):
            raise MacroError(f"Macro {name} has duplicate parameters.")
        steps = body["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            raise MacroError(f"Macro {name} requires 1–64 steps.")
        parsed_steps = []
        used = set()
        for index, body in enumerate(steps, 1):
            _fields(body, {"command", "args"}, f"Macro {name} step {index}")
            command = body["command"]
            if not isinstance(command, str):
                raise MacroError("Macro command must be a literal command name.")
            command = ALIASES.get(command, command)
            if command not in COMMANDS:
                raise MacroError("Unknown macro command.")
            if command in {"!", "quit", "macro"}:
                raise MacroError("Shell, quit and nested macro commands are forbidden.")
            if not isinstance(body["args"], list):
                raise MacroError("Macro step args must be an array.")
            args = []
            for arg in body["args"]:
                if isinstance(arg, dict):
                    _fields(arg, {"param"}, "Parameter reference")
                    parameter = _name(arg["param"], "parameter reference")
                    if parameter not in parameters:
                        raise MacroError(f"Macro {name} references an undeclared parameter.")
                    used.add(parameter)
                    args.append(ParameterReference(parameter))
                else:
                    args.append(_argument(arg))
            step = MacroStep(command, tuple(args))
            _validate_step(step)
            parsed_steps.append(step)
        if used != set(parameters):
            raise MacroError(f"Macro {name} has unused parameters.")
        definitions.append(MacroDefinition(name, parameters, tuple(parsed_steps)))
    return MacroRegistry(tuple(definitions))


def load_macros(path: str | os.PathLike[str]) -> MacroRegistry:
    try:
        with open(path, "rb") as stream:
            source = stream.read(MAX_FILE_BYTES + 1)
    except OSError as error:
        raise MacroError(f"Cannot read macro file: {error}") from error
    return parse_macros(source)
