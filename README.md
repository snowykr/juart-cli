[English](README.md) | [日本語](README.ja.md) | [한국어](README.ko.md)

# juart-cli

An interactive JTAG UART terminal for Intel/Altera Quartus FPGA setups, featuring both immediate (`direct`) and line-edited (`buffer`) transmission, exact binary HEX transmission, safe shell handoff, and opt-in JSONL session logging.

## Key Features

- **Dual Transmission Modes**
  - `[direct]` (default): transmits each printable ASCII key immediately (`Enter` sends `0x0D`, `Tab` sends `0x09`, `Backspace` sends `0x08`, `Ctrl+D` sends `0x04`). Local TX echo is off.
  - `[buffer]`: edit up to 4096 ASCII/Tab bytes locally before sending. Pressing `Enter` transmits **only** the edited bytes with no implicit CR/LF; empty idle `Enter` sends nothing.
- **Exact Binary TX & Safe RX Rendering**
  - Send arbitrary binary payloads (1–4096 bytes) via `:hex <pairs>` without implicit line endings.
  - Switch receive formatting between `:view text` (control bytes safely escaped as `\xNN`, blocking terminal escape injection) and `:view hex`.
- **Subprocess-Isolated Quartus Backend**
  - Vendor native libraries (`jtag_client` / `jtag_atlantic`) are never loaded in the UI process.
  - All vendor I/O runs inside an isolated worker process with bounded timeouts; stalled operations terminate and reap the worker cleanly and track accepted bytes separately from flush completion.
- **Safe External Tool & Shell Handoff**
  - Release the JTAG UART cleanly with `:d` (`:disconnect`) while keeping the CLI open and preserving pending buffer input.
  - Run external commands (such as an FPGA programmer) or an interactive shell with `:! [command]` only while disconnected, then resume with `:c` (`:connect`).
- **Opt-In Structured JSONL Logging**
  - Record accepted TX bytes, raw RX bytes, lifecycle transitions, and delivery results to a brand-new JSONL file via `:log start <path>` / `:log stop`.
  - Disk I/O is isolated in a bounded worker subprocess so filesystem errors or queue overflows never block or terminate the UART session.
- **Partial Writes and Retry Behavior**
  - Confirmed zero-byte failures retain the text buffer for explicit retry.
  - Partial or uncertain writes clear the editor, report accepted byte counts, and print a recoverable snapshot—never silently replaying potentially duplicated commands.

## Requirements

- **Python**: 3.12 or newer (64-bit)
- **Package manager**: [`uv`](https://docs.astral.sh/uv/) (recommended) or standard `pip` + `venv`
- **Vendor stack**: Intel/Altera Quartus (or Quartus Programmer) matching the Python runtime architecture:
  - Native Windows x64 Python + Quartus `bin64` (`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`)
  - Linux x64 Python + Quartus `linux64` (`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`)
- **Hardware**: Matching JTAG cable OS driver, running JTAG server, and an FPGA already configured with a JTAG UART design.
  - Native FPGA access is supported on Windows x64 and Linux x64 with the matching vendor stack; support is not universal across platforms or hardware.
  - Example Tcl scripts and FPGA design sources are bundled, but Quartus tools, vendor libraries/IP implementations, cable drivers, and FPGA programming remain separate requirements. Prebuilt `.sof` bitstreams, when provided, are separate release assets, not wheel contents. External commands or Tcl scripts you invoke run with your authority and are not sandboxed.

## Quick Start

### Install from PyPI

```bash
uv tool install juart-cli
juart --help
```

Alternatively, run `python -m pip install juart-cli` in an activated virtual environment. Neither method requires a source checkout. For these installations, use `juart` instead of `uv run juart` in the examples below.

### Install from a source checkout with `uv`

```bash
uv sync --dev
uv run juart --help
```

### Install from a source checkout with `pip`

```powershell
# PowerShell (Windows)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\juart.exe --help
```

```bash
# Linux (bash)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
```

> With `pip`, run `.venv\Scripts\juart.exe` (or `python -m juart` with the venv active) instead of `uv run juart`.

### Connect to Hardware

Set your Quartus installation root and verify cable visibility before connecting:

```powershell
# PowerShell (Windows) — adjust path to your Quartus installation
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables

# Launch interactive terminal (auto-connects if target is unique)
juart
```

```bash
# Cygwin (Bash / Mintty) — use the native Windows Python venv with Cygwin Bash for :!
export QUARTUS_ROOTDIR='C:\altera_lite\25.1std\quartus'
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

```bash
# Linux (bash) — adjust path to your Quartus installation
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
uv run juart --list-drivers
uv run juart --list-cables

# Launch with an explicit cable, device, and UART instance
uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

You can invoke the CLI either as `juart` or via `python -m juart`. See the [User Guide & Operations Runbook](docs/user-guide.en.md) for CMD, Git Bash, Cygwin `PATH`, and WSL details.

## Bundled Examples

This workflow is available in this checkout and wheels built from it, not the previously published PyPI 0.2.0. In a source checkout, use `uv run juart` in place of `juart` below.

The wheel and sdist include `examples/scripts/memset.tcl`, `examples/scripts/memget.tcl`, and FPGA sources under `examples/fpga` (inside the `juart` package). The FPGA examples target the **DE0-CV with Cyclone V 5CEBA4F23C7**: `echo` provides JTAG UART byte echo, and `echo_memory` adds an editable memory instance for memory read/write commands. Other boards require appropriate device and pin assignments; these projects are not universal hardware designs.

Copy the bundled tree into a **new** directory (existing destinations are refused), then build with separately installed Quartus tools available on `PATH`:

```bash
juart --copy-examples ./juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# Or build the UART echo + memory example:
quartus_sh -t build.tcl echo_memory
```

Program the resulting `.sof` onto the matching board with Quartus Programmer before connecting with `juart`. No prebuilt bitstream is included in the Python packages. Keep the example copyright/license notices; vendor IP implementations remain subject to their vendor licenses, not the project's MIT license.

## CLI Options

| Option | Description |
| --- | --- |
| `--version` | Print version and exit. |
| `--driver {quartus}` | Transport driver backend (default: `quartus`). |
| `--list-drivers` | Check whether Quartus x64 files are present at `--quartus-root` / `QUARTUS_ROOTDIR`. |
| `--list-cables` | Enumerate local JTAG cables via `jtagconfig --listhardware`. |
| `--cable CABLE` | Exact cable identifier reported by `--list-cables`. |
| `--device N` | 1-based JTAG chain device index. |
| `--instance N` | JTAG UART instance index (`0`–`255`). |
| `--quartus-root PATH` | Quartus installation directory (overrides `QUARTUS_ROOTDIR`). |
| `--shell PATH` | Shell executable for `:!` (`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`). |
| `--hdl-dir PATH` | Optional custom directory containing `memset.tcl` / `memget.tcl`; defaults to the bundled example scripts (use native Windows paths with Windows Python). |
| `--copy-examples DIRECTORY` | Copy bundled scripts and FPGA sources into a new directory and exit; never overwrite an existing destination. |

> `--list-drivers`, `--list-cables`, and `--copy-examples` are mutually exclusive and run non-interactively. Starting an interactive session requires a TTY.

## Interactive Commands & Keys

Press `:` in either transmission mode to enter command mode (`::` sends/inserts a literal colon).

| Command / Key | Action |
| --- | --- |
| `:direct`, `:buffer` | Switch transmission mode (clear or submit pending buffer before returning to direct). |
| `:c` / `:connect` | Connect to the configured JTAG UART target. |
| `:d` / `:disconnect` | Release JTAG UART ownership while keeping the CLI and pending buffer intact. |
| `:r` / `:reconnect` | Disconnect and reconnect to the target. |
| `:s` / `:status` | Show connection state, mode, pending byte count, view, log, shell, and last error. |
| `:i` / `:info` | Show driver, resolved target (`cable`, `device`, `instance`), state, and worker metadata. |
| `:h` / `:help` | Display the in-terminal help summary. |
| `:q` / `:quit`, `Ctrl+C` | Release resources, flush/stop any active log, and exit. During a memory operation, `Ctrl+C` cancels that operation instead of quitting. |
| `:hex <pairs>` | Send 1–4096 space-separated two-digit hex bytes (requires empty buffer and idle connection). |
| `:view text\|hex` | Toggle RX display between sanitized ASCII text and uppercase hex bytes. |
| `:log start <path>` | Create a new JSONL log file exclusively (quote paths containing spaces). |
| `:log stop` | Flush and close the active JSONL log file. |
| `:memeset <instance> <filename>` / `:mset <instance> <filename>` | Write a memory instance from a `.mif` or `.hex` file. |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | Read a memory instance into a new `.mif` or `.hex` file; existing destinations are refused. |
| `:! [command]` | Run a shell command or open an interactive shell (requires `DISCONNECTED` state via `:d`). |
| `::` | Send (`direct`) or insert (`buffer`) a literal `:`. |
| `Esc` | Cancel command input, or clear the pending buffer in `buffer` mode. |
| `Tab`, `Up` / `Down` | Command completion and session-local command history (in command mode). |

## Memory Read/Write

**Before upgrading, exit every older `juart` session and let its workers stop.** Older versions and other JTAG applications do not participate in the shared lease; `juart` does not detect or stop them automatically. Do not run them alongside memory operations.

`:memeset` / `:mset` capture a private input-file snapshot before UART disconnection. Later edits or replacement of the original file do not change that operation's input. The snapshot is removed after confirmed tool release; abrupt process termination can leave private temporary files. Dump commands write into private staging first, then copy and publish a new destination without overwriting existing files. The destination filesystem must support hard links (such as NTFS or ext4); unsupported filesystems fail without overwriting the destination.

Linux memory operations require kernel **5.3 or newer** and working `pidfd_open` / `pidfd_send_signal` support; this capability is checked before launching a tool. Only one `juart` process may own hardware per OS account and state directory: a connected UART holds the shared lease until its worker is closed and reaped. Disconnect it before another process accesses memory.

Memory commands require separately installed Quartus `quartus_stp` and a compatible memory-enabled FPGA design. The bundled `memset.tcl` / `memget.tcl` example scripts are used by default: start with `juart`, with no script-directory setup. To use reviewed custom scripts instead, override `--hdl-dir`; for Windows Python, pass a native Windows path:

```powershell
juart --hdl-dir "C:/my-scripts"
```

From Cygwin, convert a custom script directory before launching Windows Python (this syntax is for POSIX shells only):

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

Use an exact, uniquely named memory instance, never wildcards, and a lowercase `.mif` or `.hex` extension. Relative memory file paths resolve from the current working directory; quote paths containing spaces. For absolute paths in a Windows process, use native Windows paths (for example, `"C:/work/memory files/input.mif"`), not `/cygdrive/...` paths.

```text
:memeset ram_inst "memory files/input.mif"
:memget ram_inst "memory files/readback.hex"
```

`:mset` and `:mget` are aliases. Choose a new output file for `:memget` / `:mget`; existing files are never overwritten. The safety guard permits only a single cable and a single FPGA matching the selected UART target, with a unique exact memory name. `juart` does not itself request FPGA programming or flash writes. **Tcl scripts are trusted code, not sandboxed**: they run with your authority and can program/flash hardware or launch other tools. Use only reviewed memory-only scripts, including any custom overrides; the target guard does not restrict arbitrary script effects.

The UART disconnects automatically before the tool runs. Only a previously connected UART is reconnected, after the tool has been safely terminated and reaped, even when the tool fails; otherwise it stays disconnected. Pending buffer input is preserved and never resent automatically. Tool output appears live in the terminal, with a combined stdout/stderr limit of 1 MiB and a 120-second timeout. Tool and reconnection failures are shown. The existing `:!` shell handoff remains available and still requires manual disconnection with `:d`.

## Development & Testing

```bash
# Run hardware-independent unit and integration tests
uv run pytest

# Lint with Ruff
uv run ruff check .

# Build wheel and sdist packages
uv build
```

Hardware acceptance tests in [`tests/test_hardware.py`](tests/test_hardware.py) are skipped by default and require explicit opt-in (`JUART_RUN_HARDWARE=1`) against a board loaded with any JTAG UART byte-echo (loopback) design. On supported Windows/Linux vendor stacks, `juart-cli` can communicate with compatible FPGA designs exposing standard Intel/Altera JTAG UART IP; the bundled examples specifically target the DE0-CV device above.

## Releases (maintainers)

CI checks frozen dependencies, Ruff, Windows/Linux/macOS tests, and pip/uv installation of the built packages. Hosted CI never runs physical FPGA tests.

One-time setup:

1. Push the workflows to `main`. Create the GitHub environment **`pypi`** under repository Settings → Environments; configure approval protection where available.
2. On [PyPI Publishing](https://pypi.org/manage/account/publishing/), add a **pending publisher**: project `juart-cli`, owner `snowykr`, repository `juart-cli`, workflow filename **`publish.yml`**, environment **`pypi`**. For an existing PyPI project, configure its trusted publisher instead. No API-token secret is required.

For each release:

1. Set the same version in `pyproject.toml` and `src/juart/__init__.py`, run `uv lock`, then commit and push to `main`. Use `X.Y.Z` or a prerelease such as `X.Y.Zrc1`.
2. Run **Actions → Prepare release → Run workflow** on `main`. After validation, it creates a draft `v<version>` release with generated notes for that exact commit. Existing tags are not reused.
3. Review the draft and click **Publish release** yourself. The **Publish release** workflow validates the tag/version and main ancestry, reruns CI, publishes the tested wheel/sdist to PyPI through OIDC, then attaches those files and `SHA256SUMS` to GitHub.

Draft creation does not publish to PyPI. The manual publication is intentional: a release published by another workflow using `GITHUB_TOKEN` would not trigger the publishing workflow. PyPI packages are public even when this repository is private, and uploaded versions cannot be overwritten. On a partial upload failure, inspect which files reached PyPI before retrying; the workflow does not silently skip existing files. If only GitHub asset attachment fails, rerun that failed job rather than the successful PyPI job.

After the first successful publication, users can run `pip install juart-cli` or `uv tool install juart-cli`, then `juart`. Quartus and cable drivers remain separate prerequisites.

## Documentation

- **User Guide & Operations Runbook**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)
