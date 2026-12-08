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

On macOS, install the two libraries first. The `macos` driver is part of version 0.3.0 and later:

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

To run the development version on any platform, install from the repository with `uv tool install git+https://github.com/snowykr/juart-cli`. §2.1 describes how to use `libftdi` and `libusb` from outside Homebrew.

To run from a source checkout instead, see §8.1.

### 1.3 Memory Command Setup

`:mset` and `:mget` run two Tcl scripts, `memset.tcl` and `memget.tcl`. The package bundles both, and `juart` uses the bundled pair unless `--hdl-dir` names another directory.

**Windows and Linux** run the scripts with `quartus_stp` from the Quartus installation that `juart` uses (§2.1).

**macOS** runs the scripts inside `juart`, with the Tcl interpreter that Python provides through tkinter. A uv-managed Python includes Tcl; Homebrew Python gains it from the matching `python-tk` formula. The command below checks the `python3` on `PATH`; `juart` checks its own Python when the first memory command of a session starts.

```bash
python3 -c "import tkinter; tkinter.Tcl()"
```

A Python without Tcl stops the memory command before the UART is released, with the message `Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`. Installing with `uv tool install --managed-python` selects a uv-managed Python.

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

On macOS, scripts can call these Quartus in-system memory commands: `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file` and `update_content_to_memory_from_file`, each with its `-timeout` option, plus `qexit -success` and `qexit -error` (exit status 0 and 3, as in `quartus_stp`). `package require ::quartus::insystem_memory_edit` succeeds, and `post_message` prints its message. Other Quartus Tcl packages, commands and variables, such as `quartus(version)`, are absent on macOS. The scripts run in the Tcl of the Python installation (Tcl 8.6 or 9.0), and cable names have the form that `--list-cables` prints.

On macOS, `begin_memory_edit` refuses an instance list that differs from the latest `get_editable_mem_instances` result for that device. Each data command reads its memory node's description again just before the transfer and stops if the instance has changed. Keep the FPGA configuration unchanged while a memory command runs.

On every platform, `juart` starts the script through a guard that checks the cable, the device and the memory instance first (§5.4). Inside the script, `get_hardware_names`, `get_device_names` and `get_editable_mem_instances` return the checked cable, device and instance only; `-hardware_name` and `-device_name` are accepted in either order. A refusal by the guard prints one line that starts with `juart memory guard:`. An error raised by the script prints `juart memory script error:` followed by the Tcl stack, with the file and line.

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
# PowerShell (Windows); the first line is needed only when the Quartus tools are not on PATH
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-drivers
juart --list-cables
```

```bash
# Bash (Linux); the first line is needed only when the Quartus tools are not on PATH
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

On Windows and Linux, `juart` takes the Quartus installation from the first of these that applies:

1. `--quartus-root`
2. `QUARTUS_ROOTDIR`
3. the installation that holds the first `jtagconfig` or `quartus_stp` found on `PATH`

The installation directory is the one that contains `bin64` (Windows) or `linux64` (Linux). A directory one level above it also works: `juart` then uses its `quartus` or `qprogrammer` subdirectory. With no installation found, `juart` prints `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; no Quartus installation was found through jtagconfig or quartus_stp on PATH.` On macOS, `--quartus-root` is an error and `QUARTUS_ROOTDIR` is ignored.

The macOS driver loads two libraries. Their default paths are:

| Python architecture | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

For libraries in another location, set `JUART_LIBFTDI` and `JUART_LIBUSB` to the absolute paths of the two library files. Each variable replaces one default path, and an empty value counts as unset.

A healthy macOS setup prints:

```text
quartus	unavailable	Quartus requires native Windows x64 or Linux x64 Python and matching libraries.
macos	available	libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.
```

`available` means the files exist. The driver loads them, and checks USB permissions, when it connects or lists cables. `--list-cables` is limited by `--connect-timeout` (§2.4). With no cable attached, it exits with status 1 and prints `No JTAG cables detected.`, or `jtagconfig discovery failed: ...` when Quartus `jtagconfig` reports the failure itself.

### 2.2 Launch and Select a Target

With one cable, one FPGA and one JTAG UART, start `juart` with no target options:

```bash
juart
```

With more than one candidate, `juart` names what it found, for example `Several JTAG cables found: <cables>. Select one with --cable.` or `Several JTAG UARTs found: device 1 instance 0, device 1 instance 1. Select one with --device and --instance.` Name the target:

```bash
juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

- `--cable`: the identifier exactly as `--list-cables` prints it.
- `--device`: the position of the FPGA in the JTAG chain, starting at 1. The default is the only device with a JTAG UART.
- `--instance`: the JTAG UART instance number, 0–255. The default is the only instance.

A value outside these ranges, such as `--device 0` or `--instance 256`, or combining any two of `--list-drivers`, `--list-cables`, `--copy-examples` and `--macro-file`, is a usage error: `juart` prints the reason and exits with status 2. Starting an interactive session when standard input or output is not a terminal also exits with status 2. On Windows and Linux, a failure that `jtagconfig` reports for another cable leaves the connection to the cable named with `--cable` unaffected.

On macOS a cable identifier has the form `usbblaster:<pid>:<bus>:<address>:<serial>`: the USB product ID as four hex digits, the USB bus and address in decimal, and the serial number as the hex of its UTF-8 bytes, or `-` when the cable reports none. Replugging a cable can change its bus and address, so copy the identifier from a fresh `--list-cables`. An identifier that matches no current cable gives `Cable <identifier> is not connected; run --list-cables and select a current ID.`

```bash
juart --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

On macOS, device 1 is the device nearest TDO, and `--instance` is the instance number the JTAG UART reports at run time. Without `--device` the driver scans every device in the chain for JTAG UARTs; with `--device` it scans that device only. §7.1 lists the chains it accepts.

On Windows and Linux, the Quartus tool below shows the chain and its nodes in detail:

```bash
jtagconfig --debug
```

### 2.3 Startup and Worker Processes

- **First lines**: `juart` prints `Type : to enter a command - :h shows help, :q quits.`, then `Load command macros with --macro-file PATH; :macro list shows them.` (or `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].` when `--macro-file` loads at least one macro), and connects. A successful connect prints `Connected: cable <cable>, device <device>, instance <instance>.` with the target it selected.
- **No board at start**: `juart` prints `Connection failed: ...` with the cause and stays open in the `disconnected` state. Fix the cause and connect with `:c`.
- **Worker processes**: each driver loads its native libraries in a separate worker process, and the terminal process loads none. The UART workers run in a session of their own (on Windows, a process group of their own), so `Ctrl+C` and, on macOS and Linux, a closed terminal window reach `juart` and not the worker; `juart` then releases the JTAG UART in order. The memory tools and `jtagconfig` run in the terminal's process group, so those signals reach them, and any process a memory script started, together with `juart`.
- **One session at a time**: one `juart` process per OS account holds the hardware, from cable discovery until its worker has exited. A second session reports that the hardware is in use; `:d` and `:q` work in that second session as usual.
- **Interrupted memory command**: a memory command whose `juart` process was killed leaves a record that blocks the hardware (§5.4). The next session's connect fails with a message that contains `An unreconciled memory journal blocks hardware access.`; `:d` clears the record and prints `Recovered an interrupted memory operation; its hardware result is unknown.`, and `:c` connects.
- **No automatic resend**: after a timeout, a failed write or a reconnect, `juart` sends nothing again by itself. §6.1 describes what it reports.
- **Termination signals**: `SIGTERM`, `SIGHUP` (a closed terminal window) and `SIGBREAK` (`Ctrl+Break` on Windows) end `juart` the way `:q` does: it releases the JTAG UART, stops the log and restores the terminal. The exit status is 128 plus the signal number, such as 143 for `SIGTERM` and 129 for `SIGHUP`. A signal that is ignored when `juart` starts, as `SIGHUP` is under `nohup`, stays ignored.
- **Killed process**: when the `juart` process is killed outright, the UART worker on macOS and Linux ends by itself within about 5 seconds and releases the cable. On Windows the worker ends when its input closes.
- **Cable outputs on macOS**: when the macOS driver closes the cable after `:d`, `:q`, a termination signal or a memory command, its last command switches the cable's JTAG outputs off. The command produces no clock edge, so the FPGA's JTAG state stays as it is.

### 2.4 Timeouts

| Option | What it limits | Range in seconds | Default | When the limit is reached |
| --- | --- | --- | --- | --- |
| `--connect-timeout SECONDS` | One connect: cable discovery, driver start and opening the JTAG UART together. Also `--list-cables`. | 0.1–60 | 3 | `juart` prints `Connection failed: ...` with a message that names the timeout, and stays open in the `disconnected` state. |
| `--write-timeout SECONDS` | The time a send may wait for the JTAG UART to accept data. `juart` submits at most 256 bytes per driver write. A `macos` write returns after the first USB exchange that accepts one or more leading bytes. Whenever a write returns with accepted bytes, `juart` submits the remaining bytes in a fresh write and restarts the deadline. The deadline continues while zero bytes are accepted, including exchanges that only receive data. A `quartus` write returns after the JTAG UART accepts part or all of the write and the subsequent flush finishes (or immediately when zero bytes are accepted). | 0.1–60 | 2 | `juart` prints a `Send stopped: ...` line (§6.1) and `Transport failed: ...`, and the UART disconnects. |
| `--memory-timeout SECONDS` | One `:mset` or `:mget` run. | 0.1–3600 | 120 | The transfer stops and `juart` prints `Memory command failed: Quartus memory operation timed out.` on Windows and Linux, or `Memory command failed: Memory tool operation timed out.` on macOS. |

The ranges are the same for both drivers. A value outside its range, or one that is not a number, is a usage error with exit status 2.

---

## 3. Terminals and Shells

`:!` uses the shell given with `--shell`, or `COMSPEC` on Windows and `SHELL` elsewhere. `juart` passes a command to `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh` and `tcsh` with that shell's own command option. On macOS and Linux any other shell works too: `:!` alone opens that shell, and `:! <command>` runs the command through `/bin/sh -c`. On Windows the shell is `cmd`, PowerShell or one of the POSIX shells above.

`juart` resolves the shell at startup so `:status` and `:help` can show it, and reports a missing or unusable shell when `:!` is used: it prints `Shell unavailable: ...` and names `--shell` as the way to select another.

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

Python and Homebrew must share one architecture: arm64 Python with `/opt/homebrew`, x86_64 Python with `/usr/local`. A missing library or a wrong architecture is fixed by reinstalling `libftdi` and `libusb` with the matching Homebrew, or by pointing `JUART_LIBFTDI` and `JUART_LIBUSB` at libraries of the right architecture (§2.1).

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

The status line sits above the input line (`TX>` in transmit context, `:` in command context) and shows the live session state. Received data scrolls above it as `[RX]` lines, and messages from `juart` as `[juart]` lines.

In the text view, `juart` prints received data line by line, however the bytes arrive: CR, LF and CRLF each end one line. Text without a line end, such as a prompt, appears after 0.1 seconds without new data, when it reaches 4096 bytes, before any `[juart]` message, and when the view or the connection state changes. The hex view prints one row of byte pairs for each read.

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| Field | Values |
| --- | --- |
| Connection state | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| Transmission mode | `direct` (at start) or `buffer` |
| Input context | `TRANSMIT`, `COMMAND` or `SHELL` |
| Pending bytes | Bytes held in the `buffer` mode editor, 0–4096 |
| Progress, shown while busy | `[sending <accepted>/<requested>]` during a write; `[memory busy; Ctrl+C cancels; input discarded]` during a memory command; `[macro busy; Ctrl+C cancels; input discarded]` during a macro (§5.5) |
| Log | `log on` or `log off` |
| Receive view | `view text` or `view hex` |

### 4.2 Commands and Keys

Press `:` in either mode to open the command line. Commands accept typed or pasted printable Unicode, including filenames, without Unicode normalization. Printable characters follow Python's `str.isprintable()`; control characters, nonprintable characters, surrogates and Unicode line or paragraph separators are rejected. Pasted Tab characters are inserted literally, while pressing `Tab` runs command completion. In `direct` and `buffer` modes, UART input accepts printable ASCII and Tab (§4.3).

| Command or key | Action |
| --- | --- |
| `:c` / `:connect` | Connect to the selected JTAG UART. |
| `:d` / `:disconnect` | Release the JTAG UART. `juart` stays open and keeps unsent input. |
| `:r` / `:reconnect` | Disconnect, then connect. |
| `:s` / `:status` | Print the connection state, mode, input context, pending bytes, progress, view, log, shell and last error. |
| `:i` / `:info` | Print the driver, cable, device, instance and state, then the driver's details as `metadata.<name>`, one `key: value` per line. |
| `:h` / `:help` | Print the command and key summary. |
| `:q` / `:quit`, `Ctrl+C` | Disconnect, stop the log and exit. Unsent `buffer` input is discarded with a notice of its byte count. During a memory command or macro, `Ctrl+C` requests cancellation and `juart` keeps running (§5.4–5.5). |
| `:direct`, `:buffer` | Switch the transmission mode. `:direct` needs an empty editor: send the line with `Enter` or clear it with `Esc` first. |
| `:hex <pairs>` | Send 1–4096 bytes given as two-digit hex pairs separated by spaces. Nothing is appended. The `buffer` editor must be empty. |
| `:view text`, `:view hex` | Choose how received bytes appear. `text` shows printable ASCII, Tab, CR and LF as they are and every other byte as `\xNN`. `hex` shows uppercase pairs. |
| `:mset <instance> <file>` / `:memset <instance> <file>` | Write an existing `.mif` or `.hex` file into a memory instance (§5.4). `:memeset` is also accepted. |
| `:mget <instance> <file>` / `:memget <instance> <file>` | Read a memory instance into a new `.mif` or `.hex` file (§5.4). |
| `:log start <path>` | Start a JSONL log in a new file and print `Logging to <absolute path>.` Quote a path that contains spaces. A leading `~` stands for your home directory. |
| `:log stop` | Close the log and print the last written sequence number. Without a running log it prints `Logging is not active.` |
| `:macro list`, `:macro show <name>`, `:macro run <name> [arg ...]` | List macros loaded with `--macro-file`, show a definition, or run a macro with arguments (§5.5). |
| `:! <command>`, `:!` | Run one shell command, or open an interactive shell. The session must be disconnected. |
| Any other name | `juart` prints `Unknown command: <name>. Use :help for available commands.` |
| `::` | Send a literal `:` in `direct` mode; insert it in `buffer` mode. |
| `Esc` | On the command line: cancel. In `buffer` mode: clear the editor. |
| `Backspace`, `Delete`, `Left`, `Right`, `Home`, `End` | Edit the `buffer` line or the command line. In `direct` mode `Backspace` sends `0x08`. |
| `Tab`, `Up`, `Down` on the command line | Complete command names, `:view` and `:log` arguments, and `:macro` subcommands and names (printing `Completions: ...` when several match); recall one of the last 100 successful commands. `:!`, `:hex`, `:log`, `:macro`, memory commands and failed commands are kept out of the history. |

### 4.3 Bytes Sent in `direct` and `buffer` Modes

| Input | `direct` mode | `buffer` mode |
| --- | --- | --- |
| Printable ASCII (`0x20`–`0x7E`) | Sent at once. `juart` does not echo it locally. | Inserted at the cursor, up to 4096 bytes. |
| `Tab` | Sends `0x09`. | Inserts `0x09`. |
| `Enter` | Sends CR (`0x0D`). | Sends the edited bytes and nothing else. With an empty editor it sends nothing. |
| `Backspace` | Sends `0x08`. | Deletes the character before the cursor. |
| `Ctrl+D` | Sends `0x04`. | Ignored. |
| CR or LF on demand | `Enter` sends CR; `:hex 0a` sends LF. | `:hex 0d` or `:hex 0a`, with an empty editor. |
| Non-ASCII text outside the command line | Rejected; not encoded as UTF-8. | Rejected; not encoded as UTF-8. |
| Pasted single line of printable text and Tab | ASCII and Tab in transmit context; printable Unicode and Tab in command context (§4.2). | ASCII and Tab in transmit context; printable Unicode and Tab in command context (§4.2). |
| Paste with a character invalid in its effective context | Rejected as a whole before any bytes are sent or editor or context changes occur. | Rejected as a whole before any bytes are sent or editor or context changes occur. |

`juart` checks the entire paste first, including context changes caused by `:` and `::`. For example, pasting `:macro run load_memory DMEM "images/更新.mif"` opens a command and accepts the filename, whereas pasting `::更新` returns to transmit context and rejects the whole paste.

- Text typed in `buffer` mode while disconnected stays in the editor. After `:c`, press `Enter` to send it.
- While a `buffer` or `:hex` write is in progress, `juart` refuses editing, new submissions and mode changes with a `Busy sending; ...` message. They work again when the write has finished.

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
   `juart` prints `Logging to <absolute path>.` and the status line shows `[log on]`.
2. Use the UART. Each line of the file is one JSON record with `timestamp` (UTC, microseconds), `sequence`, `event`, `driver` and `target` (`cable`, `device`, `instance`), plus the fields of its event:
   - `state`: `state` and `code`, written at each connection state change and when the log starts. After a failure, `code` names the cause (§6.2).
   - `tx`: `data`, the bytes the driver accepted, as lowercase hex
   - `rx`: `data`, the bytes received, as lowercase hex
   - `send_result`: `requested`, `accepted` and `uncertain`
3. Stop the log:
   ```text
   :log stop
   ```
   `juart` prints `Log stopped: last sequence N, unwritten 0.`

The log keeps recording while a `:!` shell runs, including when `Ctrl+C` is pressed in that shell. When `juart` quits or receives a termination signal (§2.3), it writes the final records and closes the file.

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
2. Write an existing file (`:memset` is the same command):
   ```text
   :mset DMEM "images/update.mif"
   ```
3. Read back into another new file and compare the files with a tool of your choice:
   ```text
   :mget DMEM "dumps/after.mif"
   ```

**Rules**

- The command uses the session's cable: the one given with `--cable`, or the one the session connected to. Other cables may be attached. A session with neither needs exactly one attached cable.
- The FPGA is the only device in that cable's chain. With more devices the command stops before any transfer, whatever `--device` selects.
- The instance name matches exactly one memory instance, and names are case-sensitive. The characters `*`, `?`, `[`, `]` and `\` are refused. When no instance or more than one has the name, the message lists the instances found as `index: name (depth x width)`.
- The file name ends in lowercase `.mif` or `.hex`. Quote a path that contains spaces. A leading `~` stands for your home directory. Relative paths start at the directory where `juart` was launched; Windows Python takes Windows paths.
- `:mset` reads an existing file. `juart` copies it before the transfer starts, so later edits to the file leave the running command unchanged.
- `:mget` writes a new file in an existing directory and refuses an existing file. The destination file system must support hard links, as NTFS, ext4 and APFS do. `juart` checks this before it releases the UART, by creating and removing `.juart-memory-<random>.probe` and `.juart-memory-<random>.probe-link` in the directory. On Linux and macOS the new file is readable and writable by its owner only (mode 0600).
- No write is in progress when the command starts.

**What happens to the UART**

`juart` releases the JTAG UART, runs the transfer, and connects again when the UART was connected before; a session that was disconnected stays disconnected. The mode and the `buffer` draft are kept, and nothing is sent. A failed reconnect is reported separately from the memory result; check `:s` and connect with `:c`. The messages of a write start with `Memory memeset:` and those of a read with `Memory memget:`.

**While the transfer runs**

- The output of the script appears in the terminal. More than 1 MiB of output, or a run longer than `--memory-timeout` (120 seconds by default, §2.4), stops the command.
- `Ctrl+C` cancels the command. Other keys and pastes are discarded.
- A stopped or cancelled `:mset` may have written part of the file. `juart` prints `Memory may be partially modified; read back before retrying. No automatic retry.` Read the instance back before the next write.

**One owner per account**

One `juart` process per OS account holds the hardware. A connected session holds it until it disconnects, so a second `juart` runs memory commands after the first has disconnected. `juart` 0.1.x and other JTAG programs are outside this arrangement: close them before running memory commands, and close every older `juart` session before upgrading.

The ownership records live in `XDG_STATE_HOME/juart` on Linux and macOS (`~/.local/state/juart` when `XDG_STATE_HOME` is unset, empty or relative) and in `%LOCALAPPDATA%\juart` on Windows. Leave these files in place. `juart` creates the directory, and each missing directory above it, for your account alone (mode 0700 on Linux and macOS). Every directory on the path must be one that no other account can replace: on Linux and macOS it belongs to you or to root and is writable by its owner only, or is a sticky directory such as `/tmp`. Otherwise `juart` prints `Memory state directory ancestry cannot be trusted: ...` with the directory; correct the ownership and permissions of that directory, or set `XDG_STATE_HOME` (on Windows `LOCALAPPDATA`) to a directory that only your account can modify.

`juart` stages files in the system temporary directory, which must be private to your user or a sticky directory such as `/tmp`.

When `juart` is killed during a memory command, the transfer is stopped with it and the record of the interrupted command stays behind. The next `juart` session then fails to connect with a message that contains `An unreconciled memory journal blocks hardware access.`, and `--list-cables` reports the same. In that session, `:d` clears the record once the old processes are gone and prints `Recovered an interrupted memory operation; its hardware result is unknown.`; `:c` then connects. While another `juart` process still holds the hardware, `:d` prints `Another juart process holds the hardware; its memory operation record remains.` The memory contents after an interrupted `:mset` are unknown; read them back.

**Linux**

Memory commands need kernel 5.3 or newer with `pidfd_open` and `pidfd_send_signal` available. `juart` checks this before it starts the transfer.

**macOS file handling**

On macOS, `juart` parses input files and writes dumps itself, following Quartus:

- MIF `ADDRESS_RADIX` and `DATA_RADIX` default to `HEX`; `DEC` data is signed.
- MIF `WIDTH` and `DEPTH` are required, and `WIDTH` must equal the instance width. A file with a smaller `DEPTH` leaves the remaining words 0; a file with a larger `DEPTH` supplies the first words.
- Addresses the file leaves out are 0, a later assignment replaces an earlier one, and `[a..b] : v0 v1;` repeats the value list across the range.
- Intel HEX keeps the low `WIDTH` bits of each word and ignores words beyond the depth. For widths that are multiples of 8, a record can hold several words. A line of a `.hex` file has at most 521 characters, the length of the longest Intel HEX record.
- For other widths, a HEX data record holds one word; a record with more is refused. Intel HEX supports word widths up to 2,040 bits; wider instances (up to 4,095 bits) use `.mif`.
- Input files are at most 64 MiB, for instances of up to 16,777,216 words and 4,095 bits. A file whose assignments write more than 67,108,864 words in total is refused, as is a MIF range with more values than addresses.
- An instance whose full dump could exceed 64 MiB is refused before any transfer: for example more than 1,398,098 words of 32 bits, or more than 3,947,573 words of 1 bit.
- Memory nodes of SLD version 1 and 2 are supported; current Quartus generates version 2. A version 0 node is refused with a message to rebuild the design with a current Quartus.
- On the DE0-CV the driver reads about 5,000 32-bit words per second and writes about 8,500.

### 5.5 Command Macros

Command macros and Unicode command input are part of version 0.4.0 and later.

A macro runs a named sequence of commands with positional parameters. Pass a TOML file when starting an interactive session:

```bash
juart --macro-file macros.toml
```

`juart` reads and validates the file once before connecting, prints `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].` when the file defines at least one macro (or the default `--macro-file` hint when `macros` is empty), and runs macros only when `:macro run` is entered. Restart `juart` with `--macro-file` after editing the file. `--macro-file` cannot be combined with `--list-drivers`, `--list-cables` or `--copy-examples`.

**Define and run a memory write**

Save this as `macros.toml`:

```toml
version = 1

[macros.load_memory]
parameters = ["memory", "file"]
steps = [
  { command = "mset", args = [{ param = "memory" }, { param = "file" }] },
  { command = "status", args = [] },
]
```

Prepare an existing valid `images/更新.mif` for the target memory instance (§5.4). After starting `juart` with the macro file, inspect the definition and run it when you want to write the board's memory:

```text
:macro list
:macro show load_memory
:macro run load_memory DMEM "images/更新.mif"
```

`:macro list` lists loaded macro names; `:macro show <name>` prints its parameters and steps with normalized command names (`mset` and `memset` appear as `memeset`, and parameter slots as `{param=<name>}`); `:macro run <name> [arg ...]` binds arguments in the order listed in `parameters`. Pass the exact number of declared parameters. `Tab` completes `:macro` subcommands and macro names.

For Windows, the equivalent invocation is:

```text
:macro run load_memory DMEM 'C:\FPGA images\更新.mif'
```

On the command line, single or double quotes may wrap a whole argument; backslashes stay literal, without backslash escapes or adjacent quoted fragments. In TOML, write Windows paths as single-quoted literal strings such as `'C:\FPGA images\更新.mif'`, or escape backslashes in double-quoted strings. Relative paths, including paths inside a macro, start at the directory where `juart` was launched, not the macro file's directory, and follow each command's path rules (§5.4).

**Schema and supported commands**

The TOML root table contains only `version = 1` and `macros`. Each `[macros.<name>]` table contains only `parameters` (an array of parameter names, or `[]`) and `steps` (an array of step tables). Each step table contains only `command` (a command name without `:`) and `args` (an array). Each item of `args` is either a literal string or `{ param = "<name>" }`, which supplies one bound string as the whole argument without reparsing spaces or quotes.

| Step command | `args` examples |
| --- | --- |
| `connect`, `disconnect`, `reconnect`, `status`, `info`, `help`, `direct`, `buffer` | `[]` |
| `view` | `["text"]` or `["hex"]` |
| `hex` | `["61 62 63 0d"]` (one string of 1–4096 byte pairs) |
| `log` | `["start", "logs/run.jsonl"]` or `["stop"]` |
| `mset` / `memset` / `memeset` | `["DMEM", "images/update.mif"]` |
| `mget` / `memget` | `["DMEM", "dumps/after.mif"]` |

Aliases such as `c`, `s`, `mset` and `memset` normalize to their canonical command names (`connect`, `status`, `memeset`). Each step checks the same conditions as the interactive command: for example, `hex` needs a connected UART and an empty `buffer` editor, `log start` needs a new output file, and `mget` needs a new `.mif` or `.hex` destination in an existing directory.

- The UTF-8 TOML file is at most 256 KiB and defines up to 64 macros. Each macro has 1–64 steps and up to 16 parameters. Each literal or supplied argument string is at most 16 KiB in UTF-8 and contains no NUL, CR or LF.
- Macro and parameter names match `[a-z][a-z0-9_-]{0,31}`. Parameter names are unique, every declared parameter is used at least once, and every reference names a declared parameter.
- Unknown fields, wrong types, unknown commands and wrong argument counts are rejected. Write argument values as TOML strings, not numbers or booleans.
- Steps use the commands in the table above; shell (`!`), quit (`quit` or `q`) and nested `macro` steps are rejected. Command names are fixed strings, parameter references replace whole arguments, and steps run once in order without loops, waits or receive matching.

**Execution, failure and cancellation**

When `:macro run` starts, `juart` binds all parameters and validates every step's arguments before running step 1, so an invalid argument in a later step stops the macro before any step runs. File and hardware checks run just before each step, so an earlier `mget` step can create the input file for a later `mset` step.

Steps run one after another. Memory steps use the same hardware lease, guard checks, file staging, cleanup and UART reconnect rules as interactive `:mset` and `:mget` (§5.4). A `hex` step waits until the driver has accepted all of its bytes before the next step starts; it does not wait for received bytes from the FPGA. If a step, transport operation or cleanup fails, the macro stops at that step: completed steps stay in effect, accepted bytes are not resent, and an interrupted `:mset` may have written part of the file.

While a macro runs, the status line shows `[macro busy; Ctrl+C cancels; input discarded]`, received data continues to appear, and keys and pastes other than `Ctrl+C` are discarded. `Ctrl+C` cancels the macro instead of quitting `juart`: an active memory transfer is cancelled and cleaned up, any other active step finishes its current operation, and no further step starts. The `buffer` draft and cursor stay in place. A termination signal (§2.3) waits for cleanup and leaves the UART disconnected.

`juart` prints `Macro <name>: step <i>/<n> (<command>).` as each step starts, and `Macro <name>: completed.` or `Macro <name> stopped at step <i> (<command>): <reason>.` when the run ends. The fixed step-start and completion notices omit argument values; on failure, `<reason>` includes the failing command's error message, which may contain argument-derived values such as file paths. `:macro` commands are kept out of command history.

---

## 6. Troubleshooting

### 6.1 Send and Input Errors

| Message | What `juart` did | What to do |
| --- | --- | --- |
| `Send stopped: accepted 0/N, uncertain=False; buffer retained for explicit retry.` | Sent nothing and kept the editor line. | Fix the connection (`:r`), then press `Enter`. |
| `Send stopped: accepted 0/N, uncertain=False; queued direct input discarded.` | Sent nothing in `direct` mode and dropped the keys that were waiting. | Fix the connection (`:r`), then type again. |
| `Send stopped: accepted 0/N, uncertain=False. Retry explicitly: :hex ...` | Sent nothing and printed the command to repeat. | Fix the connection, then run the printed `:hex` command. |
| `Send stopped: accepted A/N, uncertain=... Snapshot: ... Re-enter deliberately; no automatic replay.` | The driver accepted `A` bytes, or cannot tell how many. The editor is cleared and the payload is printed. | Check the state of the device, then enter the remaining bytes yourself. |
| `Transport failed: Write made no progress.` | No byte was accepted within `--write-timeout`, so `juart` closed the connection. | Check that the design reads its JTAG UART, then `:c`. `--write-timeout` sets a longer wait (§2.4). |
| `Transport failed: ...` | Closed the connection after a driver error; the state passes through `error` to `disconnected`. | Check the cable and board, look at `:s`, then `:c`. |
| `Only printable characters are accepted in commands.` | Rejected a nonprintable command character. | Use printable characters (§4.2). |
| `Paste rejected: use single-line printable characters/Tab in commands without CR/LF.` | Rejected the whole paste because a character was invalid in command context. | Remove controls, line breaks and other nonprintable characters. Pasted Tab is allowed. |
| `Only printable ASCII is accepted.`, `Only printable ASCII and Tab are accepted.` | Rejected non-ASCII or unsupported control input in transmit context. | Use ASCII/Tab for data entry or `:hex` for explicit bytes. |
| `Paste rejected: use single-line printable ASCII/Tab without CR/LF.` | Rejected the whole paste because a character was invalid in transmit context, including after `::`. | Use ASCII/Tab for UART data; put printable Unicode filenames on the command line. |

### 6.2 Connection and Driver Errors

| Message or symptom | Cause | What to do |
| --- | --- | --- |
| `Quartus requires native Windows x64 or Linux x64 Python and matching libraries.` | The Python that runs `juart` is not x64 Windows or x64 Linux. | Install x64 Python. On macOS, use the `macos` driver. |
| `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; ...` | No Quartus directory is configured, and `PATH` holds no `jtagconfig` or `quartus_stp` of an installation. | Set either one, or put the Quartus tools on `PATH` (§2.1). |
| `Missing Quartus x64 libraries/tools: ...` | The directory lacks the files listed in §1.1. | Point to the right directory; check with `--list-drivers`. |
| `Unable to connect to the local JTAG server; ...` | The Quartus JTAG server is not running. | Run `jtagconfig --debug` from the same Quartus installation; start `jtagd` on Linux. |
| `Cable unavailable; ...`, `Cable unplugged; ...`, `JTAG board unavailable; ...` | The cable or the board is disconnected, unpowered, or lacks its driver or permissions. | Check power and cabling, confirm the cable in `--list-cables`, then `:c`. |
| `No JTAG cable found. ...` | No cable is attached, or its OS driver or the JTAG server does not show it. On macOS the message says so when a USB-Blaster II is attached (§7.1). | Check the cable and its driver, confirm it in `--list-cables`, then `:c`. |
| `Several JTAG cables found: ... Select one with --cable.` | More than one cable is attached. The message lists them. | Pass one of the listed identifiers with `--cable`. |
| `Requested cable ... is unavailable; ...` (Windows, Linux), `Cable ... is not connected; ...` (macOS) | The identifier given with `--cable` matches no attached cable. | Run `--list-cables` and pass a current identifier. |
| `No JTAG UART found on ...; is the FPGA programmed with a design that contains a JTAG UART?` | The FPGA is not configured, or its current design has no JTAG UART. A design loaded into SRAM is lost if unplugging USB also cuts board power. | Load or reload a design with a JTAG UART (§1.4), then run `:c`. If macOS reports that the old cable ID is no longer connected, restart with the current ID (§2.2). |
| `Several JTAG UARTs found: ... Select one with --device and --instance.` | The chain holds more than one JTAG UART. The message lists them as device and instance pairs. | Pass one of the listed pairs with `--device` and `--instance`. |
| `No JTAG UART with instance N on ...` (Windows, Linux), `No JTAG UART with --instance N on ...` (macOS) | No JTAG UART has the number given with `--instance`. The message lists the ones found. | Pass a listed number. |
| `No UART matches --device and --instance; ...`, `Multiple cables available; ...`, `Multiple UARTs available; ...` | The Quartus library found no single JTAG UART for the given `--cable`, `--device` and `--instance`. | Compare the values with `jtagconfig --debug` (§2.2). |
| `--device N is outside the JTAG chain of M device(s).` (macOS) | `--device` is larger than the number of devices in the chain. | Pass a position from 1 to M. |
| `Incomplete UART scan at device N: ...` (macOS) | The driver could not read the SLD hub of that device. | Pass `--device` with the position of the FPGA that holds the JTAG UART, so that only it is scanned. |
| `No JTAG device answered (TDO stuck low); ...` or `(TDO stuck high)` (macOS) | The board is unpowered, or the cable is not connected to it. | Check the power and the JTAG connection, then `:c`. |
| `UART is already owned by another program` | Another program has the JTAG UART open. | Close it, then `:c`. |
| `UART incompatible with this Quartus library version.` | The design's JTAG UART and the Quartus libraries do not match. | Use the Quartus version that built the design. |
| `Missing native library ...` or `Cannot load ...` (macOS) | `libftdi` or `libusb` is missing or built for another architecture. | Run `brew install libftdi libusb` with the Homebrew that matches Python, or set `JUART_LIBFTDI` and `JUART_LIBUSB` (§2.1). |
| `USB-Blaster cable is already in use: ...` (macOS) | Another program holds the cable. | Quit it, then `:c`. |
| `macOS worker ended unexpectedly ...` (macOS) | The driver's worker process ended; the message gives its exit status when known. | `:c` starts a new worker. |
| `Connection failed: ... timed out ...` | The connect took longer than `--connect-timeout`, or the driver did not answer. | Check the cable and board power, then `:c`. `--connect-timeout` sets a longer limit (§2.4). |
| `... Hardware ownership is busy or uncertain; ...` | Another `juart` session holds the hardware, or a memory command of a process that still runs has a record. | Disconnect the other session, then `:c`. The record of a killed process is cleared at the next start or by `:d` (§5.4). |
| `Memory state directory ancestry cannot be trusted: ...` | Another account can replace a directory on the path to the state directory. The message names it. | Correct that directory, or set `XDG_STATE_HOME` (on Windows `LOCALAPPDATA`) as §5.4 describes. |
| `Cannot confirm release ...`, `Release failed; transport ownership is unconfirmed: ...` | A worker process did not exit in time. | Run `:d` again until the status line shows `[disconnected]`. |

In the log (§5.2), the `state` record written after a failure carries a `code` that names the cause. Both drivers use the same names:

| `code` | Cause |
| --- | --- |
| `target` | The selection: no cable or JTAG UART, several of them, an identifier that matches nothing, or a chain or SLD hub the driver cannot use. |
| `driver` | The cable: unavailable, unplugged, or blocked by its OS driver or permissions. |
| `connection` | The link to the board: no power, no JTAG connection, or a link that broke during use. |
| `contention` | Another program holds the cable or the JTAG UART. |
| `library` | A native library or tool is missing or does not load. |
| `server` | The Quartus JTAG server does not answer (`quartus` driver only). |
| `timeout` | A limit of §2.4 was reached, or the driver did not answer in time (including a `macos` write whose worker deadline expires with no accepted bytes). When driver writes return without accepting any bytes until the session deadline expires, the session logs `stalled`; a raw session write timeout logs `write_timeout`; and on `quartus` a write deadline that interrupts an in-flight worker call can log `cancelled` (or `release` if worker cleanup fails). |

Other codes name the step that failed, such as `discovery` (the `jtagconfig` scan), `installation` (no usable Quartus directory), `worker` (the worker process ended), `release` (hardware ownership busy, blocked by an interrupted memory journal, or untrusted state directory), and `release_failed` or `memory_release_failed` (a release that could not be confirmed).

### 6.3 Logging Errors

- **The file exists or the path is invalid**: `:log start` prints one `Log command failed: ...` line with the reason, and the UART session continues. Choose a new file name.
- **A log is already running**: `:log start` prints `Log command failed: logging is already active`. Run `:log stop` first.
- **More than 256 records waiting, or a disk error**: logging stops with a message that includes `last_written`, and the UART session continues. Check disk space and permissions, then start a new log file.

### 6.4 Memory Command Errors

| Message | Cause | What to do |
| --- | --- | --- |
| `Memory preflight failed: ...` | `juart` refused the command before it released the UART: a wrong argument, a missing input file, an existing output file, a directory without hard links, or a session that is busy. The UART stays as it was. | Correct what the message names and run the command again. |
| `Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; ...` (macOS) | The Python that runs `juart` has no Tcl. | Install `juart` with a Python that includes Tcl (§1.3). |
| `juart memory guard: Memory cable '...' (the session's selected cable) was not found. ...` | The session's cable is no longer attached. The message lists the cables found. | Attach the cable again, or start `juart` with a current `--cable`. |
| `juart memory guard: Memory operations without a selected cable require exactly one hardware cable; ...` | The session has no cable selected, and none or several are attached. | Connect with `:c`, or start `juart` with `--cable`. |
| `juart memory guard: Memory operations require exactly one device` | The cable's chain holds more than one device. | Use a chain with a single device (§7.1). |
| `Memory command failed: Memory operations require the sole device (device 1).` | The session selects a device other than 1. | Use a chain with a single device (§7.1). |
| `juart memory guard: No editable memory instance is named '...' (names are case-sensitive). ...` | No memory instance has that name. The message lists the instances found. | Use a listed name, with the same upper and lower case. |
| `juart memory guard: The design has no editable memory instances; ...` | The loaded design has no memory instance that can be edited in-system. | Load a design that has one, such as the bundled `echo_memory`. |
| `juart memory script error: ...` | The memory script raised an error. The Tcl stack follows, with the file and line. | Correct the script, or use the bundled scripts. |
| `Memory command failed: ... operation timed out.` | The run took longer than `--memory-timeout`. | Read the instance back after a write, and set a longer limit (§2.4). |
| `Cannot publish memory dump to ...` | The memory was read, and the output file could not be created under its name. | Choose a new file name and run `:mget` again. |
| `... has unsupported node version 0; supported versions are 1 and 2 ...` (macOS) | The design contains a version 0 memory node. | Rebuild the design with a current Quartus. |
| `HEX line N: line has ... characters; the longest Intel HEX record has 521` (macOS) | A line of the `.hex` input file is longer than an Intel HEX record. | Correct the file. |
| `Intel HEX cannot hold W-bit words (limit 2040); use .mif` (macOS) | The memory instance is wider than 2,040 bits, the widest word an Intel HEX record can hold. | Use a `.mif` file instead. |

---

## 7. Supported and Tested Configurations

### 7.1 Supported Configurations

| Item | Windows and Linux (`quartus` driver) | macOS (`macos` driver) |
| --- | --- | --- |
| Cables | Local cables that Quartus `jtagconfig` lists | USB-Blaster, USB IDs `09fb:6001`–`09fb:6003` |
| JTAG chain | Chains that Quartus scans; select the FPGA with `--device` | Up to 16 Intel/Altera devices; select the FPGA with `--device` |
| JTAG UART | One per session, instance 0–255 | One per session, instance 0–255 |
| Memory commands | The session's cable, with one device in its chain; run by `quartus_stp` | The session's cable, with one device in its chain; run by the driver |

- The macOS driver recognises USB-Blaster II (USB IDs `09fb:6010` and `09fb:6810`) and does not open it; such a cable is absent from `--list-cables`.
- On macOS, every device in the chain is an Intel/Altera device with a 10-bit instruction register.
- The macOS driver reads one SLD hub per device. Nodes behind a nested hub are not scanned.
- On macOS, the driver looks for JTAG UART nodes and passes over every other SLD node in the design, such as Nios II and Nios V debug modules, In-System Sources and Probes, in-system memory and Signal Tap. A device without an SLD hub, such as an FPGA that is not configured, holds no JTAG UART and is passed over as well.
- On macOS, the scan covers every device in the chain; with `--device` it covers that device only. A device whose SLD hub cannot be read stops the connect with `Incomplete UART scan at device N: ...`.
- On Windows and Linux, automatic target selection requires every device in the chain to return node records from `jtagconfig --nodes`; when another device returns none, select the target explicitly with `--device` and `--instance`.
- On every platform, a JTAG UART sits directly under its device's SLD hub and has an instance number of its own on that device. Two JTAG UARTs with the same instance number on one device are refused.
- Memory commands use the session's cable and need one device in its chain (§5.4).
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
| `JUART_RUN_HARDWARE=1` | Enables the echo tests of `tests/test_hardware.py` on a real board, with either driver (§8.3). |
| `JUART_HARDWARE_CABLE` | Cable identifier for the board tests, as `--list-cables` prints it. Required. |
| `JUART_HARDWARE_ROOT` | Quartus installation directory for the board tests. Required with the `quartus` driver. |
| `JUART_HARDWARE_DRIVER` | Driver for the board tests: `auto` (the default), `quartus` or `macos`, as for `--driver`. |
| `JUART_HARDWARE_DEVICE`, `JUART_HARDWARE_INSTANCE` | Device and JTAG UART instance for the board tests. With the `quartus` driver the defaults are `1` and `0`; the `macos` driver selects the only JTAG UART on the cable. |
| `JUART_RUN_QUARTUS_MEMORY=1` | On Windows and Linux, enables `tests/test_quartus_memory_hardware.py`, the memory round trip on a real board (§8.4). It uses the `JUART_HARDWARE_*` variables above. |
| `JUART_QUARTUS_MEMORY_INSTANCE` | Memory instance name for that test. Required. |
| `JUART_RUN_MACOS_MEMORY=1` | On macOS, enables `tests/test_macos_memory_hardware.py`, the memory round trip on a real board (§8.4). |
| `JUART_MACOS_MEMORY_INSTANCE` | Memory instance name for that test. Required. |
| `JUART_MEMORY_GOLDENS` | Directory of memory dumps written by Quartus. `tests/test_memfile.py` compares its own output with these files. |
| `JUART_TEST_WHEEL`, `JUART_TEST_SDIST` | Absolute paths of a wheel and a source archive from one `uv build`. `tests/test_installed_package.py` installs each into a temporary environment with `UV_OFFLINE=1`; pass a pre-seeded uv cache in `JUART_TEST_UV_CACHE_SEED` or set `UV_OFFLINE=0` so Hatchling is available when building the sdist. |
| `JUART_RUN_MACOS_LOADER=1` | On macOS, loads the two Homebrew libraries from their real paths in a child process. No USB access. Used by `tests/test_macos_native.py` and `tests/test_installed_package.py`. |
| `JUART_RUN_MACOS_FIXTURES=1` | On macOS, compiles small test libraries with `clang` and checks how `tests/test_macos_native.py` reports libraries that fail to load. |

### 8.3 Hardware Echo Test

The board must already hold a design that returns every byte, such as the bundled `echo`. The test does not program or reset the board, and it never sends `0x04`. A missing variable skips the board tests with a message that names it.

```powershell
# PowerShell: set the Quartus directory and the cable name from --list-cables
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
uv run pytest -q tests/test_hardware.py
# Clear the variable when done
Remove-Item Env:JUART_RUN_HARDWARE
```

```bash
# Linux: the Quartus directory and the cable name from --list-cables
JUART_RUN_HARDWARE=1 JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_hardware.py
```

```bash
# macOS: the cable identifier from --list-cables
JUART_RUN_HARDWARE=1 JUART_HARDWARE_CABLE='usbblaster:6001:1:2:-' uv run pytest -q tests/test_hardware.py
```

### 8.4 Memory Round-Trip Tests

The board must already hold a design with a JTAG UART and a writable memory instance, such as the bundled `echo_memory`. On macOS, Python must include Tcl (§1.3).

```bash
# macOS
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=DMEM uv run pytest -q tests/test_macos_memory_hardware.py
```

```bash
# Linux; on Windows set the same variables with $env:NAME = "value"
JUART_RUN_QUARTUS_MEMORY=1 JUART_QUARTUS_MEMORY_INSTANCE=DMEM JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_quartus_memory_hardware.py
```

Each test reads the instance into `.mif` and `.hex` files, writes the inverted contents, reads them back and compares, then writes the original contents again and checks them. It does not program the FPGA.

---

## 9. Third-Party Notices

- **intel_jtag_uart**: the macOS driver modules `_macos_usbblaster.py`, `_macos_jtag.py` and `_macos_atlantic.py` derive from [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) by Tom Verbeure, used under the MIT License. Each file carries the copyright notice and licence text.
- **Bundled FPGA example sources**: the UART echo sources and the RAM wrapper are redistributed with permission from their provider, with the original source comments and `fpga/SOURCE_REFERENCES.txt` kept. The RAM wrapper has parameter and read-during-write mode adjustments for Quartus 25.1. The Tcl examples, build configuration and timing constraints written for this project are under the MIT License. The HDL instantiates Quartus primitives; their implementations, vendor libraries, tools, drivers and bitstreams are outside this package, and permission to include the HDL grants no rights to Altera/Intel software or IP. The full text is in [`src/juart/examples/NOTICE`](../src/juart/examples/NOTICE).
- **juart-cli**: released under the [MIT License](../LICENSE).
