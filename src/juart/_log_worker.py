"""Isolated JSONL writer; blocking filesystem operations never run in the UI process."""

import errno
import json
import signal
import sys


def _reply(stream, **message):
    stream.write(json.dumps(message, ensure_ascii=True) + "\n")
    stream.flush()


def run(path, source, replies, *, opener=open):
    """Serve the private pipe protocol, acknowledging only flushed records."""
    try:
        output = opener(path, "x", encoding="utf-8", newline="\n")
    except (OSError, ValueError) as exc:
        _reply(
            replies,
            kind="startup_error",
            errno=getattr(exc, "errno", None),
            # The parent rebuilds the exception; str(exc) would repeat errno and path.
            message=getattr(exc, "strerror", None) or str(exc),
            invalid=isinstance(exc, ValueError),
        )
        return 1
    _reply(replies, kind="ready")
    try:
        for line in source:
            message = json.loads(line)
            if message["kind"] == "stop":
                break
            record = message["record"]
            output.write(json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n")
            output.flush()
            _reply(replies, kind="written", sequence=record["sequence"])
        output.flush()
        output.close()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _reply(replies, kind="error", message=str(exc), errno=getattr(exc, "errno", errno.EIO))
        # close() itself may block on a damaged filesystem. The parent still owns
        # the finite deadline and can kill this process after receiving the error.
        try:
            output.close()
        except (OSError, ValueError):
            pass
        return 1
    _reply(replies, kind="closed")
    return 0


def ignore_interrupts():
    """Only the parent ends this process: by a stop message or by closing stdin."""
    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)


if __name__ == "__main__":
    ignore_interrupts()
    raise SystemExit(run(sys.argv[1], sys.stdin, sys.stdout))
