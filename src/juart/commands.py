"""Pure command parsing and completion, with no transport or shell side effects."""

import re
from dataclasses import dataclass
from os.path import commonprefix

MAX_PAYLOAD = 4096
ALIASES = {
    "c": "connect",
    "d": "disconnect",
    "r": "reconnect",
    "q": "quit",
    "s": "status",
    "i": "info",
    "h": "help",
    "mset": "memeset",
    "memset": "memeset",
    "mget": "memget",
}
COMMANDS = (
    "!",
    "buffer",
    "connect",
    "direct",
    "disconnect",
    "help",
    "hex",
    "info",
    "log",
    "macro",
    "memeset",
    "memget",
    "quit",
    "reconnect",
    "status",
    "view",
)
NO_ARGUMENTS = frozenset(COMMANDS) - {"!", "hex", "log", "macro", "view", "memeset", "memget"}


@dataclass(frozen=True)
class CommandResult:
    ok: bool = True
    exit_requested: bool = False
    shell_requested: bool = False
    shell_command: str | None = None


@dataclass(frozen=True)
class ParsedCommand:
    name: str
    argument: str = ""


def _printable(token: str, limit: int = 32) -> str:
    """Echo user text in a message without control or non-ASCII characters."""
    shown = "".join(
        character
        if " " <= character <= "~"
        else f"\\x{ord(character):02X}"
        if ord(character) <= 0xFF
        else f"\\u{ord(character):04X}"
        for character in token[:limit]
    )
    return shown + ("..." if len(token) > limit else "")


def parse_command(line: str) -> ParsedCommand:
    """Keep shell arguments verbatim, including quoting and Windows backslashes."""
    if any(character in line for character in "\x00\r\n"):
        raise ValueError("Commands must be a single line without NUL.")
    text = line.lstrip()
    if text.startswith(":"):
        text = text[1:].lstrip()
    if not text:
        return ParsedCommand("")
    if text.startswith("!"):
        return ParsedCommand("!", text[1:].lstrip())
    parts = text.strip().split(None, 1)
    name = ALIASES.get(parts[0], parts[0])
    if name not in COMMANDS:
        raise ValueError(
            f"Unknown command: {_printable(parts[0])}. Use :help for available commands."
        )
    argument = parts[1] if len(parts) == 2 else ""
    if name in NO_ARGUMENTS and argument:
        raise ValueError(f":{name} does not accept arguments.")
    return ParsedCommand(name, argument)


def parse_hex(argument: str) -> bytes:
    text = argument.strip(" ")
    if not re.fullmatch(r"[0-9a-fA-F]{2}(?: +[0-9a-fA-F]{2})*", text):
        raise ValueError("HEX requires 1–4096 space-separated two-digit byte pairs.")
    pairs = text.split()
    if len(pairs) > MAX_PAYLOAD:
        raise ValueError("HEX payload exceeds 4096 bytes.")
    return bytes(int(pair, 16) for pair in pairs)


def parse_log(argument: str) -> tuple[str, str | None]:
    parts = argument.split(None, 1)
    if parts == ["stop"]:
        return "stop", None
    if len(parts) != 2 or parts[0] != "start":
        raise ValueError("Use :log start <path> or :log stop.")
    path = parts[1].strip()
    if path.startswith(("'", '"')):
        quote = path[0]
        end = path.find(quote, 1)
        if end == -1 or path[end + 1 :].strip():
            raise ValueError("Log start requires exactly one quoted or unquoted path.")
        path = path[1:end]
    elif any(character.isspace() or character in "\"'" for character in path):
        raise ValueError("Quote log paths containing spaces.")
    if not path or any(character in path for character in "\x00\r\n"):
        raise ValueError("Log path must not be empty or contain control separators.")
    return "start", path


def parse_memory(argument: str) -> tuple[str, str]:
    """Parse two optionally quoted arguments without interpreting Windows backslashes."""
    token = r"""(?:"([^"]*)"|'([^']*)'|([^\s"']+))"""
    match = re.fullmatch(rf"\s*{token}\s+{token}\s*", argument)
    if match is None:
        raise ValueError("Memory commands require <instance_name> <file_name>; quote spaces.")
    groups = match.groups()
    instance, filename = (
        next(value for value in values if value is not None) for values in (groups[:3], groups[3:])
    )
    validate_memory(instance, filename)
    return instance, filename


def validate_memory(instance: str, filename: str) -> None:
    if not instance or not filename or any(ord(c) < 32 for c in instance + filename):
        raise ValueError("Memory arguments must be nonempty and contain no control characters.")
    if any(character in instance for character in "*?[]\\"):
        raise ValueError("Use an exact memory instance name, not a wildcard pattern.")


@dataclass(frozen=True)
class CommandInvocation:
    """Validated arguments, never serialized back into command text."""

    name: str
    args: tuple[str, ...] = ()
    payload: bytes | None = None


def tokenize_arguments(text: str) -> tuple[str, ...]:
    """Whole-token quotes, literal backslashes, and no concatenated fragments."""
    if any(character in text for character in "\x00\r\n"):
        raise ValueError("Arguments must be a single line without NUL.")
    values = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        start = position
        if text[position] in "\"'":
            quote = text[position]
            end = text.find(quote, position + 1)
            if end == -1:
                raise ValueError("Unmatched argument quote.")
            values.append(text[position + 1 : end])
            position = end + 1
            if position < len(text) and not text[position].isspace():
                raise ValueError("Quotes must surround a whole argument.")
        else:
            while position < len(text) and not text[position].isspace():
                if text[position] in "\"'":
                    raise ValueError("Quotes must surround a whole argument.")
                position += 1
            values.append(text[start:position])
    return tuple(values)


def validate_invocation(name: str, args: tuple[str, ...]) -> CommandInvocation:
    """Shared static validation for interactive commands and bound macro steps."""
    name = ALIASES.get(name, name)
    if name not in COMMANDS:
        raise ValueError(f"Unknown command: {_printable(name)}.")
    if any(not isinstance(value, str) for value in args):
        raise ValueError("Command arguments must be strings.")
    if any(any(character in value for character in "\x00\r\n") for value in args):
        raise ValueError("Arguments must be a single line without NUL.")
    if name in NO_ARGUMENTS:
        if args:
            raise ValueError(f":{name} does not accept arguments.")
    elif name == "hex":
        if len(args) != 1:
            raise ValueError("HEX requires one byte-pair argument.")
        return CommandInvocation(name, args, parse_hex(args[0]))
    elif name in {"memeset", "memget"}:
        if len(args) != 2:
            raise ValueError("Memory commands require <instance_name> <file_name>.")
        validate_memory(*args)
    elif name == "view":
        if len(args) != 1 or args[0] not in {"text", "hex"}:
            raise ValueError("Use :view text or :view hex.")
    elif name == "log":
        if args != ("stop",) and not (len(args) == 2 and args[0] == "start" and args[1]):
            raise ValueError("Use :log start <path> or :log stop.")
    elif name == "!":
        if len(args) > 1:
            raise ValueError("Shell requires one verbatim argument.")
    elif name == "macro":
        if not args or not (
            args == ("list",)
            or (len(args) == 2 and args[0] == "show")
            or (len(args) >= 2 and args[0] == "run")
        ):
            raise ValueError("Use :macro list, :macro show NAME or :macro run NAME [ARG ...].")
    return CommandInvocation(name, args)


def command_invocation(parsed: ParsedCommand) -> CommandInvocation:
    name, argument = parsed.name, parsed.argument
    if name in {"memeset", "memget"}:
        args = parse_memory(argument)
    elif name == "log":
        action, path = parse_log(argument)
        args = (action,) if path is None else (action, path)
    elif name == "macro":
        args = tokenize_arguments(argument)
    elif name in {"view", "hex"}:
        args = (argument,)
    elif name == "!":
        args = (argument,) if argument else ()
    else:
        args = ()
    return validate_invocation(name, args)


def completion_candidates(text: str, macro_names: tuple[str, ...] = ()) -> list[str]:
    """Return complete command prefixes, not filesystem or history contents."""
    if not text or not any(character.isspace() for character in text):
        names = (*COMMANDS, *ALIASES)
        return sorted(name for name in names if name.startswith(text))
    parts = text.split()
    name = ALIASES.get(parts[0], parts[0]) if parts else ""
    if name == "macro":
        if len(parts) <= 2 and not (len(parts) == 2 and text[-1].isspace()):
            prefix = parts[1] if len(parts) == 2 else ""
            return [
                f"macro {choice}" for choice in ("list", "show", "run") if choice.startswith(prefix)
            ]
        if len(parts) in {2, 3} and parts[1] in {"show", "run"}:
            prefix = parts[2] if len(parts) == 3 and not text[-1].isspace() else ""
            if len(parts) == 3 and text[-1].isspace():
                return []
            return [f"macro {parts[1]} {name}" for name in macro_names if name.startswith(prefix)]
        return []
    if name not in {"view", "log"}:
        return []
    prefix = parts[1] if len(parts) == 2 and not text[-1].isspace() else ""
    if len(parts) > 2 or (len(parts) == 2 and text[-1].isspace()):
        return []
    choices = ("text", "hex") if name == "view" else ("start", "stop")
    return [f"{parts[0]} {choice}" for choice in choices if choice.startswith(prefix)]


def complete_command(text: str, macro_names: tuple[str, ...] = ()) -> tuple[str, list[str]]:
    candidates = completion_candidates(text, macro_names)
    if not candidates:
        return text, []
    completed = commonprefix(candidates)
    if len(candidates) == 1 and " " not in completed:
        completed += " "
    return completed, candidates


def history_allowed(command: ParsedCommand) -> bool:
    return bool(command.name) and command.name not in {
        "!",
        "hex",
        "log",
        "macro",
        "memeset",
        "memget",
    }
