[English](https://github.com/snowykr/juart-cli/blob/main/README.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/README.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/README.ko.md)

# juart-cli

`juart` is an interactive JTAG UART terminal for Intel/Altera FPGAs, with commands that read and write in-system memory.

## Supported Platforms

| OS | What to install | Cables and driver |
| --- | --- | --- |
| Windows x64 | Quartus or the standalone Quartus Programmer, and the cable's OS driver | Cables listed by Quartus `jtagconfig`; `quartus` driver |
| Linux x64 | Quartus or the standalone Quartus Programmer, with cable access for its JTAG server | Cables listed by Quartus `jtagconfig`; `quartus` driver |
| macOS arm64 / x86_64 | Homebrew `libftdi` and `libusb`; no Quartus | USB-Blaster (USB IDs `09fb:6001`–`09fb:6003`); built-in `macos` driver |

Every platform needs 64-bit Python 3.12 or newer and an FPGA that already holds a design with a JTAG UART. Section 7 of the [user guide](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) lists the supported and tested configurations.

## Install

```bash
uv tool install juart-cli
```

With pip, run `python -m pip install juart-cli` inside a virtual environment.

On macOS, install the two libraries first. The `macos` driver is part of version 0.3.0 and later:

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

To run the development version on any platform, install from the repository with `uv tool install git+https://github.com/snowykr/juart-cli`.

For `libftdi` and `libusb` outside Homebrew, set `JUART_LIBFTDI` and `JUART_LIBUSB` to the absolute paths of the two library files.

## First Session

Load a JTAG UART design onto the board first; the Bundled Examples section below provides one that echoes every byte.

Windows (PowerShell):

```powershell
# Needed only when the Quartus tools are not on PATH
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-cables
juart
```

Linux:

```bash
# Needed only when the Quartus tools are not on PATH
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-cables
juart
```

macOS:

```bash
juart --list-cables
juart
```

On Windows and Linux, `juart` finds Quartus through `jtagconfig` or `quartus_stp` on `PATH`. `QUARTUS_ROOTDIR` or `--quartus-root` names the installation directly and takes priority.

`--list-cables` prints one identifier per cable. `juart` starts with the line `[juart] Type : to enter a command - :h shows help, :q quits.` With one cable, one FPGA and one JTAG UART it connects at once, prints `[juart] Connected: cable <cable>, device 1, instance 0.`, and the status line reads `[connected] [direct] [TRANSMIT] [pending 0 bytes] [log off] [view text]`. With more than one, `juart` lists the cables or JTAG UARTs it found; select the target with `--cable`, `--device` and `--instance`.

| Type | Result |
| --- | --- |
| `a` | `juart` sends the byte at once. The echo design returns it, and `[RX] a` appears. |
| `:h` | Prints the command and key summary. |
| `:d` | Releases the JTAG UART; the status line shows `[disconnected]`. `:c` connects again. |
| `:q` | Disconnects and exits. |

## Commands

Press `:` to open the command line. `Tab` completes a command name, `Up` and `Down` recall earlier commands, and `Esc` cancels.

Command entry and paste accept printable Unicode without normalization, including Japanese/Korean macro and path arguments. Pasted tabs are allowed; CR/LF and other control characters are rejected. Unicode support is command-only: UART text input in `direct` and `buffer` modes remains ASCII, and `:hex` sends explicitly specified bytes.

| Command | Action |
| --- | --- |
| `:c` / `:connect` | Connect to the selected JTAG UART. |
| `:d` / `:disconnect` | Release the JTAG UART. `juart` stays open and keeps unsent input. |
| `:r` / `:reconnect` | Disconnect, then connect. |
| `:s` / `:status` | Show the connection state, mode, pending bytes, view, log, shell and last error. |
| `:i` / `:info` | Show the driver, cable, device, instance, state and driver details, one `key: value` per line. |
| `:h` / `:help` | Show the command and key summary. |
| `:q` / `:quit` | Disconnect and exit. `Ctrl+C` does the same except during a memory command or macro, when it requests cancellation. |
| `:direct` | Send each key at once (the start-up mode). `Enter` sends `0x0D`, `Tab` `0x09`, `Backspace` `0x08` and `Ctrl+D` `0x04`. |
| `:buffer` | Edit a line of up to 4096 bytes. `Enter` sends exactly those bytes, with no CR or LF added. |
| `:hex <pairs>` | Send 1–4096 bytes given as two-digit hex pairs, for example `:hex 61 62 0d`. |
| `:view text\|hex` | Show received bytes as text or as hex pairs. |
| `:mset <instance> <file>` / `:memset` | Write a `.mif` or `.hex` file into a memory instance. `:memeset` is also accepted. |
| `:mget <instance> <file>` / `:memget` | Read a memory instance into a new `.mif` or `.hex` file. |
| `:log start <path>`, `:log stop` | Record the session in a new JSONL file; stop the recording. |
| `:macro list`, `:macro show <name>`, `:macro run <name> [arg ...]` | List loaded macros, show a definition, or run it with arguments. |
| `:! [command]` | Run a shell command, or open a shell, while disconnected. |
| `::` | Send a literal `:` (in `buffer` mode, insert it). |

## Memory Read and Write

```text
:mget DMEM before.mif
:mset DMEM update.mif
```

`DMEM` is the 256-word, 32-bit memory instance of the bundled `echo_memory` design. `:mget` reads the instance into a new file and refuses an existing one; `:mset` writes a file into the instance. `juart` releases the JTAG UART for the transfer and reconnects afterwards. Windows and Linux run the transfer with Quartus `quartus_stp`; the macOS driver runs it itself. Memory commands use the session's cable, and the FPGA must be the only device in that cable's chain; a session without a selected cable needs exactly one cable attached. One transfer may take up to 120 seconds, or the time set with `--memory-timeout`. Section 5.4 of the [user guide](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) covers file rules and limits.

## Command Macros

Macros and Unicode command input require version 0.4.0 or later. Before 0.4.0 is published, use the repository/development installation described above.

Named macros run parameterized sequences of existing commands, including `:mset` and `:mget`, one step at a time. Select a TOML file explicitly with `juart --macro-file macros.toml`; it loads once before connection, with no automatic discovery, reload or execution. Steps use literal arguments or whole-argument parameter references, not shell commands or arbitrary UART text.

Execution stops on failure. `Ctrl+C` requests cooperative cancellation: the current action may finish, but no next step starts. Completed effects are not rolled back. See [user guide §5.5](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md#55-command-macros) for the schema and an example.

## Shell Handoff and Logging

```text
:d
:! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;design.sof"
:c
```

`:!` runs a command in your shell while `juart` is disconnected, so another tool can use the cable. Unsent input stays in place, and `:c` resumes the session.

```text
:log start run-01.jsonl
:log stop
```

The log holds one JSON record per line for sent bytes, received bytes and connection state changes. `:log start` creates a new file, refuses an existing one, and prints `Logging to <absolute path>.`

## Bundled Examples

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`--copy-examples` copies two FPGA designs and the memory scripts into a new directory. `echo` returns every byte it receives, and `echo_memory` adds the `DMEM` memory instance; build that one with `build.tcl echo_memory`. Both target the DE0-CV board (Cyclone V 5CEBA4F23C7), and the build needs Quartus with Cyclone V support. The build writes `build/<design>/output_files/<design>.sof`.

`juart` does not program FPGAs. Quartus Programmer (`quartus_pgm`) on Windows or Linux loads the `.sof`, and the design stays loaded until the board loses power. If unplugging USB also cuts board power, reload the design before running `:connect`. In both designs the byte `0x04` (`Ctrl+D` in `direct` mode) stops the echo until `KEY[1]` is pressed.

## Options

| Option | Description |
| --- | --- |
| `--list-cables` | Print the cables the driver finds, one per line, and exit. |
| `--list-drivers` | Print whether each driver's files are present, and exit. |
| `--cable CABLE` | Cable identifier, exactly as `--list-cables` prints it. |
| `--device DEVICE` | Position of the FPGA in the JTAG chain, starting at 1. The default is the only device with a JTAG UART. |
| `--instance INSTANCE` | JTAG UART instance, 0–255. The default is the only instance. |
| `--driver {auto,quartus,macos}` | Driver. `auto` (the default) selects `macos` on macOS and `quartus` on Windows and Linux. |
| `--quartus-root QUARTUS_ROOT` | Quartus installation directory on Windows and Linux; overrides `QUARTUS_ROOTDIR`. Without either, `juart` finds the installation through `jtagconfig` or `quartus_stp` on `PATH`. |
| `--shell SHELL` | Shell for `:!`. The default is `COMSPEC` on Windows and `SHELL` elsewhere. Windows takes `cmd`, PowerShell or a POSIX shell; macOS and Linux take any shell. |
| `--hdl-dir HDL_DIR` | Directory with your own `memset.tcl` and `memget.tcl`. The default is the bundled scripts. |
| `--macro-file PATH` | Load command macros from this TOML file once before connection; runs no macro automatically. |
| `--connect-timeout SECONDS` | Time limit for a connect and for `--list-cables`, 0.1–60. The default is 3. |
| `--write-timeout SECONDS` | Time limit per write request, not for an entire block, 0.1–60. The default is 2. Expiry fails the send and disconnects the UART. |
| `--memory-timeout SECONDS` | Time limit for one `:mset` or `:mget` run, 0.1–3600. The default is 120. |
| `--copy-examples DIRECTORY` | Copy the bundled scripts and FPGA sources into a new directory, and exit. |
| `--version`, `--help` | Print the version or the option summary, and exit. |

The session submits chunks of at most 256 bytes. On macOS, each write returns after the first positive accepted prefix; the session retries only the remaining suffix with a fresh timeout. The timeout resets when accepted progress returns, not on zero acceptance or receive-only activity. Quartus returns after acceptance and flush, so its completion boundary differs.

## Documentation

- User guide: [English](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md)
- Changes in each release: [CHANGELOG.md](https://github.com/snowykr/juart-cli/blob/main/CHANGELOG.md)
- Release procedure for maintainers: [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md)

## Development

```bash
uv sync
uv run ruff check src tests
uv run pytest
```

Section 8 of the user guide describes the test suite and its opt-in hardware tests.

## Third-Party Notices

- The macOS driver modules `_macos_usbblaster.py`, `_macos_jtag.py` and `_macos_atlantic.py` derive from [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) by Tom Verbeure, used under the MIT License. Each file carries the copyright notice and licence text.
- The bundled UART echo sources and RAM wrapper are redistributed with permission from their provider. [`src/juart/examples/NOTICE`](https://github.com/snowykr/juart-cli/blob/main/src/juart/examples/NOTICE) has the full notice.
- `juart-cli` itself is released under the [MIT License](https://github.com/snowykr/juart-cli/blob/main/LICENSE).
