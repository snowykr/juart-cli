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
- **Subprocess-Isolated Native Backends**
  - Windows/Linux use Quartus `jtag_client` / `jtag_atlantic`; macOS uses the first-party USB-Blaster/JTAG/Atlantic engine with Homebrew libftdi/libusb. Native libraries are never loaded in the UI process.
  - Bounded worker operations preserve observed accepted-byte evidence on failures. Unconfirmed child release retains ownership and blocks reconnection or shell handoff.
  - macOS reception progresses independently of pending writes through a bounded 64-KiB receive ring; native acceptance is not inferred from queued bytes.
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
- **Windows/Linux native stack**: Intel/Altera Quartus (or Quartus Programmer) matching the Python runtime architecture:
  - Native Windows x64 Python + Quartus `bin64` (`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`)
  - Linux x64 Python + Quartus `linux64` (`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`)
- **macOS native stack**: `brew install libftdi libusb`, with 64-bit Python and Homebrew libraries of the same architecture (arm64 or x86_64). No `intel_jtag_uart` Python package is required; dylibs are not bundled.
- **Hardware**: An FPGA already configured with a compatible JTAG UART design. Windows/Linux require the matching cable OS driver and JTAG server; macOS uses direct USB access and must not compete with another USB driver/programmer.
  - The installed first-party backend has been exercised on macOS arm64 with DE0-CV 5CEBA4F23C7 and USB-Blaster I (serial `91d28408`): exact echo, flow-controlled 1-MiB duplex, sequential target cycles, and fault recovery. The observed USB unplug also powered the board off; it occurred between probes, not demonstrably during a native write. Fresh identity checks and known SRAM restoration preceded recovery. Final architecture, QA and acceptance reviews passed for this bounded UART implementation. This is configuration-specific evidence, not arbitrary-hardware certification or a published release. Historical source-engine results remain provenance. Arbitrary TAP chains, nested/hierarchical SLD hubs, and untested USB-Blaster variants are not supported claims.
  - Example Tcl scripts and FPGA design sources are bundled, but Quartus tools, vendor libraries/IP implementations, cable drivers, and FPGA programming remain separate requirements. Prebuilt `.sof` bitstreams, when provided, are separate release assets, not wheel contents. External commands or Tcl scripts you invoke run with your authority and are not sandboxed.

## Quick Start

The macOS backend described here belongs to this source revision and newly built packages, not the previously published PyPI 0.2.0. No release is implied.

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

`--driver auto` (the default) selects `macos` on macOS and `quartus` on Windows/Linux. An incompatible explicit driver fails without fallback. For Windows/Linux, set your Quartus installation root and verify cable visibility before connecting:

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

```bash
# macOS — use architecture-matching Homebrew and Python
brew install libftdi libusb
uv run juart --list-drivers  # file checks only; no USB access
uv run juart --list-cables  # physical USB enumeration
uv run juart --driver macos
```

macOS loads `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` and `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` on arm64, or the corresponding `/usr/local/opt/...` paths on x86_64, in the isolated worker. For libraries installed elsewhere, set `JUART_LIBFTDI` and `JUART_LIBUSB` to the absolute paths of the two dylibs. Missing files, architecture/dependency errors, USB permissions, and another owner's lock are errors, not alternate-library fallbacks. Explicit `--quartus-root` is rejected for macOS; ambient `QUARTUS_ROOTDIR` is ignored.

Mac cable identifiers are `usbblaster:<pid-4hex>:<bus-decimal>:<address-decimal>:<serial-utf8-hex-or-dash>`. Copy the exact current `--list-cables` value: replugging may change it, and stale IDs never silently retarget by serial or list order. Device `1` is nearest TDO; UART instance is its actual runtime ID (`0`–`255`), not a requested HDL ID, hub address, or list index. Selection must be unique and the scan of each scanned device complete; an explicit `--device` limits the scan to that device. Only one target is active; disconnect before selecting a sibling.

The global juart lease and source-compatible per-cable lock prevent overlapping ownership. After unplug, timeout, or uncertain delivery, resolve the failure and explicitly reconnect; no bytes are replayed. Worker restart is not an FPGA FIFO reset. Memory commands (`:mset`/`:memeset`, `:mget`/`:memget`) run natively on macOS without Quartus; see [Memory Read/Write](#memory-readwrite).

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
| `--driver {auto,quartus,macos}` | Platform-specific backend; default `auto`. |
| `--list-drivers` | Print both backend availability rows using file-only checks; no native loading or USB scan. |
| `--list-cables` | Enumerate using the resolved backend (Quartus `jtagconfig` or isolated macOS USB worker). |
| `--cable CABLE` | Exact cable identifier reported by `--list-cables`. |
| `--device N` | 1-based JTAG chain device index. |
| `--instance N` | JTAG UART instance index (`0`–`255`). |
| `--quartus-root PATH` | Windows/Linux Quartus installation directory (overrides `QUARTUS_ROOTDIR`); rejected on macOS. |
| `--shell PATH` | Shell executable for `:!` (`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh`; on macOS and Linux any other shell also works). |
| `--hdl-dir PATH` | Custom `memset.tcl` / `memget.tcl` directory; defaults to bundled scripts. |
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
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | Write a memory instance from a `.mif` or `.hex` file (`:memeset` is also accepted). |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | Read a memory instance into a new `.mif` or `.hex` file; existing destinations are refused. |
| `:! [command]` | Run a shell command or open an interactive shell (requires `DISCONNECTED` state via `:d`). |
| `::` | Send (`direct`) or insert (`buffer`) a literal `:`. |
| `Esc` | Cancel command input, or clear the pending buffer in `buffer` mode. |
| `Tab`, `Up` / `Down` | Command completion and session-local command history (in command mode). |

## Memory Read/Write

Windows/Linux run memory commands through Quartus `quartus_stp`. On macOS, `--driver macos` (the default there) runs them natively without Quartus, with the same bundled scripts, safety guard, and UART lifecycle. The macOS memory tool runs in an isolated child process that holds the shared juart hardware lease, the same exclusion as UART.

On macOS, the Python running `juart` must include Tcl via tkinter. uv-managed Python (for example, `uv run juart` from a source checkout) includes it; Homebrew Python users can alternatively install the matching `python-tk` formula. Check with `python -c "import tkinter; tkinter.Tcl()"`. Without Tcl, the memory command fails in preflight with `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`, and the UART stays connected.

macOS memory access is physically verified on DE0-CV Cyclone V 5CEBA4F23C7 (IDCODE `0x02B050DD`) over USB-Blaster: RAM instances of 2, 7, 8, 32, and 40 bits, `.mif` and `.hex`, full/partial/offset reads and writes cross-checked against Quartus 25.1std dumps, custom `--hdl-dir` scripts, and timeout/cancel recovery. Measured speed on that board is about 5,000 32-bit words/s read and 8,500 words/s write. A design containing a version-0 SLD memory node is refused; rebuild it with a current Quartus. File parsing follows Quartus MIF/Intel HEX semantics within fixed size limits; the [User Guide](docs/user-guide.en.md) lists the rules and limits.

**Before upgrading, exit every older `juart` session and let its workers stop.** Older versions and other JTAG applications do not participate in the shared lease; `juart` does not detect or stop them automatically. Do not run them alongside memory operations.

`:memeset` / `:mset` capture a private input-file snapshot before UART disconnection. Later edits or replacement of the original file do not change that operation's input. The snapshot is removed after confirmed tool release; abrupt process termination can leave private temporary files. Dump commands write into private staging first, then copy and publish a new destination without overwriting existing files. The destination filesystem must support hard links (such as NTFS or ext4); unsupported filesystems fail without overwriting the destination.

Linux memory operations require kernel **5.3 or newer** and working `pidfd_open` / `pidfd_send_signal` support; this capability is checked before launching a tool. Only one `juart` process may own hardware per OS account and state directory: a connected UART holds the shared lease until its worker is closed and reaped. Disconnect it before another process accesses memory.

Memory commands require a compatible memory-enabled FPGA design and, on Windows/Linux, separately installed Quartus `quartus_stp`. The bundled `memset.tcl` / `memget.tcl` example scripts are used by default: start with `juart`, with no script-directory setup. To use reviewed custom scripts instead, override `--hdl-dir`; for Windows Python, pass a native Windows path:

```powershell
juart --hdl-dir "C:/my-scripts"
```

From Cygwin, convert a custom script directory before launching Windows Python (this syntax is for POSIX shells only):

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

On macOS, pass a POSIX path:

```bash
juart --hdl-dir ~/my-scripts
```

Custom scripts on macOS use the same Quartus in-system memory Tcl commands: `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file`, and `update_content_to_memory_from_file`, including their `-timeout` option, and `qexit -success` / `qexit -error` (exit status 0 / 3, as with `quartus_stp`). On macOS these commands and `post_message`, which prints its message, are available, and `package require ::quartus::insystem_memory_edit` succeeds; other Quartus Tcl packages, commands, and variables such as `quartus(version)` are absent. Scripts run in the Tcl of the Python installation (8.6 or 9.0), and cable names have the form that `--list-cables` shows. On macOS, `begin_memory_edit` refuses instances that differ from the latest `get_editable_mem_instances` list for that device, and each data command re-reads its memory node's description immediately before its data transfer (about 50 ms on the verified board) and refuses to run if the instance changed during the edit. Reconfiguring the FPGA while a memory command is transferring data is outside this check; do not reconfigure the FPGA during memory commands.

Use an exact, uniquely named memory instance, never wildcards, and a lowercase `.mif` or `.hex` extension. Relative memory file paths resolve from the current working directory; quote paths containing spaces. For absolute paths in a Windows process, use native Windows paths (for example, `"C:/work/memory files/input.mif"`), not `/cygdrive/...` paths.

```text
:memeset ram_inst "memory files/input.mif"
:memget ram_inst "memory files/readback.hex"
```

`:mset` and `:mget` are aliases. Choose a new output file for `:memget` / `:mget`; existing files are never overwritten. The safety guard uses the session's selected cable (without a selected cable, exactly one cable must be attached) and permits only a single FPGA in that cable's chain, with a unique exact memory name. `juart` does not itself request FPGA programming or flash writes. **Tcl scripts are trusted code, not sandboxed**: they run with your authority and can program/flash hardware or launch other tools. Use only reviewed memory-only scripts, including any custom overrides; the target guard does not restrict arbitrary script effects.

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

On macOS, `JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py` is a separate opt-in memory round trip: through Session with the real UART, it reads the instance to `.mif` and `.hex`, writes the inverted contents, reads them back and compares, then restores and checks the original contents. The test never programs the FPGA.

## Releases (maintainers)

CI checks frozen dependencies, Ruff, Windows/Linux/macOS tests, and pip/uv installation of the built packages. Hosted CI never runs physical FPGA tests.

One-time setup:

1. Push the workflows to `main`. Create the GitHub environment **`pypi`** under repository Settings → Environments; configure approval protection where available.
2. On [PyPI Publishing](https://pypi.org/manage/account/publishing/), add a **pending publisher**: project `juart-cli`, owner `snowykr`, repository `juart-cli`, workflow filename **`publish.yml`**, environment **`pypi`**. For an existing PyPI project, configure its trusted publisher instead. No API-token secret is required.

For each release (the complete procedure is in [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md)):

1. Set the same version in `pyproject.toml` and `src/juart/__init__.py`, run `uv lock`, and rename the `## [Unreleased]` section of `CHANGELOG.md` to `## [<version>] - <date>` with a new empty `## [Unreleased]` above it; then bring the change to `main`. Use `X.Y.Z` or a prerelease such as `X.Y.Zrc1`.
2. Run **Actions → Prepare release → Run workflow** on `main`. After validation, it creates a draft `v<version>` release for that exact commit, with notes taken from that changelog section. The workflow stops when the section is missing or empty. Existing tags are not reused.
3. Review the draft and click **Publish release** yourself. The **Publish release** workflow validates the tag/version and main ancestry, reruns CI, publishes the tested wheel/sdist to PyPI through OIDC, then attaches those files and `SHA256SUMS` to GitHub.

Draft creation does not publish to PyPI. The manual publication is intentional: a release published by another workflow using `GITHUB_TOKEN` would not trigger the publishing workflow. PyPI packages are public even when this repository is private, and uploaded versions cannot be overwritten. On a partial upload failure, inspect which files reached PyPI before retrying; the workflow does not silently skip existing files. If only GitHub asset attachment fails, rerun that failed job rather than the successful PyPI job.

After the first successful publication, users can run `pip install juart-cli` or `uv tool install juart-cli`, then `juart`. Quartus and cable drivers remain separate prerequisites.

## Documentation

- **User Guide & Operations Runbook**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)
