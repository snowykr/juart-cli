[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README](../README.md)

# juart User Guide

This guide covers installing `juart`, connecting to a board, everyday use, memory read and write, troubleshooting, and the test suite.

---

## 1. Installation and Setup

### 1.1 Requirements

| Item | Windows | Linux | macOS |
| --- | --- | --- | --- |
| Python | 3.12 or newer, x64 | 3.12 or newer, x64 | 3.12 or newer, arm64 or x86_64 |
| Driver | `quartus` | `quartus` | `macos` (built in) |
| Software to install | Quartus or the standalone Quartus Programmer | Quartus or the standalone Quartus Programmer | Homebrew `libftdi` and `libusb`, for the same architecture as Python |
| Files `juart` uses | `bin64\jtag_client.dll`, `bin64\jtag_atlantic.dll`, `bin64\jtagconfig.exe` | `linux64/libjtag_client.so`, `linux64/libjtag_atlantic.so`, `linux64/jtagconfig` | The two libraries listed in §2.1 |
| Cable access | The cable's OS driver and the Quartus JTAG server | The Quartus JTAG server (`jtagd`) with permission to use the cable | Direct USB access; no other program may hold the cable |
| Memory commands also need | `bin64\quartus_stp.exe` | `linux64/quartus_stp`, and Linux kernel 5.3 or newer | A Python that includes Tcl (§1.3) |

The FPGA must already hold a design that contains a JTAG UART. `juart` does not program FPGAs and does not write flash; §1.4 shows how to build and load the bundled designs.

Quartus tools, vendor libraries, cable drivers and Homebrew libraries are installed separately. The Python package contains no vendor library and no FPGA bitstream. Commands started with `:!` and Tcl scripts selected with `--hdl-dir` run with your user rights.

### 1.2 Install juart

```bash
uv tool install juart-cli
juart --version
```

With pip, run `python -m pip install juart-cli` inside a virtual environment. `juart` and `python -m juart` start the same program.

On macOS, install the two libraries first, then `juart` from the repository:

```bash
brew install libftdi libusb
uv tool install git+https://github.com/snowykr/juart-cli
```

The macOS driver and the bundled examples ship in the next release after 0.2.0; until then install from the repository. The same `git+https` command works on Windows and Linux.

To run from a source checkout instead, see §8.1.

### 1.3 Memory Command Setup

`:mset` and `:mget` run two Tcl scripts, `memset.tcl` and `memget.tcl`. The package bundles both, and `juart` uses the bundled pair unless `--hdl-dir` names another directory.

**Windows and Linux** run the scripts with `quartus_stp` from the Quartus installation that `--quartus-root` or `QUARTUS_ROOTDIR` names.

**macOS** runs the scripts inside `juart`, with the Tcl interpreter that Python provides through tkinter. A uv-managed Python includes Tcl; Homebrew Python gains it from the matching `python-tk` formula. The command below checks the `python3` on `PATH`; `juart` checks its own Python each time a memory command starts.

```bash
python3 -c "import tkinter; tkinter.Tcl()"
```

A Python without Tcl stops the memory command before the UART is released, with the message `Memory preflight failed: this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`. Installing with `uv tool install --managed-python` selects a uv-managed Python.

To use your own scripts, pass their directory. Native Windows Python takes a Windows path:

```powershell
juart --hdl-dir "C:/my scripts"
```

From Cygwin, convert the path for the native Windows Python that runs `juart`:

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS and Linux take a POSIX path:

```bash
juart --hdl-dir ~/my-scripts
```

On macOS, scripts can call these Quartus in-system memory commands: `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file` and `update_content_to_memory_from_file`, each with its `-timeout` option, plus `qexit -success` and `qexit -error` (exit status 0 and 3, as in `quartus_stp`). Other Quartus Tcl packages and commands are absent on macOS.

On macOS, `begin_memory_edit` refuses an instance list that differs from the latest `get_editable_mem_instances` result for that device. Each data command reads its memory node's description again just before the transfer and stops if the instance has changed. Keep the FPGA configuration unchanged while a memory command runs.

Scripts are trusted code: they run with your user rights and can start other tools. Use scripts you have read.

### 1.4 Bundled FPGA Examples

`juart --copy-examples DIRECTORY` copies the bundled scripts and FPGA sources into a new directory and exits. It needs neither Quartus nor a board, and it refuses a directory that already exists.

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# Or build the echo design with a memory instance:
quartus_sh -t build.tcl echo_memory
```

| Design | Contents |
| --- | --- |
| `echo` | A JTAG UART that returns every byte it receives. `HEX1` and `HEX0` show the last received byte. |
| `echo_memory` | The same echo, plus `DMEM`, a 256-word, 32-bit memory instance for `:mset` and `:mget`. `HEX1` and `HEX0` show the low byte of the `DMEM` word that `SW[7:0]` addresses. |

Both designs target the DE0-CV board (Cyclone V 5CEBA4F23C7); `build.tcl` sets the device and the pin assignments. Another board needs its own device and pins. The build needs Quartus with Cyclone V device support and `quartus_sh` on `PATH`. It writes the project under `fpga/build/<design>/` and the bitstream to `fpga/build/<design>/output_files/<design>.sof`.

Load the bitstream with Quartus Programmer on Windows or Linux, from the `fpga` directory:

```bash
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`-c` takes the cable name that `jtagconfig` prints. `juart` does not program FPGAs. The design stays loaded until the board loses power.

§4.4 describes how the two designs react to the byte `0x04`. §9 lists the notices that apply to the example sources.

---

## 2. Finding and Connecting to a Target

### 2.1 Check Drivers and List Cables

`--driver auto`, the default, selects `macos` on macOS and `quartus` on Windows and Linux. Naming the other platform's driver is an error.

`--list-drivers` prints one line per driver: its name, `available` or `unavailable`, and a detail, separated by tabs. It checks files only. `--list-cables` asks the selected driver for the connected cables and prints one identifier per line.

```powershell
# PowerShell (Windows)
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-drivers
juart --list-cables
```

```bash
# Bash (Linux)
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-drivers
juart --list-cables
```

```bash
# macOS
brew install libftdi libusb
juart --list-drivers
juart --list-cables
```

On Windows and Linux, set `QUARTUS_ROOTDIR` (or pass `--quartus-root`) to the directory that contains `bin64` or `linux64`. On macOS, `--quartus-root` is an error and `QUARTUS_ROOTDIR` is ignored.

The macOS driver loads these two files and no others:

| Python architecture | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

A healthy macOS setup prints:

```text
quartus	unavailable	Quartus requires native Windows x64 or Linux x64 Python and matching libraries.
macos	available	Homebrew libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.
```

`available` means the files exist. The driver loads them, and checks USB permissions, when it connects or lists cables. With no cable attached, `--list-cables` exits with status 1. It prints `No JTAG cables detected.`, or `jtagconfig discovery failed: ...` when Quartus `jtagconfig` reports the failure itself.

### 2.2 Launch and Select a Target

With one cable, one FPGA and one JTAG UART, start `juart` with no target options:

```bash
juart
```

With more than one candidate, name the target:

```bash
juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

- `--cable`: the identifier exactly as `--list-cables` prints it.
- `--device`: the position of the FPGA in the JTAG chain, starting at 1.
- `--instance`: the JTAG UART instance number, 0–255.

On macOS a cable identifier has the form `usbblaster:<pid>:<bus>:<address>:<serial>`: the USB product ID as four hex digits, the USB bus and address in decimal, and the serial number as the hex of its UTF-8 bytes, or `-` when the cable reports none. Replugging a cable can change its bus and address, so copy the identifier from a fresh `--list-cables`. An identifier that matches no current cable is an error.

```bash
juart --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

On macOS, device 1 is the device nearest TDO, and `--instance` is the instance number the JTAG UART reports at run time. The driver scans the whole chain before it connects, with or without target options; §7.1 lists the chains it accepts.

On Windows and Linux, the Quartus tool below shows the chain and its nodes in detail:

```bash
jtagconfig --debug
```

### 2.3 Startup and Worker Processes

- **No board at start**: `juart` prints `Connection failed: ...` and stays open in the `disconnected` state. Fix the cause and connect with `:c`.
- **Worker processes**: each driver loads its native libraries in a separate worker process, and the terminal process loads none. A connection attempt is limited to 3 seconds.
- **One session at a time**: one `juart` process per OS account holds the hardware, from cable discovery until its worker has exited. A second session reports that the hardware is in use.
- **No automatic resend**: after a timeout, a failed write or a reconnect, `juart` sends nothing again by itself. §6.1 describes what it reports.
- **Exit**: when the `juart` process ends, the macOS worker exits within about 5 seconds and releases the cable.

---

## 3. Terminals and Shells

`:!` uses the shell given with `--shell`, or `COMSPEC` on Windows and `SHELL` elsewhere. The supported shells are `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh` and `fish`.

### 3.1 Native Windows (PowerShell, CMD, Git Bash)

Use native Windows x64 Python with Windows Quartus (`bin64`):

```powershell
# PowerShell for :!
juart --shell powershell.exe

# Git Bash for :!
juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash and Mintty

Run the `juart` installed for native Windows Python, and pass Cygwin Bash as a Windows path:

```bash
juart --shell "$(cygpath -w /bin/bash)"
```

- Cygwin Python is a different platform; use native Windows Python.
- File arguments of `juart` commands are Windows paths. Convert `/cygdrive/...` paths with `cygpath -w` first.
- A Cygwin login shell sets its own `PATH`. In a shell started without a profile, prepend `/usr/bin:/bin` to that shell's `PATH`.

### 3.3 macOS

```bash
juart --shell /bin/zsh
```

Python and Homebrew must share one architecture: arm64 Python with `/opt/homebrew`, x86_64 Python with `/usr/local`. A missing library or a wrong architecture is fixed by reinstalling `libftdi` and `libusb` with the matching Homebrew.

The driver talks to the cable over USB directly, without Quartus and without a JTAG server. Quit other JTAG tools before connecting, because one program at a time can hold the cable.

The driver holds up to 65536 received bytes for the terminal, and receiving continues while a write is waiting.

### 3.4 WSL

Choose one of two setups:

1. **Windows tools from WSL**: run native Windows Python and Windows Quartus (`bin64`).
2. **Linux inside WSL**: use Linux x64 Python and Linux Quartus (`linux64`), with USB forwarding or a reachable JTAG server:
   ```bash
   juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. Modes, Status Line and Commands

### 4.1 Status Line

The status line sits above the input line and shows the live session state. Received data scrolls above it as `[RX]` lines, and messages from `juart` as `[juart]` lines.

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| Field | Values |
| --- | --- |
| Connection state | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| Transmission mode | `direct` (at start) or `buffer` |
| Input context | `TRANSMIT`, `COMMAND` or `SHELL` |
| Pending bytes | Bytes held in the `buffer` mode editor, 0–4096 |
| Progress, shown while busy | `[sending <accepted>/<requested>]` during a write; `[memory busy; Ctrl+C cancels; input discarded]` during a memory command |
| Log | `log on` or `log off` |
| Receive view | `view text` or `view hex` |

### 4.2 Commands and Keys

Press `:` in either mode to open the command line.

| Command or key | Action |
| --- | --- |
| `:c` / `:connect` | Connect to the selected JTAG UART. |
| `:d` / `:disconnect` | Release the JTAG UART. `juart` stays open and keeps unsent input. |
| `:r` / `:reconnect` | Disconnect, then connect. |
| `:s` / `:status` | Print the connection state, mode, pending bytes, view, log, shell and last error. |
| `:i` / `:info` | Print the driver, cable, device, instance, state and worker details. |
| `:h` / `:help` | Print the command and key summary. |
| `:q` / `:quit`, `Ctrl+C` | Disconnect, stop the log and exit. Unsent `buffer` input is discarded with a notice of its byte count. During a memory command, `Ctrl+C` cancels that command and `juart` keeps running. |
| `:direct`, `:buffer` | Switch the transmission mode. `:direct` needs an empty editor: send the line with `Enter` or clear it with `Esc` first. |
| `:hex <pairs>` | Send 1–4096 bytes given as two-digit hex pairs separated by spaces. Nothing is appended. The `buffer` editor must be empty. |
| `:view text`, `:view hex` | Choose how received bytes appear. `text` shows printable ASCII, Tab, CR and LF as they are and every other byte as `\xNN`. `hex` shows uppercase pairs. |
| `:mset <instance> <file>` / `:memeset <instance> <file>` | Write an existing `.mif` or `.hex` file into a memory instance (§5.4). |
| `:mget <instance> <file>` / `:memget <instance> <file>` | Read a memory instance into a new `.mif` or `.hex` file (§5.4). |
| `:log start <path>` | Start a JSONL log in a new file. Quote a path that contains spaces. |
| `:log stop` | Close the log and print the last written sequence number. |
| `:! <command>`, `:!` | Run one shell command, or open an interactive shell. The session must be disconnected. |
| `::` | Send a literal `:` in `direct` mode; insert it in `buffer` mode. |
| `Esc` | On the command line: cancel. In `buffer` mode: clear the editor. |
| `Backspace`, `Delete`, `Left`, `Right`, `Home`, `End` | Edit the `buffer` line or the command line. In `direct` mode `Backspace` sends `0x08`. |
| `Tab`, `Up`, `Down` on the command line | Complete a command name; recall one of the last 100 commands. `:!`, `:hex`, `:log` and the memory commands are kept out of the history. |

### 4.3 Bytes Sent in `direct` and `buffer` Modes

| Input | `direct` mode | `buffer` mode |
| --- | --- | --- |
| Printable ASCII (`0x20`–`0x7E`) | Sent at once. `juart` does not echo it locally. | Inserted at the cursor, up to 4096 bytes. |
| `Tab` | Sends `0x09`. | Inserts `0x09`. |
| `Enter` | Sends CR (`0x0D`). | Sends the edited bytes and nothing else. With an empty editor it sends nothing. |
| `Backspace` | Sends `0x08`. | Deletes the character before the cursor. |
| `Ctrl+D` | Sends `0x04`. | Ignored. |
| CR or LF on demand | `Enter` sends CR; `:hex 0a` sends LF. | `:hex 0d` or `:hex 0a`, with an empty editor. |
| Pasted single line of ASCII and Tab | Handled like typed keys, including `:`. | Handled like typed keys, including `:`. |
| Pasted text with line breaks or other control bytes | Rejected as a whole. | Rejected as a whole. |

- Text typed in `buffer` mode while disconnected stays in the editor. After `:c`, press `Enter` to send it.
- While a `buffer` or `:hex` write is in progress, editing, new submissions and mode changes wait until it finishes.

### 4.4 Bundled Echo Design and Byte `0x04`

What a byte means depends on the design in the FPGA. The two bundled designs behave as follows.

- Each received byte is written back unchanged. Sending `abc` in `buffer` mode transmits `61 62 63` and returns the same three bytes.
- The byte `0x04` is also written back, and the design then enters its stop state: it reads and writes no further UART data. `Ctrl+D` in `direct` mode and `:hex 04` both send this byte.
- Pressing `KEY[1]` returns the design to echoing. It resets the echo state machine and the design's UART FIFOs, which discards the bytes held in them.
- `LEDR[9:8]` shows the state machine value: `0` reading, `1` writing, `2` stopped.
- In `echo`, `HEX1` and `HEX0` show the last received byte: after `abc` they read `63`, and after an `Enter` in `direct` mode `0D`.

---

## 5. Procedures

### 5.1 Reprogram the FPGA and Keep the Session

Use this whenever another tool, such as `quartus_pgm`, needs the cable.

1. *(Optional)* Switch to `:buffer`; a draft in the editor is kept.
2. Release the JTAG UART:
   ```text
   :d
   ```
   The status line shows `[disconnected]`.
3. Run the programmer through the shell:
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   Inside the shell, `Ctrl+C` goes to the running command and `juart` stays open.
4. `juart` prints `Shell exited with status 0.` and restores the mode and the draft. Nothing is sent.
5. Connect again:
   ```text
   :c
   ```
6. Press `Enter` when you want to send the draft.

### 5.2 Record a JSONL Log

1. Start a log in a new file. An existing file is refused.
   ```text
   :log start "logs/run-01.jsonl"
   ```
   The status line shows `[log on]`.
2. Use the UART. Each line of the file is one JSON record with `timestamp` (UTC, microseconds), `sequence`, `event`, `driver` and `target` (`cable`, `device`, `instance`), plus the fields of its event:
   - `state`: `state` and `code`, written at each connection state change and when the log starts
   - `tx`: `data`, the bytes the driver accepted, as lowercase hex
   - `rx`: `data`, the bytes received, as lowercase hex
   - `send_result`: `requested`, `accepted` and `uncertain`
3. Stop the log:
   ```text
   :log stop
   ```
   `juart` prints `Log stopped: last sequence N, unwritten 0.`

> **Privacy**: `tx` and `rx` hold the device traffic as sent and received; store and share log files accordingly. The log leaves out editor drafts, command history and shell command text.

### 5.3 Send Exact Bytes with `:hex`

1. The session is `[connected]`, no write is in progress, and the status line shows `pending 0 bytes` (`Esc` clears the editor).
2. Send 1–4096 bytes:
   ```text
   :hex 61 62 63 0d
   ```
3. *(Optional)* `:view hex` shows the returned bytes as hex pairs.

### 5.4 Read and Write In-System Memory

`:mget` reads a memory instance into a file and `:mset` writes a file into it. The examples use `DMEM`, the instance of the bundled `echo_memory` design.

1. Read the current contents into a new file:
   ```text
   :mget DMEM "dumps/before.mif"
   ```
2. Write an existing file:
   ```text
   :mset DMEM "images/update.mif"
   ```
3. Read back into another new file and compare the files with a tool of your choice:
   ```text
   :mget DMEM "dumps/after.mif"
   ```

**Rules**

- The setup has one cable with one FPGA on it, and that FPGA is the UART target. With more cables or devices the command stops before any transfer, whatever `--cable` and `--device` select.
- The instance name matches exactly one memory instance. Wildcard characters are refused.
- The file name ends in lowercase `.mif` or `.hex`. Quote a path that contains spaces. Relative paths start at the directory where `juart` was launched; Windows Python takes Windows paths.
- `:mset` reads an existing file. `juart` copies it before the transfer starts, so later edits to the file leave the running command unchanged.
- `:mget` writes a new file in an existing directory and refuses an existing file. The destination file system must support hard links, as NTFS, ext4 and APFS do.
- No write is in progress when the command starts.

**What happens to the UART**

`juart` releases the JTAG UART, runs the transfer, and connects again when the UART was connected before; a session that was disconnected stays disconnected. The mode and the `buffer` draft are kept, and nothing is sent. A failed reconnect is reported separately from the memory result; check `:s` and connect with `:c`.

**While the transfer runs**

- The output of the script appears in the terminal. More than 1 MiB of output, or a run longer than 120 seconds, stops the command.
- `Ctrl+C` cancels the command. Other keys and pastes are discarded.
- A stopped or cancelled `:mset` may have written part of the file. `juart` prints `Memory may be partially modified; read back before retrying. No automatic retry.` Read the instance back before the next write.

**One owner per account**

One `juart` process per OS account holds the hardware. A connected session holds it until it disconnects, so a second `juart` runs memory commands after the first has disconnected. `juart` 0.1.x and other JTAG programs are outside this arrangement: close them before running memory commands, and close every older `juart` session before upgrading.

The ownership records live in `XDG_STATE_HOME/juart` on Linux and macOS (`~/.local/state/juart` when `XDG_STATE_HOME` is unset, empty or relative) and in `%LOCALAPPDATA%\juart` on Windows. Leave these files in place. `juart` stages files in the system temporary directory, which must be private to your user or a sticky directory such as `/tmp`.

When `juart` is killed during a memory command, the transfer is stopped with it and the record of the interrupted command stays behind. In the next session, `:d` clears the record once the old processes are gone, and `:c` connects. The memory contents after an interrupted `:mset` are unknown; read them back.

**Linux**

Memory commands need kernel 5.3 or newer with `pidfd_open` and `pidfd_send_signal` available. `juart` checks this before it starts the transfer.

**macOS file handling**

On macOS, `juart` parses input files and writes dumps itself, following Quartus:

- MIF `ADDRESS_RADIX` and `DATA_RADIX` default to `HEX`; `DEC` data is signed.
- MIF `WIDTH` and `DEPTH` are required, and `WIDTH` must equal the instance width. A file with a smaller `DEPTH` leaves the remaining words 0; a file with a larger `DEPTH` supplies the first words.
- Addresses the file leaves out are 0, a later assignment replaces an earlier one, and `[a..b] : v0 v1;` repeats the value list across the range.
- Intel HEX keeps the low `WIDTH` bits of each word and ignores words beyond the depth. For widths that are multiples of 8, a record can hold several words.
- For other widths, a HEX data record holds one word; a record with more is refused.
- Input files are at most 64 MiB, for instances of up to 16,777,216 words and 4,095 bits. A file whose assignments write more than 67,108,864 words in total is refused, as is a MIF range with more values than addresses.
- An instance whose full dump could exceed 64 MiB is refused before any transfer: for example more than 1,398,098 words of 32 bits, or more than 3,947,573 words of 1 bit.
- Memory nodes of SLD version 1 and 2 are supported; current Quartus generates version 2. A version 0 node is refused with a message to rebuild the design with a current Quartus.
- On the DE0-CV the driver reads about 5,000 32-bit words per second and writes about 8,500.

---

## 6. Troubleshooting

### 6.1 Send Failures

| Message | What `juart` did | What to do |
| --- | --- | --- |
| `Send stopped: accepted 0/N, uncertain=False; buffer retained for explicit retry.` | Sent nothing and kept the editor line. | Fix the connection (`:r`), then press `Enter`. |
| `Send stopped: accepted 0/N, uncertain=False. Retry explicitly: :hex ...` | Sent nothing and printed the command to repeat. | Fix the connection, then run the printed `:hex` command. |
| `Send stopped: accepted A/N, uncertain=... Snapshot: ... Re-enter deliberately; no automatic replay.` | The driver accepted `A` bytes, or cannot tell how many. The editor is cleared and the payload is printed. | Check the state of the device, then enter the remaining bytes yourself. |
| `Transport failed: ...` | Closed the connection after a driver error; the state passes through `error` to `disconnected`. | Check the cable and board, look at `:s`, then `:c`. |

### 6.2 Connection and Driver Errors

| Message or symptom | Cause | What to do |
| --- | --- | --- |
| `Quartus requires native Windows x64 or Linux x64 Python and matching libraries.` | The Python that runs `juart` is not x64 Windows or x64 Linux. | Install x64 Python. On macOS, use the `macos` driver. |
| `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory.` | No Quartus directory is configured. | Set either one to the directory that contains `bin64` or `linux64`. |
| `Missing Quartus x64 libraries/tools: ...` | The directory lacks the files listed in §1.1. | Point to the right directory; check with `--list-drivers`. |
| `Unable to connect to the local JTAG server; ...` | The Quartus JTAG server is not running. | Run `jtagconfig --debug` from the same Quartus installation; start `jtagd` on Linux. |
| `Cable unavailable; ...`, `Cable unplugged; ...`, `JTAG board unavailable; ...` | The cable or the board is disconnected, unpowered, or lacks its driver or permissions. | Check power and cabling, confirm the cable in `--list-cables`, then `:c`. |
| `No unique cable; ...`, `Multiple UARTs available; ...`, `No unique UART ...` | More than one cable, device or JTAG UART matches. | Pass `--cable`, `--device` and `--instance` (§2.2). |
| `UART is already owned by another program` | Another program has the JTAG UART open. | Close it, then `:c`. |
| `UART incompatible with this Quartus library version.` | The design's JTAG UART and the Quartus libraries do not match. | Use the Quartus version that built the design. |
| `Missing native library ...` or `Cannot load ...` (macOS) | `libftdi` or `libusb` is missing or built for another architecture. | Run `brew install libftdi libusb` with the Homebrew that matches Python (§2.1). |
| `No unique current cable; use --list-cables and select its exact ID.` (macOS) | No USB-Blaster is attached, several are, or the identifier is stale. | Run `--list-cables` and pass the current identifier. |
| `USB-Blaster cable is already in use: ...` (macOS) | Another program holds the cable. | Quit it, then `:c`. |
| `Unclassified SLD node; nested or incomplete topology is unsupported.` (macOS) | The design contains a debug node of a kind the driver does not accept (§7.1). | Use a design within §7.1, or use the `quartus` driver on Windows or Linux. |
| `Memory preflight failed: this Python has no Tcl (tkinter) for memory scripts; ...` (macOS) | The Python that runs `juart` has no Tcl. The UART stays connected. | Install `juart` with a Python that includes Tcl (§1.3). |
| `... has unsupported node version 0; supported versions are 1 and 2 ...` (macOS) | The design contains a version 0 memory node. | Rebuild the design with a current Quartus. |
| `... Hardware ownership is busy or uncertain; ...` | Another `juart` session holds the hardware, or an interrupted memory command left a record. | Disconnect the other session. After an interrupted command, run `:d`, then `:c` (§5.4). |
| `Cannot confirm release ...` | A worker process did not exit in time. | Run `:d` again until the status line shows `[disconnected]`. |

### 6.3 Logging Errors

- **The file exists or the path is invalid**: `:log start` fails and the UART session continues. Choose a new file name.
- **More than 256 records waiting, or a disk error**: logging stops with a message that includes `last_written`, and the UART session continues. Check disk space and permissions, then start a new log file.

---

## 7. Supported and Tested Configurations

### 7.1 Supported Configurations

| Item | Windows and Linux (`quartus` driver) | macOS (`macos` driver) |
| --- | --- | --- |
| Cables | Local cables that Quartus `jtagconfig` lists | USB-Blaster, USB IDs `09fb:6001`–`09fb:6003` |
| JTAG chain | Chains that Quartus scans; select the FPGA with `--device` | Up to 16 Intel/Altera devices; select the FPGA with `--device` |
| JTAG UART | One per session, instance 0–255 | One per session, instance 0–255 |
| Memory commands | One cable with one device; run by `quartus_stp` | One cable with one device; run by the driver |

- The macOS driver recognises USB-Blaster II (USB IDs `09fb:6010` and `09fb:6810`) and does not open it; such a cable is absent from `--list-cables`.
- The macOS driver reads one SLD hub per device. Nodes behind a nested hub are not scanned.
- On macOS, every device in the chain carries an SLD hub, and a design may contain JTAG UART, Signal Tap, in-system memory, serial flash loader, virtual JTAG and JTAG-to-Avalon nodes. A design with another kind of node is refused.
- On every platform, a JTAG UART sits directly under its device's SLD hub and has an instance number of its own. A JTAG UART nested under another node, or two with the same instance number, is refused.
- Memory commands need one cable and one device (§5.4).
- One `juart` session per OS account uses the hardware at a time.

### 7.2 Tested Configurations

| OS and driver | Board | Cable | Exercised |
| --- | --- | --- | --- |
| Windows, `quartus` driver with Quartus 25.1std | DE0-CV (Cyclone V 5CEBA4F23C7) | USB-Blaster | UART session, including Cygwin Bash and Mintty terminals; memory commands |
| macOS arm64, `macos` driver | DE0-CV (Cyclone V 5CEBA4F23C7) | USB-Blaster (USB ID `09fb:6001`) | UART echo and 1 MiB duplex stress; memory read and write of 2-, 7-, 8-, 32- and 40-bit RAM instances in `.mif` and `.hex` |
| Linux, `quartus` driver | — | — | Unit tests and CI; not yet run on physical hardware |

---

## 8. Development and Tests

### 8.1 Unit Tests and Lint

From a source checkout:

```bash
uv sync
uv run juart --version
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
uv build
```

`uv sync` installs the pinned dependencies from `uv.lock`, including the test tools. `uv run juart` runs the checkout. `uv build` writes the wheel and the source archive to `dist/`. The default test run needs no board and no Quartus; tests that touch hardware or build artifacts are skipped until the variables in §8.2 enable them.

Without uv, create a virtual environment and install the checkout in editable mode:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . pytest pytest-asyncio ruff
.venv/bin/python -m pytest
```

### 8.2 Opt-In Test Variables

| Variable | Effect |
| --- | --- |
| `JUART_RUN_HARDWARE=1` | Enables `tests/test_hardware.py`, the echo test on a real board through the `quartus` driver (§8.3). |
| `JUART_HARDWARE_ROOT` | Quartus installation directory for that test. Required. |
| `JUART_HARDWARE_CABLE` | Cable name for that test, as `--list-cables` prints it. Required. |
| `JUART_HARDWARE_DEVICE`, `JUART_HARDWARE_INSTANCE` | Device and JTAG UART instance for that test. Defaults: `1` and `0`. |
| `JUART_RUN_MACOS_MEMORY=1` | On macOS, enables `tests/test_macos_memory_hardware.py`, the memory round trip on a real board (§8.4). |
| `JUART_MACOS_MEMORY_INSTANCE` | Memory instance name for that test. Required. |
| `JUART_MEMORY_GOLDENS` | Directory of memory dumps written by Quartus. `tests/test_memfile.py` compares its own output with these files. |
| `JUART_TEST_WHEEL`, `JUART_TEST_SDIST` | Absolute paths of a wheel and a source archive from one `uv build`. `tests/test_installed_package.py` installs each into a temporary environment and checks the installed package. |
| `JUART_RUN_MACOS_LOADER=1` | On macOS, loads the two Homebrew libraries from their real paths in a child process. No USB access. Used by `tests/test_macos_native.py` and `tests/test_installed_package.py`. |
| `JUART_RUN_MACOS_FIXTURES=1` | On macOS, compiles small test libraries with `clang` and checks how `tests/test_macos_native.py` reports libraries that fail to load. |

### 8.3 Hardware Echo Test

The board must already hold a design that returns every byte, such as the bundled `echo`. The test does not program or reset the board, and it never sends `0x04`.

```powershell
# PowerShell: set the Quartus directory and the cable name from --list-cables
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
uv run pytest -q tests/test_hardware.py
# Clear the variable when done
Remove-Item Env:JUART_RUN_HARDWARE
```

### 8.4 macOS Memory Round-Trip Test

The board must already hold a design with a JTAG UART and a writable memory instance, such as the bundled `echo_memory`, and Python must include Tcl (§1.3).

```bash
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=DMEM uv run pytest -q tests/test_macos_memory_hardware.py
```

The test reads the instance into `.mif` and `.hex` files, writes the inverted contents, reads them back and compares, then writes the original contents again and checks them. It does not program the FPGA.

---

## 9. Third-Party Notices

- **intel_jtag_uart**: the macOS driver modules `_macos_usbblaster.py`, `_macos_jtag.py` and `_macos_atlantic.py` derive from [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) by Tom Verbeure, used under the MIT License. Each file carries the copyright notice and licence text.
- **Bundled FPGA example sources**: the UART echo sources and the RAM wrapper are redistributed with permission from their provider, with the original source comments and `fpga/SOURCE_REFERENCES.txt` kept. The RAM wrapper has parameter and read-during-write mode adjustments for Quartus 25.1. The Tcl examples, build configuration and timing constraints written for this project are under the MIT License. The HDL instantiates Quartus primitives; their implementations, vendor libraries, tools, drivers and bitstreams are outside this package, and permission to include the HDL grants no rights to Altera/Intel software or IP. The full text is in [`src/juart/examples/NOTICE`](../src/juart/examples/NOTICE).
- **juart-cli**: released under the [MIT License](../LICENSE).
