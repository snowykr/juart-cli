import asyncio
import os
import shutil
import signal
import sys
from types import SimpleNamespace

import pytest

from juart.shell import ShellError, resolve_shell, run_shell, shell_argv


@pytest.mark.parametrize(
    ("executable", "flag"),
    [
        ("cmd.exe", "/c"),
        ("powershell.exe", "-Command"),
        ("pwsh", "-Command"),
        ("/bin/bash", "-c"),
        (r"C:\Program Files\Git\bin\bash.exe", "-c"),
    ],
)
def test_command_text_preserves_case_quotes_and_metacharacters(executable, flag):
    command = 'printf "%s" "Hello A & B"'
    args = shell_argv(executable, command)
    assert args[-2:] == [flag, command]
    assert args[0] == executable
    assert shell_argv(executable, None) == [executable]


@pytest.mark.parametrize("failure", [False, True])
def test_windows_child_console_signal_scope_restores_parent_handler(monkeypatch, failure):
    from contextlib import nullcontext

    from juart import shell

    # Select only this module's Windows branch; keep the host os module intact.
    monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
    original = signal.getsignal(signal.SIGINT)
    expected = pytest.raises(RuntimeError, match="child failed") if failure else nullcontext()
    with expected:
        with shell.child_console_signals():
            handler = signal.getsignal(signal.SIGINT)
            assert callable(handler) and handler is not original
            signal.raise_signal(signal.SIGINT)
            if failure:
                raise RuntimeError("child failed")
    assert signal.getsignal(signal.SIGINT) is original


@pytest.mark.parametrize("executable", ["/bin/csh", "/usr/local/bin/tcsh"])
def test_c_shells_take_command_text_with_dash_c(executable):
    assert shell_argv(executable, "echo ok") == [executable, "-c", "echo ok"]
    assert shell_argv(executable, None) == [executable]


@pytest.mark.parametrize("executable", ["/opt/homebrew/bin/nu", "/usr/bin/xonsh", "mksh"])
def test_unknown_posix_shell_opens_itself_and_runs_commands_with_sh(monkeypatch, executable):
    from juart import shell

    monkeypatch.setattr(shell, "os", SimpleNamespace(name="posix"))
    command = 'printf "%s" "Hello A & B"'
    assert shell_argv(executable, command) == ["/bin/sh", "-c", command]
    assert shell_argv(executable, None) == [executable]


def test_unknown_windows_shell_is_configuration_error(monkeypatch):
    from juart import shell

    monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
    for command in ("echo ok", None, ""):
        with pytest.raises(ShellError, match=r"Unsupported.*--shell"):
            shell_argv(r"C:\Tools\unrecognized-shell.exe", command)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell selection")
async def test_unknown_posix_login_shell_resolves_and_runs_commands(tmp_path, monkeypatch):
    login_shell = tmp_path / "nu"
    login_shell.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    login_shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(login_shell))
    executable = resolve_shell()
    assert executable == str(login_shell)
    assert await run_shell("exit 7", executable) == 7
    assert await run_shell(None, executable) == 99


def test_missing_shell_is_explicit(monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    monkeypatch.delenv("COMSPEC", raising=False)
    with pytest.raises(ShellError, match="--shell"):
        resolve_shell()
    with pytest.raises(ShellError, match=r"not found.*--shell"):
        resolve_shell("juart-shell-does-not-exist")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell integration")
async def test_real_shell_preserves_exit_status():
    assert await run_shell("exit 7", resolve_shell("sh")) == 7


async def test_windows_cmd_launch_uses_raw_script_and_explicit_executable(monkeypatch):
    from juart import shell

    launched = []

    class Process:
        def __init__(self, command_line, *, executable):
            launched.append((command_line, executable))

        def poll(self):
            return 7

    monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(shell.subprocess, "Popen", Process)
    executable = r"C:\Shell Directory\cmd.exe"
    command = '"C:\\Program Files\\tool.exe" "Hello A & B"'
    original = signal.getsignal(signal.SIGINT)
    assert await run_shell(command, executable) == 7
    assert launched == [(f'"{executable}" /d /s /c "{command}"', executable)]
    assert signal.getsignal(signal.SIGINT) is original


@pytest.mark.parametrize(
    ("executable", "command"),
    [
        ("cmd.exe", None),
        ("powershell.exe", 'Write-Output "Hello A & B"'),
        ("pwsh", 'Write-Output "Hello A & B"'),
        ("/bin/sh", 'printf "%s" "Hello A & B"'),
    ],
)
async def test_other_shell_launches_keep_argv(monkeypatch, executable, command):
    from juart import shell

    launched = []

    class Process:
        async def wait(self):
            return 7

    async def create_process(*args):
        launched.append(args)
        return Process()

    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", create_process)
    assert await run_shell(command, executable) == 7
    assert launched == [tuple(shell_argv(executable, command))]


async def test_windows_cmd_start_failure_restores_parent_handler(monkeypatch):
    from juart import shell

    def fail_start(*args, **kwargs):
        raise OSError("cannot start child")

    monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(shell.subprocess, "Popen", fail_start)
    original = signal.getsignal(signal.SIGINT)
    with pytest.raises(ShellError, match="Cannot start shell: cannot start child"):
        await run_shell('echo "Hello A & B"', "cmd.exe")
    assert signal.getsignal(signal.SIGINT) is original


@pytest.mark.parametrize("raw_cmd", [False, True])
@pytest.mark.parametrize("reaped_by", ["terminate", "kill", None])
async def test_shell_cancellation_cleanup_is_bounded(monkeypatch, raw_cmd, reaped_by):
    from juart import shell

    entered = asyncio.Event()
    exited = asyncio.Event()
    calls = []
    timeouts = []
    original_wait_for = asyncio.wait_for
    original_handler = signal.getsignal(signal.SIGINT)

    class Process:
        returncode = None

        def __init__(self, *args, **kwargs):
            pass

        async def wait(self):
            entered.set()
            await exited.wait()
            return self.returncode

        def poll(self):
            entered.set()
            return self.returncode

        def terminate(self):
            calls.append("terminate")
            if reaped_by == "terminate":
                self.returncode = -15
                exited.set()

        def kill(self):
            calls.append("kill")
            if reaped_by == "kill":
                self.returncode = -9
                exited.set()

    async def create_process(*args):
        return Process()

    async def bounded_wait(awaitable, *, timeout):
        timeouts.append(timeout)
        return await original_wait_for(awaitable, timeout=0.01)

    monkeypatch.setattr(shell.asyncio, "wait_for", bounded_wait)
    if raw_cmd:
        monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(shell.subprocess, "Popen", Process)
        executable = "cmd.exe"
    else:
        monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", create_process)
        executable = "sh"
    task = asyncio.create_task(run_shell("ignored", executable))
    await original_wait_for(entered.wait(), timeout=1)
    task.cancel()
    expected = TimeoutError if reaped_by is None else asyncio.CancelledError
    with pytest.raises(expected):
        await original_wait_for(task, timeout=1)
    assert calls == (["terminate"] if reaped_by == "terminate" else ["terminate", "kill"])
    assert timeouts == ([2.0] if reaped_by == "terminate" else [2.0, 2.0])
    assert signal.getsignal(signal.SIGINT) is original_handler


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell integration")
async def test_real_windows_shell_exit_status():
    assert await run_shell("exit /b 7", resolve_shell(os.environ["COMSPEC"])) == 7


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell integration")
@pytest.mark.parametrize("text", ['"Hello A & B"', '"MiXeD quoted text"'])
async def test_real_windows_cmd_preserves_quoted_content(tmp_path, text):
    output = tmp_path / "output with spaces & ampersand.txt"
    command = f'echo {text}>"{output}"'
    assert await run_shell(command, resolve_shell(os.environ["COMSPEC"])) == 0
    assert output.read_text().splitlines() == [text]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell integration")
async def test_real_windows_cmd_runs_quoted_executable_path(tmp_path):
    executable = resolve_shell(os.environ["COMSPEC"])
    directory = tmp_path / "quoted executable & spaces"
    directory.mkdir()
    child = directory / "cmd.exe"
    shutil.copy2(executable, child)
    assert await run_shell(f'"{child}" /d /c exit /b 23', executable) == 23


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell integration")
async def test_real_windows_cmd_uses_explicit_shell_path(tmp_path, monkeypatch):
    directory = tmp_path / "explicit shell with spaces"
    directory.mkdir()
    executable = directory / "cmd.exe"
    shutil.copy2(resolve_shell(os.environ["COMSPEC"]), executable)
    output = tmp_path / "explicit shell output.txt"
    monkeypatch.setenv("COMSPEC", "juart-shell-does-not-exist.exe")
    assert await run_shell(f'echo "explicit A & B">"{output}"', str(executable)) == 0
    assert output.read_text().splitlines() == ['"explicit A & B"']
