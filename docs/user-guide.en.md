[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [Back to README](../README.md)

# juart Operations Runbook & User Guide

Operational procedures for installing, connecting, operating, troubleshooting, and validating `juart-cli`—an interactive JTAG UART terminal with direct and buffered transmission, exact HEX I/O, shell handoff, and opt-in JSONL logging.

---

## 1. Preflight & Environment Setup

### 1.1 Workstation Prerequisites

Confirm the following before connecting to hardware:

- [ ] **Python 3.12+ (64-bit)** matching the native libraries: Quartus x64 on Windows/Linux, or Homebrew arm64/x86_64 on macOS.
- [ ] **[`uv`](https://docs.astral.sh/uv/)** (recommended) or standard **`pip` + `venv`** available in `PATH`.
- [ ] **Windows/Linux:** Quartus (or Quartus Programmer), JTAG server, and matching cable driver. **macOS:** `brew install libftdi libusb` using the same architecture as Python, with direct USB access and no competing driver/programmer. Memory commands on macOS also need a Python that includes Tcl via tkinter (§1.3).
- [ ] **FPGA already configured** with a JTAG UART design.

> **Scope boundary**: `juart-cli` bundles example Tcl scripts and FPGA design sources, but Quartus tools, vendor DLLs/shared libraries and IP implementations, and cable OS drivers must be installed separately. Python packages contain no prebuilt FPGA bitstreams. `juart` expects an already configured FPGA and does not automatically program the FPGA or write flash. External commands and Tcl scripts run with your authority and can change hardware state; they are not sandboxed.

### 1.2 Project Installation & Local Smoke Check

Run from the repository root.

#### Option A: Using `uv` (recommended)

`uv.lock` pins all Python dependencies:

```bash
uv sync --dev
uv run juart --help
uv run juart --list-drivers
uv run pytest
uv run ruff check .
```

- To build a distributable wheel and source archive, run `uv build`.

#### Option B: Using `pip` (without `uv`)

```powershell
# PowerShell (Windows)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\juart.exe --help
.venv\Scripts\juart.exe --list-drivers
```

```bash
# Bash (Linux)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
.venv/bin/juart --list-drivers
```

- To install dev/test tools with `pip`: run `pip install --group dev -e .` (pip 25.1+) or `pip install pytest pytest-asyncio ruff`.
- To build wheel and sdist packages without `uv`: `pip install build && python -m build`.

> **Invocation note**: Both `juart` and `python -m juart` use the same entry point. In the sections below, examples use `uv run juart ...`; if you installed with `pip`, activate `.venv` (`.venv\Scripts\Activate.ps1` on PowerShell or `source .venv/bin/activate` on Linux) and run `juart ...` / `python -m juart ...` directly (or invoke `.venv\Scripts\juart.exe` / `.venv/bin/juart`).

### 1.3 Optional In-System Memory Setup

Windows/Linux run memory commands through Quartus. On macOS, `--driver macos` (the default there) runs `:mset`/`:memeset` and `:mget`/`:memget` natively without Quartus, using the same bundled `memset.tcl` / `memget.tcl` scripts, safety guard, and UART lifecycle as Windows/Linux (SOP 4). `--quartus-root` is unsupported with the `macos` driver, and ambient `QUARTUS_ROOTDIR` is ignored.

**macOS Tcl requirement**: the Python running `juart` must include Tcl via tkinter. uv-managed Python (for example, `uv run juart` from a source checkout) includes it; with Homebrew Python, you can alternatively install the matching `python-tk` formula. Quick check:

```bash
python -c "import tkinter; tkinter.Tcl()"
```

Without Tcl, the memory command fails in preflight with `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`, and the UART stays connected.

Memory commands require a compatible memory-enabled FPGA design and, on Windows/Linux, separately installed Quartus **`quartus_stp`**. The default **`memset.tcl` / `memget.tcl`** scripts are bundled under `src/juart/examples/scripts/` in the source tree and `juart/examples/scripts/` in installed packages. No prior course materials or separate script download is needed:

```bash
juart
```

`--hdl-dir` is an **optional override** for reviewed custom scripts. With native Windows Python, use a **Windows-native path**:

```powershell
juart --hdl-dir "C:/my scripts"
```

From Cygwin, launch the **native Windows Python** installation's `juart` executable (not Cygwin Python). Convert the directory only when using custom scripts:

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

On macOS, pass a POSIX path:

```bash
juart --hdl-dir ~/my-scripts
```

Custom scripts on macOS use the same Quartus in-system memory Tcl commands: `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file`, and `update_content_to_memory_from_file`, including their `-timeout` option, and `qexit -success` / `qexit -error` (exit status 0 / 3, as with `quartus_stp`). On macOS these commands and `post_message`, which prints its message, are available, and `package require ::quartus::insystem_memory_edit` succeeds; other Quartus Tcl packages, commands, and variables such as `quartus(version)` are absent. Scripts run in the Tcl of the Python installation (8.6 or 9.0), and cable names have the form that `--list-cables` shows. On macOS, `begin_memory_edit` refuses instances that differ from the latest `get_editable_mem_instances` list for that device, and each data command re-reads its memory node's description immediately before its data transfer (about 50 ms on the verified board) and refuses to run if the instance changed during the edit. Reconfiguring the FPGA while a memory command is transferring data is outside this check; do not reconfigure the FPGA during memory commands. Custom scripts remain trusted code that runs with your authority (SOP 4).

Memory file arguments must use paths native to the **OS running Python**, or paths relative to its current working directory. A Windows Python process cannot use `/cygdrive/...` file paths directly; convert them before entering the command. Quote filenames or paths containing spaces. `--shell` does not change these path rules.

### 1.4 Copy and Build the Bundled FPGA Examples

These resources belong to this source revision and newly built packages; published PyPI 0.2.0 predates bundling. From this checkout, run `uv run juart` instead of `juart` below.

The wheel and sdist include the scripts and FPGA design sources. `--copy-examples DIR` copies the bundled tree to a **new directory** and exits without loading Quartus or requiring hardware; existing destinations are refused. The examples target the **DE0-CV, Cyclone V 5CEBA4F23C7**: `echo` provides JTAG UART byte echo, and `echo_memory` adds a memory instance for the existing memory commands. Other boards require matching device and pin assignments.

```bash
juart --copy-examples my-examples
cd my-examples/fpga
quartus_sh -t build.tcl echo
# Alternatively, build UART echo with memory:
quartus_sh -t build.tcl echo_memory
```

Building requires a **separate Quartus installation** with Cyclone V device support and the required vendor IP, with `quartus_sh` available on `PATH`. Copying alone needs none of these tools. Program the resulting `.sof` onto the matching board manually with Quartus Programmer before connecting; neither the copy command nor the build command automatically programs hardware or writes flash. FPGA design sources are redistributed with permission; retain the existing copyright and attribution notices. Vendor IP implementations remain under their vendor licenses, not the project's MIT license.

---

## 2. Target Discovery & Connection Procedure

### 2.1 Verify Native Libraries & Enumerate Cables

The default `--driver auto` resolves to `macos` on Darwin and `quartus` on Windows/Linux. Explicit incompatible drivers fail; there is no fallback. `--list-drivers` reports both real backend rows and checks files only, without loading native libraries or scanning USB. `--list-cables` does access hardware through the same backend used to connect.

On Windows/Linux, replace the example path with your actual Quartus installation directory:

```powershell
# PowerShell (Windows)
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables
```

```bash
# Bash (Linux)
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
uv run juart --list-drivers
uv run juart --list-cables
```

Expected healthy checks:
1. `--list-drivers` prints the selected platform's backend as `available` when its required files exist. This is not a native-load or hardware certification; the incompatible backend is unavailable.
2. `--list-cables` prints one line per detected local JTAG cable (exact identifiers).

### 2.2 Launch & Target Selection

- **Unique cable, device, and UART instance**:
  ```powershell
  uv run juart --quartus-root $env:QUARTUS_ROOTDIR
  ```
- **Explicit target selection** (required when multiple cables/devices/instances exist or node scanning is incomplete):
  ```bash
  uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
  ```
  - `--cable`: exact string reported by `--list-cables`.
  - `--device`: 1-based JTAG chain device index (first device is `1`).
  - `--instance`: vendor-reported JTAG UART instance index (`0`–`255`).

For macOS, copy the exact `usbblaster:<pid-4hex>:<bus-decimal>:<address-decimal>:<serial-utf8-hex-or-dash>` cable ID. Missing/duplicate serials do not make devices interchangeable. Bus/address may change after replug; stale IDs fail rather than select a different cable. Device `1` is nearest TDO; instance is the actual runtime ID, including `0` and noncontiguous values, not an HDL request, hub address, or list index. An explicit `--device` limits the scan to that device; the scan of each scanned device must be complete and unambiguous. Only one selected target is active: disconnect before choosing a sibling. Nested/hierarchical hubs and untested cable/TAP variants are outside the supported envelope.

For Windows/Linux, if discovery is ambiguous or incomplete, inspect the JTAG chain directly with the matching Quartus installation:

```bash
jtagconfig --debug
```

### 2.3 Startup Behavior & Worker Isolation

- **Missing hardware on launch**: The CLI stays open in `DISCONNECTED` state so you can edit commands, configure logging, run `:!`, and later connect with `:c` (`:connect`).
- **Process isolation**: Windows/Linux vendor calls execute in `_quartus_worker`; the first-party macOS USB-Blaster/JTAG/Atlantic engine executes in `_macos_worker`. Helpers use isolated Python (`-I -S`) and installed first-party modules, not a source checkout or third-party Python USB binding. The request deadline is at most 3 s by default, including admission; positive progress does not renew an individual request.
- **Timeout safety**: A macOS local read deadline returns empty bytes; read cancellation does not kill a pending write. Failed native operations trigger separately bounded containment, preserving observed accepted prefixes and uncertain suffixes. Unconfirmed reap/release retains ownership and blocks replacement: confirm `DISCONNECTED` before external handoff. The Quartus backend specifically acknowledges vendor-accepted bytes **before** `flush()`, so a stalled vendor flush does not erase that evidence.

---

## 3. Terminal & Shell Runtime Playbook

Shell selection (`--shell` / `COMSPEC` / `SHELL`) is independent of the Python runtime. Supported shells for `:!` are `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, and `tcsh`. On macOS and Linux any other shell also works: `:!` alone opens that shell, and `:! <command>` runs through `/bin/sh -c`.

### 3.1 Native Windows (PowerShell, CMD, Git Bash)

Use native Windows x64 Python paired with Windows Quartus (`bin64`):

```powershell
# Explicit PowerShell for :!
uv run juart --shell powershell.exe

# Explicit Git Bash for :!
uv run juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash & Mintty

Run the **native Windows** virtual environment's `python.exe` and point `--shell` to Cygwin Bash using `cygpath -w`:

```bash
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

- Cygwin normally populates its own `PATH` via its shell profile.
- For a profile-free validation shell, prepend `/usr/bin:/bin` to that process's `PATH` so commands resolve to Cygwin tools—**do not** modify the Windows user/system `PATH`.
- Verified environments: Cygwin Bash, Cygwin PTY, and a hidden Mintty window running native Windows Python (Mintty verification used programmatic keyboard input).

### 3.3 macOS Native Backend

```bash
brew install libftdi libusb
uv run juart --list-drivers
# Only when hardware access is intended:
uv run juart --list-cables
uv run juart --driver macos --shell /bin/zsh
```

Use matching Python/Homebrew architecture. The default paths are the absolute Homebrew ones: arm64 `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` and `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib`; x86_64 uses the corresponding `/usr/local/opt/...` paths. For libraries installed elsewhere, set `JUART_LIBFTDI` and `JUART_LIBUSB` to the absolute paths of the two dylibs. The child retains both library handles. Packages include neither dylibs nor an `intel_jtag_uart` dependency. File checks do not prove the OS loader can resolve architecture and transitive dependencies. Reinstall matching Homebrew packages for absent/wrong-architecture/dependency errors; arbitrary CWD, PATH, or DYLD search is not a supported override.

`--quartus-root` is rejected for the Mac backend; ambient `QUARTUS_ROOTDIR` is ignored. `--hdl-dir` takes a POSIX path to reviewed custom memory scripts (§1.3). USB permissions, cable ownership, and driver contention are distinct from library availability. Stop competing JTAG/programming tools before reconnecting; do not remove a live lock file. The global juart lease and source-compatible per-cable lock are retained until the worker is confirmed released. A failed release blocks reconnect and shell handoff; retry disconnect rather than bypassing ownership.

The receive ring is bounded to 65536 bytes with credit returned only on consumption; TX admission and RX consumption are independent. Worker TX is bounded to 4096 bytes, exchanges to 256 slots, encoded output to 32768 bytes (4096 reserved for control/progress), input lines to 16384 bytes, and controls to 16 entries with coalesced credit. OS pipes/native buffers and caller/Session/logger storage are additional finite storage, not part of a whole-process RSS claim. At zero RX credit TX may still proceed when the peer is writable.

Configurable native transfer timeouts are at most 100 ms and USB exchanges share a 2-s cap, clamped to the remaining request budget. Some libftdi enumeration/configuration/close APIs expose no timeout argument; process containment supplies the outer bound, not a claimed universal 100-ms native-return guarantee. If the CLI process ends, the worker ends itself about 5 seconds later even when such a call has not returned, which releases the shared lease. Session's 2-s no-positive-progress window is distinct from each request and from total stream duration. Local read cancellation/deadline does not kill a pending write. Only validated received acceptance records count as delivered; after crash/unplug an unacknowledged submitted suffix remains uncertain. There is no automatic replay. Restarting the worker does not reset FPGA FIFOs; restore a verified known hardware state before exact post-fault comparisons.

The installed integrated backend was exercised on macOS arm64, DE0-CV 5CEBA4F23C7 and USB-Blaster I serial `91d28408`: exact 65536-byte echoes, calibrated flow-controlled 1-MiB duplex (600.5 s within a predeclared 1200-s budget), 105 clean sequential cycles, cancellation/sibling isolation, worker kill, and known-state recovery. Actual USB removal also cut board power; observed disappearance occurred between successful probes, followed by confirmed replug, fresh IDCODE and SRAM restoration, and an exact new-tag 65536-byte echo. This does not prove isolated USB loss with the board powered or removal during a native write. Final architecture, QA and acceptance reviews passed for this bounded UART implementation. Historical engine/adapter runs are provenance only. Wheels/sdists contain first-party modules and examples, not FPGA images or native libraries. No universal-binary, pipx, arbitrary-hardware, or release certification is implied.

### 3.4 WSL (Windows Subsystem for Linux)

Choose one consistent runtime stack and verify physical communication on that path:

1. **Windows interop**: Invoke native Windows Python (`python.exe` / `.venv/Scripts/python.exe`) with Windows Quartus `bin64`.
2. **Native Linux inside WSL**: Use Linux x64 Python with Linux Quartus (`linux64`) plus working USB forwarding or JTAG server connectivity:
   ```bash
   uv run juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. Operating Modes, Status Bar & Command Reference

### 4.1 Reading the Status Bar

The top inline status line continuously displays live session state, separate from scrolling `[RX]` and `[juart]` output lines:

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| Field | Values / Meaning |
| --- | --- |
| Connection state | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| Transmission mode | `direct` (default on startup) or `buffer` |
| Input context | `TRANSMIT`, `COMMAND`, or `SHELL` |
| Pending bytes | Byte count currently held in the local text buffer (`0`–`4096`) |
| Sending badge *(active TX only)* | `[sending <accepted>/<requested>]` while a write is in flight |
| Logging state | `log on` or `log off` |
| Receive view | `view text` or `view hex` |

### 4.2 Commands & Keybindings

Press `:` in either mode to enter `COMMAND` context (`Esc` cancels and restores pending buffer text).

| Command / Key | Action |
| --- | --- |
| `:direct`, `:buffer` | Switch transmission mode. Submit or clear any pending buffer before switching back to `:direct`. |
| `:c` / `:connect` | Connect to the target UART. |
| `:d` / `:disconnect` | Release UART ownership cleanly while keeping the CLI open and preserving pending buffer text. |
| `:r` / `:reconnect` | Disconnect, then connect again. |
| `:s` / `:status` | Print full status summary including `shell` and `last_error`. |
| `:i` / `:info` | Print driver, resolved `cable` / `device` / `instance`, state, and worker PIDs. |
| `:h` / `:help` | Print in-terminal command and keybinding help. |
| `:q` / `:quit`, `Ctrl+C` | Release UART resources, discard pending buffer (with byte count notice), flush/stop logging, and exit. During memory access, `Ctrl+C` cancels the operation without quitting. |
| `:hex <pairs>` | Send 1–4096 space-separated two-digit hex bytes without appending CR/LF (requires empty buffer and idle connection). |
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | Write memory from an existing input file with a lowercase `.mif` or `.hex` extension. Instance name must match exactly; no wildcards. `:memeset` is also accepted. |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | Dump/read back memory to a fresh output filename with a lowercase `.mif` or `.hex` extension; refuses an existing output file. Instance name must match exactly; no wildcards. |
| `:view text`, `:view hex` | Switch RX display format (`text` escapes non-printable/control bytes as `\xNN`; `hex` prints uppercase byte pairs). |
| `:log start <path>` | Create a new JSONL log file exclusively (`:log start "path with spaces.jsonl"`). |
| `:log stop` | Flush, close, and report final written/unwritten log counts. |
| `:! <command>`, `:!` | Run one shell command or start an interactive shell while `DISCONNECTED`; returns to preserved editor state. |
| `::` | Send (`direct`) or insert (`buffer`) a literal colon (`:`). |
| `Esc` | In `COMMAND`: cancel command. In `buffer`: clear the pending line. |
| `Backspace`, `Delete`, `Left`/`Right`, `Home`/`End` | Edit/navigate in `buffer` or `COMMAND`. In `direct`, `Backspace` sends `0x08`. |
| `Tab`, `Up`/`Down` *(in `COMMAND`)* | Complete command/subcommand names; browse session-local history (last 100 entries; excludes `:!`, `:hex`, `:log`, and memory commands including their aliases). |

### 4.3 Exact Byte Semantics (`direct` vs. `buffer`)

| Input | `[direct]` Mode | `[buffer]` Mode |
| --- | --- | --- |
| Printable ASCII (`0x20`–`0x7E`) | Transmitted immediately (local TX echo is off) | Inserted at cursor (max 4096 bytes) |
| `Tab` | Sends `0x09` immediately | Inserted into buffer (`0x09`) |
| `Enter` | Sends CR (`0x0D`) immediately | Submits **only** the edited bytes (no CR/LF added). Empty idle `Enter` sends nothing, even while disconnected. |
| `Backspace` | Sends `0x08` immediately | Deletes character before cursor |
| `Ctrl+D` | Sends `0x04` immediately | Ignored (editor unchanged) |
| Explicit CR / LF | `Enter` sends CR; use `:hex 0a` for LF | Use `:hex 0d` or `:hex 0a` when the device protocol expects a terminator |
| Single-line ASCII/Tab paste | Follows `:` command transition rules | Follows `:` command transition rules |
| Multiline / control-byte paste | Rejected atomically as a whole | Rejected atomically as a whole |

- **Disconnected editing**: Text edited in `buffer` mode while `DISCONNECTED` is preserved across `:connect` and requires an explicit `Enter` after connecting.
- **Busy lock**: While a buffered or HEX transmission is in flight, buffer editing, new submissions, and mode switches are locked until delivery settles.

### 4.4 Device Protocol Note (Byte-Echo & Control Bytes)

`juart-cli` requires a JTAG UART design and chain supported by the selected backend; it does not certify arbitrary designs or nested SLD hubs. Byte interpretation depends on the loaded design. For example, on a typical byte-echo FPGA design with a 2-digit 7-segment HEX display:
- Sending `Ctrl+D` (`0x04`) in `direct` mode may trigger an application-level EOT/stop state (requiring a board reset button, such as `KEY[1]`, to reset the application and UART/FIFOs).
- Submitting `abc` in `buffer` mode transmits exactly `61 62 63`. If the board's 7-segment digits display only the **last received byte**, they retain `63` (not the full string), and sending an explicit CR afterwards (`:hex 0d` or `Enter` in `direct` mode) updates the display to `0D`.

---

## 5. Standard Operating Procedures (SOPs)

### SOP 1: Reprogram FPGA Without Losing Your Session or Draft

Use this sequence whenever an external tool (such as `quartus_pgm`) needs exclusive JTAG access:

1. *(Optional)* Switch to `:buffer` and keep any draft payload in the editor—it will be preserved.
2. Release the JTAG UART:
   ```text
   :d
   ```
   Verify the status bar shows `[disconnected]`.
3. Run the external programmer through shell handoff (or open an interactive shell with `:!`):
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   While inside the child shell, `Ctrl+C` targets the child process rather than exiting `juart`.
4. Confirm the shell exits cleanly (`[juart] Shell exited with status 0.`). Your mode and pending buffer are restored automatically, with **no** automatic transmission.
5. Re-acquire the UART:
   ```text
   :c
   ```
6. Press `Enter` deliberately when you are ready to transmit the preserved buffer.

### SOP 2: Record a Structured JSONL Communication Log

1. Start logging to a **new** file path (existing files are never overwritten; opened with exclusive creation `'x'`):
   ```text
   :log start "logs/run-01.jsonl"
   ```
   Verify `[log on]` appears in the status bar.
2. Perform your UART operations. Each JSONL line contains UTC microsecond `timestamp`, monotonically increasing session `sequence`, `event`, `driver`, and `target` (`cable`, `device`, `instance`):
   - `state`: `state`, `code` (lifecycle transitions and `log_started`)
   - `tx`: `data` (lowercase hex of bytes accepted by the driver)
   - `rx`: `data` (lowercase hex of raw bytes received)
   - `send_result`: `requested`, `accepted`, `uncertain`
3. Stop and flush the log cleanly:
   ```text
   :log stop
   ```
   Check the notice: `Log stopped: last sequence N, unwritten 0.`

> **Privacy & Retention**:
> - Device traffic in `tx`/`rx` may contain sensitive data—manage log file retention and permissions yourself.
> - Logs deliberately **exclude** editor drafts, command history, and shell command text.
> - `:!`, `:hex`, `:log`, `:memeset` / `:mset`, and `:memget` / `:mget` commands are also excluded from in-session command history; memory file paths are not retained there.

### SOP 3: Send Exact Binary Frames via `:hex`

1. Ensure the session is `[connected]`, idle (not currently sending), and `pending 0 bytes` (clear buffer with `Esc` if needed).
2. Transmit 1–4096 space-separated two-digit hex byte pairs:
   ```text
   :hex 61 62 63 0d
   ```
3. *(Optional)* Switch to `:view hex` to inspect exact returned byte values without ASCII interpretation.

### SOP 4: Dump, Write, and Read Back In-System Memory

This procedure applies to Windows/Linux Quartus and to the native macOS driver alike. On macOS, the memory tool runs in an isolated child process that holds the shared juart hardware lease, the same exclusion as UART.

**macOS qualified scope**: physically verified on DE0-CV Cyclone V 5CEBA4F23C7 (IDCODE `0x02B050DD`) over USB-Blaster, with runtime-modifiable RAM instances of 2, 7, 8, 32, and 40 bits; `.mif` and `.hex`; full, partial, and offset reads and writes cross-checked against Quartus 25.1std dumps and the design's own UART readback; custom `--hdl-dir` scripts; and timeout and cancel recovery. Memory nodes of SLD node version 1 and 2 are supported (current Quartus generates version 2); a design containing a version-0 memory node is refused with a message to rebuild it with a current Quartus. Measured speed on that board: about 5,000 32-bit words/s read and 8,500 words/s write.

Lease state uses an absolute `XDG_STATE_HOME/juart` on Linux and macOS, or `~/.local/state/juart` when `XDG_STATE_HOME` is unset, empty, or relative. Windows requires an absolute `LOCALAPPDATA` and uses its `juart` subdirectory. Invalid default roots fail closed rather than depending on the working directory.

**Stop all older `juart` sessions and their workers before upgrading.** Older clients and unrelated JTAG applications do not participate in the shared lease and are not automatically detected or stopped. They must remain stopped during memory operations.

Temporary staging requires protected ancestry: unsafe shared, non-sticky temporary roots are rejected before native launch. Root/current-user-owned sticky directories such as Linux `/tmp` are permitted, as is the private per-user macOS `TMPDIR`; Windows requires a private temporary root. Configure the OS temporary directory accordingly.

Write commands capture a private `.mif`/`.hex` snapshot during preflight, before asynchronous UART disconnection. Later source-file edits or replacement do not affect the captured input. The snapshot remains available while native release is uncertain and is deleted after confirmed cleanup. Abrupt process termination can leave private temporary files; they are never replayed automatically. This is not a sandbox against trusted scripts or malicious code running as the same user.

Linux memory operations require kernel **5.3+** and usable `pidfd_open` / `pidfd_send_signal` calls. Capability checks reject unsupported or syscall-restricted environments before tool launch. A shared cross-process lease permits only one hardware-owning `juart` per OS account and state directory. A connected UART keeps that lease until its worker is closed and reaped; another CLI must wait for disconnection before memory access.

With the bundled memory-only scripts or reviewed memory-only custom scripts, these commands access memory in the **already loaded FPGA design** without requesting FPGA programming or flash writes. External Tcl runs with your full user authority and is **not sandboxed**: a configured script can program/flash hardware or execute other tools. The selection guard does not constrain arbitrary Tcl effects; inspect and trust the scripts before use. They use **the session's selected cable**; without a selected cable, exactly one cable must be attached. The device must be the **only device in that cable's chain**, and the memory instance needs a **unique exact name**. A selected cable that is not found, several cables without a selection, several devices, or duplicate/missing instance names are rejected; specifying `--device` does not make a multi-device chain acceptable. Use the memory instance name, not the UART instance index, and do not use wildcards.

1. Complete the setup in §1.3. Identify the actual instance name (the example `RAM_A` is illustrative), prepare an existing input file, and create the destination directory. Extensions must be lowercase `.mif` or `.hex` (not `.MIF` / `.HEX`).
2. Wait until UART transmission is idle: an active sender causes the memory command to be rejected, not queued.
3. Dump the current memory to a **new** filename:
   ```text
   :memget RAM_A "memory dumps/before.mif"
   ```
4. Write the contents of an **existing** input file:
   ```text
   :memeset RAM_A "memory images/update.mif"
   ```
5. Read back to another **fresh** filename and inspect/compare the files with a suitable external tool:
   ```text
   :mget RAM_A "memory dumps/after.mif"
   ```
   `:mset` is the alias of `:memeset`; `:mget` is the alias of `:memget`. Reusing an existing output filename is refused—choose a new one.

For each operation, `juart` automatically disconnects the UART if connected. It restores the connection **only if it was connected beforehand and only after child-process termination and reap are confirmed**, including when the memory operation fails. An initially disconnected session remains disconnected. If process cleanup cannot be confirmed, automatic reconnection is withheld. Reconnection failure is reported **separately** from the memory operation result; inspect `:s` and recover with `:c` after resolving the cause. The transmission mode, pending buffer, and cursor are preserved, and **no UART data is automatically sent**.

On Windows/Linux, if the CLI is forcibly terminated, OS containment terminates its memory tool (the Windows job tree, or the directly executed native tool on Linux). An interrupted-operation record blocks new `juart` hardware discovery and connection under the same OS account. Use `:d` to reconcile confirmed process release, then `:c` to reconnect. If release remains unconfirmed, recovery stays blocked; do not delete the ownership files to bypass it. Reconciliation does not prove memory contents are intact, and no operation is replayed. This protection does not coordinate unrelated vendor applications or other user accounts. On macOS, ownership during a memory operation is the shared juart hardware lease held by the memory tool's child process, and an operation record is written before the tool starts. If the CLI process ends, the memory tool exits as soon as its standard-input pipe closes, which releases the shared lease. The record then blocks new `juart` hardware discovery and connection until `:d` reports that the interrupted operation's hardware result is unknown; then reconnect with `:c` and read the memory back before relying on it. While another `juart` process still holds the hardware, `:d` leaves that process's record in place and says so.

Tool output is streamed live with terminal control characters safely rendered, with a **combined stdout/stderr limit of 1 MiB** and a **120-second timeout**. An output-limit breach or timeout fails the operation and triggers process cleanup. Press `Ctrl+C` to cancel the memory operation without quitting. Other typing/pastes during it are discarded, not replayed. A failed or cancelled write may have partially changed memory; read back before retrying. Writes are never automatically retried. On macOS, a timeout or cancel stops the memory tool's child process and restores the UART target under the rules above. The native dump writer uses private staging, never a temporary pathname in the requested shared output directory. After confirmed release, `juart` copies through an open temporary-file descriptor on the destination filesystem and publishes without replacing existing files. Other users with directory-write authority can still modify the published entry afterward. Dump publication requires a filesystem supporting hard links (such as NTFS or ext4); unsupported filesystems fail without overwriting the destination. The general-purpose `:!` shell handoff remains available under its existing disconnected-only rules.

**Memory file handling**: on macOS, `juart` writes dumps in the Quartus layout and parses input files itself, matching Quartus behavior:

- MIF `ADDRESS_RADIX` / `DATA_RADIX` default to `HEX`; `DEC` is signed.
- MIF `WIDTH` and `DEPTH` are required, and `WIDTH` must match the instance. A smaller file `DEPTH` leaves the remaining words 0; a larger one contributes only the first words.
- Unmentioned addresses are 0, later assignments win, and `[a..b] : v0 v1;` repeats the list across the range.
- Intel HEX keeps the low `WIDTH` bits of each word, ignores words beyond the depth, and accepts several words per record for widths that are multiples of 8.
- For widths that are not a multiple of 8, macOS refuses a HEX data record holding more than one word, because Quartus decodes such records inconsistently.
- macOS parses input files of up to 64 MiB, for instances of up to 16,777,216 words and 4,096 bits. Every assignment counts each word it writes, overlapping assignments included. A file whose assignments write more than 67,108,864 words in total is refused, even when later assignments repeat earlier values. A MIF range with more values than addresses is also refused.
- macOS refuses any memory command on an instance whose full dump could exceed 64 MiB, before any data transfer: for example more than 1,398,098 words of 32 bits, or more than 3,947,573 words of 1 bit. A dump larger than 64 MiB, including one written by a custom script, is not published.

---

## 6. Failure Recovery & Troubleshooting Matrix

### 6.1 Transmission / Delivery Errors

| Outcome | What `juart` Does | Operator Action |
| --- | --- | --- |
| **Confirmed zero-byte failure** (`accepted=0`, `uncertain=False`) | Retains the text buffer (or prints a retryable `:hex ...` command). | Resolve the connection/device issue (`:r`), then explicitly press `Enter` or re-run `:hex`. |
| **Partial or uncertain delivery** (`accepted > 0` or `uncertain=True`) | Clears the active editor, logs `send_result`, reports `accepted/requested`, and prints a recoverable `Snapshot: ...`. | Inspect target device state before re-entering the payload manually. **Automatic replay is intentionally disabled** to prevent duplicate commands. |
| **Write stall / timeout** | Contains the selected backend worker, transitions through `ERROR` to `DISCONNECTED` only after confirmed release, and reports the observed accepted prefix. | Check cable/board responsiveness, run `:s` / `:i`, then `:c` once hardware is healthy. |

### 6.2 Connection, Driver & Discovery Diagnostics

| Symptom / Error Category | Likely Cause | Recovery Steps |
| --- | --- | --- |
| Quartus `architecture` — requires native Windows x64 or Linux x64 Python | Unsupported or mismatched Quartus runtime. | Match x64 Python to Quartus on Windows/Linux; use `macos` on macOS. |
| macOS `library` / dependency or wrong-architecture failure | Missing or mismatched Homebrew dylibs or transitive dependencies. | Use matching 64-bit Python and Homebrew; check §3.3 paths and reinstall `libftdi libusb`. |
| macOS `target` / ownership / USB failure | Stale identity, ambiguous/incomplete scan, another owner, permissions, or driver contention. | Release competing tools, verify power/permissions, list current IDs, and select a unique supported target. An explicit `--device` limits the scan to that device; an incomplete scan of that device still fails. |
| macOS memory preflight — `this Python has no Tcl (tkinter) for memory scripts; …` | The Python running `juart` lacks Tcl (tkinter). The UART stays connected. | Run `juart` with a uv-managed Python, which includes Tcl (for example, `uv run juart` from a source checkout), or use a Python that includes tkinter, such as Homebrew Python with the matching `python-tk` formula. Verify with `python -c "import tkinter; tkinter.Tcl()"`. |
| macOS memory — version-0 memory node refused | The design contains an SLD memory node of version 0; versions 1 and 2 are supported. | Rebuild the design with a current Quartus, which generates version 2. |
| `installation` / `library` — missing `bin64` or `linux64` files | `QUARTUS_ROOTDIR` / `--quartus-root` unset or wrong path. | Point `--quartus-root` to the directory containing `bin64/` (Windows) or `linux64/` (Linux); verify with `--list-drivers`. |
| `server` (error `-1`) / `discovery` failure | Quartus JTAG server not running, cable driver missing, or OS permissions issue. | Run `jtagconfig --debug` from the same Quartus installation; start `jtagd` / check Windows USB-Blaster driver or Linux udev permissions. |
| `target` (`-2`, `-7`, `-8`, incomplete scan, or hierarchical node) | Multiple cables/UARTs, incomplete `jtagconfig --nodes` scan, or wrong indices. | Run `juart --list-cables` and `jtagconfig --debug`, then pass explicit `--cable`, `--device`, and `--instance`. |
| `driver` (`-3`, `-4`) / `connection` (`-5`) | Cable unplugged, board powered off, or USB link dropped. | Check board power and USB cable, confirm cable in `--list-cables`, then `:c`. |
| `contention` (error `-6`) | Another program (e.g., `nios2-terminal`, Quartus Programmer, another `juart`) owns the UART. Error message names the current owner when reported. | Close or disconnect the conflicting tool, then run `:c`. |
| `library` (error `-9`) | UART IP incompatible with this Quartus library version. | Use the Quartus installation version matching the FPGA JTAG UART IP. |
| `release` — cannot confirm worker release | Killing/reaping the selected backend child process timed out. | Retry `:d` until state is confirmed `DISCONNECTED` before launching an external programmer. |

### 6.3 Logging Failures

- **File already exists / invalid path**: `:log start` fails without disturbing the UART session. Choose a fresh filename (and quote paths containing spaces).
- **Queue overflow (> 256 unacknowledged records) or disk write failure**: Logging stops with a visible `[juart]` error showing `last_written`, while the UART connection remains open and usable. Inspect disk space/permissions and start a new log file if needed.

---

## 7. Verification & Physical Hardware Acceptance Runbook

The configuration-specific macOS campaign results are summarized in §3.3; final review is separate from empirical tests. Every new campaign requires explicit operator connection confirmation and fresh cable/board/image verification before enumeration or access. In the tested setup the USB cable also powers the board, so removal loses volatile SRAM; do not assume an independent power supply. Use only authorized volatile SRAM programming on the verified board, never flash, and never UART byte `0x04` during that campaign. Clean exact-byte tests precede faults; reload a recorded known SRAM image after disruptive faults before further comparisons. Historical engine/adapter results are provenance, not fresh production certification.

### 7.1 Hardware-Independent Test Suite

Hardware-independent tests isolate command parsing, session lifecycle (with test-only fakes), native ABI fixtures, worker timeout/reaping, logging, terminal input, CLI packaging, and shell handoff:

```bash
# With uv
uv run pytest
uv run ruff check .

# With pip (inside an activated .venv with dev tools installed)
pytest
ruff check .
```

Optionally, set `JUART_MEMORY_GOLDENS=<dir>` to point `tests/test_memfile.py` at original Quartus dump files; without it, only that file comparison is skipped, and the embedded Quartus dump hashes are still checked.

### 7.2 Opt-In Physical FPGA Echo Acceptance

> **Prerequisites**: The connected FPGA must **already** be loaded with a JTAG UART byte-echo (loopback) design that echoes received bytes back unchanged. This suite never programs, resets, or flashes the board and avoids transmitting `0x04` (EOT) so echo designs that treat `0x04` as a stop byte stay active. Without `JUART_RUN_HARDWARE=1`, all hardware tests are skipped.

```powershell
# PowerShell — set exact Quartus root and cable from --list-cables
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
# Optional overrides (defaults: device=1, instance=0):
# $env:JUART_HARDWARE_DEVICE = "1"
# $env:JUART_HARDWARE_INSTANCE = "0"

uv run pytest -q tests/test_hardware.py
# Or with pip (without uv):
# .venv\Scripts\python.exe -m pytest -q tests/test_hardware.py

# Clear opt-in flag when done
Remove-Item Env:JUART_RUN_HARDWARE
```

After tests pass, launch interactively against the same installation:

```powershell
uv run juart --quartus-root C:/altera/25.1std/qprogrammer
```

### 7.3 Reference Verified Baseline

Verified on Cyclone V **`5CEBA4F23C7`** with **USB-Blaster** and **Quartus Programmer 25.1**:

- [x] Direct-mode character echo and explicit `Enter` (`0x0D`) echo
- [x] Exact buffer payloads of `0`, `3`, `63`, `64`, `65`, `256`, and `4096` bytes (zero TX for empty buffer; no trailing control byte)
- [x] Raw binary `:hex` echo (`00 01 08 09 0a 0d 1b 3a 7f 80 fe ff`) and matching JSONL `tx`/`rx` records
- [x] Clean UART release (`:d`), independent external UART acquisition, and `:connect` with retained pending buffer
- [x] Retained buffer across volatile SRAM reprogramming via external programmer with no automatic replay
- [x] Physical echo through native Windows Python inside Mintty

### 7.4 Opt-In macOS Memory Round Trip

> **Prerequisites**: macOS with a Python that includes Tcl (§1.3), and an FPGA already configured with a design that exposes a JTAG UART and a runtime-modifiable memory instance (for example, `echo_memory`). It never programs the FPGA and restores the original memory contents at the end. Without `JUART_RUN_MACOS_MEMORY=1`, it is skipped.

```bash
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py
```

Through Session with the real UART, the test runs memget to `.mif` and `.hex`, writes the inverted contents, reads them back and compares, then restores and checks the original contents.
