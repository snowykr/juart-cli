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
    "memeset",
    "memget",
    "quit",
    "reconnect",
    "status",
    "view",
)
NO_ARGUMENTS = frozenset(COMMANDS) - {"!", "hex", "log", "view", "memeset", "memget"}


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
    if not instance or not filename or any(ord(c) < 32 for c in instance + filename):
        raise ValueError("Memory arguments must be nonempty and contain no control characters.")
    if any(character in instance for character in "*?[]\\"):
        raise ValueError("Use an exact memory instance name, not a wildcard pattern.")
    return instance, filename


def completion_candidates(text: str) -> list[str]:
    """Return complete command prefixes, not filesystem or history contents."""
    if not text or not any(character.isspace() for character in text):
        names = (*COMMANDS, *ALIASES)
        return sorted(name for name in names if name.startswith(text))
    parts = text.split()
    name = ALIASES.get(parts[0], parts[0]) if parts else ""
    if name not in {"view", "log"}:
        return []
    prefix = parts[1] if len(parts) == 2 and not text[-1].isspace() else ""
    if len(parts) > 2 or (len(parts) == 2 and text[-1].isspace()):
        return []
    choices = ("text", "hex") if name == "view" else ("start", "stop")
    return [f"{parts[0]} {choice}" for choice in choices if choice.startswith(prefix)]


def complete_command(text: str) -> tuple[str, list[str]]:
    candidates = completion_candidates(text)
    if not candidates:
        return text, []
    completed = commonprefix(candidates)
    if len(candidates) == 1 and " " not in completed:
        completed += " "
    return completed, candidates


def history_allowed(command: ParsedCommand) -> bool:
    return bool(command.name) and command.name not in {"!", "hex", "log", "memeset", "memget"}
