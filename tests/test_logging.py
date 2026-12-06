"""Filesystem isolation and structured-record contracts, without UART hardware."""

import asyncio
import errno
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

import juart.logging as logging_module
from juart.backends.base import Target
from juart.logging import JsonLogger


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def wait_disabled(logger):
    async with asyncio.timeout(3):
        while logger.active:
            await asyncio.sleep(0.005)


def install_stalled_worker(tmp_path, monkeypatch):
    worker = tmp_path / "stalled_worker.py"
    worker.write_text(
        "import json, sys, time\n"
        "file = open(sys.argv[1], 'x', encoding='utf-8')\n"
        "print(json.dumps({'kind': 'ready'}), flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(logging_module, "_WORKER_PATH", worker)


async def test_exclusive_creation_preserves_existing_file(tmp_path):
    path = tmp_path / "existing.jsonl"
    path.write_text("private existing content\n", encoding="utf-8")
    errors = []
    logger = JsonLogger(on_error=errors.append)
    with pytest.raises(FileExistsError):
        await logger.start(path)
    assert path.read_text(encoding="utf-8") == "private existing content\n"
    assert not logger.active
    assert "startup failed" in logger.error
    assert errors and "last_written=0" in errors[-1]
    assert (await logger.stop())["unwritten"] == 0
    assert logger._process is None


async def test_startup_error_names_errno_and_path_once(tmp_path):
    path = tmp_path / "existing.jsonl"
    path.write_text("", encoding="utf-8")
    logger = JsonLogger()
    with pytest.raises(FileExistsError) as raised:
        await logger.start(path)
    expected = FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
    assert str(raised.value) == str(expected)
    assert raised.value.filename == str(path)
    assert logger.error == f"log startup failed: {expected}"
    await logger.stop()


@pytest.mark.parametrize("kind", ["missing_parent", "directory", "empty", "nul"])
async def test_invalid_paths_do_not_activate_logging(tmp_path, kind):
    path = {
        "missing_parent": tmp_path / "absent" / "file.jsonl",
        "directory": tmp_path,
        "empty": "",
        "nul": "bad\x00path",
    }[kind]
    logger = JsonLogger()
    with pytest.raises((OSError, ValueError)):
        await logger.start(path)
    assert not logger.active
    assert logger._process is None
    assert logger.error
    await logger.stop()


async def test_structured_contents_order_utc_and_partial_acceptance(tmp_path):
    # A path has already been parsed by commands; spaces are not re-tokenized.
    path = tmp_path / "log with spaces.jsonl"
    logger = JsonLogger()
    identity = {"driver": "quartus", "target": Target("USB-Blaster", 1, 0)}
    await logger.start(path)
    logger.emit("state", state="CONNECTED", code="connected", **identity)
    logger.emit("tx", data="0061FF", **identity)
    logger.emit("rx", data="0d1b00", **identity)
    logger.emit("send_result", requested=10, accepted=3, uncertain=True, **identity)
    result = await logger.stop()
    assert result == {"last_written": 4, "unwritten": 0, "error": None}
    content = records(path)
    assert [record["sequence"] for record in content] == [1, 2, 3, 4]
    assert [record["event"] for record in content] == ["state", "tx", "rx", "send_result"]
    for record in content:
        assert record["timestamp"].endswith("Z")
        assert datetime.fromisoformat(record["timestamp"]).utcoffset().total_seconds() == 0
        assert record["driver"] == "quartus"
        assert record["target"] == {"cable": "USB-Blaster", "device": 1, "instance": 0}
    assert content[1]["data"] == "0061ff"
    assert content[2]["data"] == "0d1b00"
    assert {key: content[3][key] for key in ("requested", "accepted", "uncertain")} == {
        "requested": 10,
        "accepted": 3,
        "uncertain": True,
    }
    assert set(content[3]) == {
        "timestamp",
        "sequence",
        "event",
        "driver",
        "target",
        "requested",
        "accepted",
        "uncertain",
    }
    assert await logger.stop() == result


async def test_start_while_active_preserves_original_recording(tmp_path):
    logger = JsonLogger()
    first, second = tmp_path / "first", tmp_path / "second"
    await logger.start(first)
    process = logger._process
    with pytest.raises(ValueError, match="already active"):
        await logger.start(second)
    assert logger.active
    assert logger._process is process
    assert not second.exists()
    logger.emit("rx", data="ab")
    assert (await logger.stop())["last_written"] == 1
    assert records(first)[0]["data"] == "ab"


async def test_sequence_survives_stop_restart_and_inactive_emits(tmp_path):
    logger = JsonLogger()
    logger.emit("rx", data="00")
    for index in range(3):
        path = tmp_path / f"log-{index}"
        await logger.start(path)
        logger.emit("rx", data="ff")
        result = await logger.stop()
        assert result["last_written"] == index + 1
        assert result["unwritten"] == 0
        assert records(path)[0]["sequence"] == index + 1
        logger.emit("rx", data="00")


@pytest.mark.parametrize(
    ("event", "fields"),
    [
        ("shell", {"command": "secret shell command"}),
        ("state", {"state": "CONNECTED", "editor": "secret editor"}),
        ("state", {"state": "ERROR", "error": "secret arbitrary exception"}),
        ("state", {"state": "ERROR", "code": "secret arbitrary exception"}),
        ("rx", {"data": "not hex"}),
        ("rx", {"data": "a"}),
        ("send_result", {"requested": 1, "accepted": 2, "uncertain": False}),
        ("send_result", {"requested": True, "accepted": 0, "uncertain": False}),
        ("state", {"target": {"history": "secret history"}}),
    ],
)
async def test_disallowed_content_disables_logger_without_leaking(tmp_path, event, fields):
    path = tmp_path / "private.jsonl"
    errors = []
    logger = JsonLogger(on_error=errors.append)
    await logger.start(path)
    logger.emit(event, **fields)
    assert not logger.active
    result = await logger.stop()
    assert "invalid log record" in result["error"]
    assert result["last_written"] == 0
    assert path.read_text(encoding="utf-8") == ""
    assert errors
    assert all("secret" not in error for error in errors)


async def test_disk_failure_reports_only_acknowledged_records(tmp_path, monkeypatch):
    worker = tmp_path / "failing_worker.py"
    actual_worker = str(logging_module._WORKER_PATH)
    worker.write_text(
        "import runpy, sys\n"
        f"run = runpy.run_path({actual_worker!r})['run']\n"
        "class FailAfterOne:\n"
        "    def __init__(self, *args, **kwargs):\n"
        "        self.file = open(*args, **kwargs)\n"
        "        self.writes = 0\n"
        "    def write(self, data):\n"
        "        if self.writes:\n"
        "            raise OSError(28, 'injected disk full')\n"
        "        self.writes += 1\n"
        "        return self.file.write(data)\n"
        "    def flush(self): self.file.flush()\n"
        "    def close(self): self.file.close()\n"
        "raise SystemExit(run(sys.argv[1], sys.stdin, sys.stdout, opener=FailAfterOne))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(logging_module, "_WORKER_PATH", worker)
    errors = []
    logger = JsonLogger(on_error=errors.append)
    path = tmp_path / "disk.jsonl"
    await logger.start(path)
    logger.emit("tx", data="11")
    logger.emit("tx", data="22")
    await wait_disabled(logger)
    result = await logger.stop()
    assert result["last_written"] == 1
    assert result["unwritten"] == 1
    assert "injected disk full" in result["error"]
    assert "last_written=1" in errors[0]
    content = records(path)
    assert content[0]["data"] == "11"
    assert len(content) == 1
    assert logger._process is None
    # An error does not poison a subsequent explicitly started recording.
    monkeypatch.setattr(logging_module, "_WORKER_PATH", Path(actual_worker))
    await logger.start(tmp_path / "recovered")
    logger.emit("rx", data="33")
    assert await logger.stop() == {"last_written": 3, "unwritten": 0, "error": None}


async def test_overflow_is_nonblocking_bounded_and_accounts_for_rejected_record(
    tmp_path, monkeypatch
):
    install_stalled_worker(tmp_path, monkeypatch)
    errors = []
    logger = JsonLogger(max_queue=1, shutdown_timeout=0.25, on_error=errors.append)
    await logger.start(tmp_path / "overflow")
    process = logger._process
    start = time.monotonic()
    logger.emit("rx", data="aa")
    logger.emit("rx", data="bb")
    assert time.monotonic() - start < 0.1
    assert not logger.active
    assert len(logger._pending) == 1
    assert "overflow" in logger.error
    result = await logger.stop()
    assert time.monotonic() - start < 1.5
    assert result["unwritten"] == 2
    assert result["last_written"] == 0
    assert "overflow" in result["error"]
    assert process.returncode is not None
    assert any("unwritten=2" in error for error in errors)


async def test_stop_kills_reaps_blocked_filesystem_worker(tmp_path, monkeypatch):
    install_stalled_worker(tmp_path, monkeypatch)
    logger = JsonLogger(shutdown_timeout=0.25)
    await logger.start(tmp_path / "stalled")
    process = logger._process
    logger.emit("tx", data="01" * 4096)
    started = time.monotonic()
    result = await logger.stop()
    assert time.monotonic() - started < 1.5
    assert "shutdown timed out" in result["error"]
    assert result["unwritten"] == 1
    assert process.returncode is not None
    assert logger._process is None
    assert logger._writer is None
    assert logger._reader is None


async def test_startup_failure_and_hung_startup_are_bounded(tmp_path, monkeypatch):
    worker = tmp_path / "no_ack_worker.py"
    worker.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(logging_module, "_WORKER_PATH", worker)
    errors = []
    logger = JsonLogger(shutdown_timeout=0.25, on_error=errors.append)
    started = time.monotonic()
    with pytest.raises(OSError, match="startup timed out"):
        await logger.start(tmp_path / "never_opened")
    assert time.monotonic() - started < 1.5
    assert not logger.active
    assert logger._process is None
    assert logger.error
    assert errors
    assert not (tmp_path / "never_opened").exists()
    await logger.stop()


async def test_callback_failure_cannot_escape_emit_or_stop(tmp_path):
    def broken_callback(message):
        raise RuntimeError("diagnostic consumer failed")

    logger = JsonLogger(max_queue=1, on_error=broken_callback)
    await logger.start(tmp_path / "callback")
    logger.emit("rx", data="00")
    logger.emit("rx", data="01")
    result = await logger.stop()
    assert "overflow" in result["error"]
    assert result["unwritten"] >= 1


async def test_outstanding_unacknowledged_records_count_toward_bound(tmp_path, monkeypatch):
    install_stalled_worker(tmp_path, monkeypatch)
    logger = JsonLogger(max_queue=1, shutdown_timeout=0.25)
    await logger.start(tmp_path / "unacknowledged")
    logger.emit("rx", data="01")
    # The pipe accepts this tiny record, so the application queue empties. It
    # must still consume capacity until the child acknowledges the file flush.
    async with asyncio.timeout(1):
        while not logger._queue.empty():
            await asyncio.sleep(0.005)
    logger.emit("rx", data="02")
    assert not logger.active
    assert "overflow" in logger.error
    assert (await logger.stop())["unwritten"] == 2


async def test_immediate_restart_after_overflow_does_not_stop_new_log(tmp_path):
    logger = JsonLogger(max_queue=1)
    await logger.start(tmp_path / "overflow-first")
    logger.emit("rx", data="01")
    logger.emit("rx", data="02")
    assert not logger.active
    await logger.start(tmp_path / "overflow-restarted")
    await asyncio.sleep(0.02)
    assert logger.active
    logger.emit("rx", data="03")
    result = await logger.stop()
    assert result == {"last_written": 3, "unwritten": 0, "error": None}


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_invalid_queue_bounds(value):
    with pytest.raises(ValueError):
        JsonLogger(max_queue=value)


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_invalid_deadlines(value):
    with pytest.raises(ValueError):
        JsonLogger(shutdown_timeout=value)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions and signals")
async def test_worker_is_outside_the_terminal_signal_group_and_ignores_interrupt(tmp_path):
    path = tmp_path / "interrupted.jsonl"
    logger = JsonLogger()
    await logger.start(path)
    try:
        pid = logger._process.pid
        # Terminal-generated signals reach only the foreground group of this session.
        assert os.getsid(pid) != os.getsid(0)
        assert os.getpgid(pid) != os.getpgrp()
        os.kill(pid, signal.SIGINT)
        logger.emit("rx", data="01")
        async with asyncio.timeout(3):
            while logger.last_written != 1 and logger.active:
                await asyncio.sleep(0.005)
    finally:
        result = await logger.stop()
    assert result == {"last_written": 1, "unwritten": 0, "error": None}
    assert records(path)[0]["data"] == "01"


def test_worker_ends_when_the_parent_pipe_closes(tmp_path):
    path = tmp_path / "orphaned.jsonl"
    process = subprocess.Popen(
        [sys.executable, "-u", str(logging_module._WORKER_PATH), str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert json.loads(process.stdout.readline()) == {"kind": "ready"}
        if hasattr(signal, "SIGINT") and sys.platform != "win32":
            process.send_signal(signal.SIGINT)
        process.stdin.close()
        assert process.wait(timeout=10) == 0
        assert json.loads(process.stdout.readline()) == {"kind": "closed"}
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()
    assert path.read_text(encoding="utf-8") == ""
