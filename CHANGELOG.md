# Changelog

All notable changes to juart-cli are recorded in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[PEP 440](https://peps.python.org/pep-0440/) (`X.Y.Z`, with `X.Y.ZaN`, `X.Y.ZbN` or `X.Y.ZrcN`
for prereleases). Release dates are the UTC date of publication.

## [Unreleased]

### Changed

- The connection guides explain when to reload an FPGA design after USB power loss and how to retry JTAG UART discovery. (#55)
- The READMEs, user guides and repository guidelines describe the 0.4.0 startup notices, status badges, command completion, log error codes, memory limits and macro rules across English, Japanese and Korean.

## [0.4.0] - 2026-12-07

### Added

- `--macro-file` loads explicitly selected TOML command macros; `:macro list`, `:macro show`, and `:macro run` inspect and execute parameterized sequences with existing memory safety, delivery-aware sends, and cooperative cancellation. (#49)

### Fixed

- Command typing and paste accept printable Unicode for macro parameters and paths while direct and buffered UART input remain ASCII-only; invalid paste is rejected before any input is applied. (#52)
- The macOS driver returns accepted write prefixes so a slow, progressing send receives a fresh timeout for its remaining bytes instead of timing out on the whole block. (#47)

## [0.3.0] - 2026-12-07

### Added

- A native macOS backend. JTAG UART sessions and the memory commands (`:mset` / `:memeset`, `:mget` / `:memget`) run on macOS over a USB-Blaster I with Homebrew `libftdi` and `libusb`, without Quartus. `--driver auto` selects `macos` on macOS, and `--list-drivers` and `--list-cables` support it. (#7)
- Bundled example Tcl scripts (`memset.tcl`, `memget.tcl`) and FPGA test designs for the DE0-CV (UART echo, and UART echo with editable memory) in the wheel and the source distribution. (#6)
- `--copy-examples DIRECTORY` copies the bundled scripts and FPGA examples to a new directory. (#6)
- `--connect-timeout`, `--write-timeout` and `--memory-timeout` set the time limits for a connect and `--list-cables` (0.1 to 60 seconds, default 3), for a send that waits for the JTAG UART to accept data (0.1 to 60 seconds, default 2) and for one memory command (0.1 to 3600 seconds, default 120). (#45)
- Quartus is found through `jtagconfig` or `quartus_stp` on `PATH` when neither `--quartus-root` nor `QUARTUS_ROOTDIR` is set. A directory that holds the installation in a `quartus` or `qprogrammer` subdirectory is accepted as the Quartus directory. (#40)
- `JUART_LIBFTDI` and `JUART_LIBUSB` give the macOS driver the absolute paths of its `libftdi` and `libusb` files. (#44)
- `:memset` names the memory write command, beside `:mset` and `:memeset`. (#42)
- On macOS and Linux, `--shell` takes any shell: `csh` and `tcsh` run a command with `-c`, and with any other shell `:!` opens that shell and `:! <command>` runs through `/bin/sh -c`. (#42)
- A start-up line that names `:h` and `:q`, and a `Connected: cable ..., device ..., instance ...` line after each connect. (#42)
- On macOS, memory scripts can call `package require ::quartus::insystem_memory_edit` and `post_message`. (#41)
- The hardware echo tests run with either driver, selected with `JUART_HARDWARE_DRIVER`, and `JUART_RUN_QUARTUS_MEMORY=1` enables a memory round-trip test for the Quartus driver. (#40)
- `CHANGELOG.md`, included in the source distribution. The notes of each GitHub release come from it. (#39)
- Project links, the author, keywords and classifiers in the package metadata. (#39)
- `src/juart/examples/NOTICE`, the notice for the bundled FPGA sources, is listed as a license file in the package metadata beside `LICENSE`. (#45)

### Changed

- The memory commands use the bundled example scripts by default. `--hdl-dir` selects a directory with custom `memset.tcl` / `memget.tcl` scripts. (#6)
- The memory commands use the session's cable, given with `--cable` or found when the session connects, and other cables may stay attached. A session without a cable needs exactly one attached cable. The FPGA is the only device on the cable's chain. (#41)
- A failed cable or JTAG UART selection says what was found and which option selects it: `No JTAG cable found. ...`, `Several JTAG cables found: ... Select one with --cable.`, `No JTAG UART found on ...; is the FPGA programmed with a design that contains a JTAG UART?` and `Several JTAG UARTs found: ... Select one with --device and --instance.` (#40, #44)
- The text view prints received data as whole lines however the bytes arrive. Text without a line end appears after 0.1 seconds without new data. (#42)
- `SIGTERM`, `SIGHUP` and `SIGBREAK` end `juart` the way `:q` does: the UART is released, the log is closed, the terminal is restored, and the exit status is 128 plus the signal number. (#42)
- `:log start` prints `Logging to <absolute path>.` and accepts a leading `~`, `:log stop` without a log prints `Logging is not active.`, and a failure prints one `Log command failed: ...` line. (#42)
- A missing or unusable shell is reported as `Shell unavailable: ...` when `:!` is first used, and each message names `--shell`. (#42)
- `--help` describes every option and ends with examples. A `--device` or `--instance` value outside its range is a usage error with exit status 2. (#42)
- `:info` prints one `key: value` per line, and the message for an unknown command names it. (#42)
- On macOS, a failure carries the state code `target`, `driver`, `connection`, `contention`, `library` or `timeout`, the names the Quartus driver uses, and its message has no `[Errno -N]` prefix. (#44)
- The memory guard accepts `-hardware_name` and `-device_name` in either order, prints a script error as `juart memory script error:` with its Tcl stack, and lists the instances found when the instance name matches none or several. (#41)
- `:mget` checks that the destination directory takes new files and hard links before it releases the UART. A failure to create the dump file reads `Cannot publish memory dump to <file>: ...`. (#41)
- On macOS, a `.hex` line longer than 521 characters, the longest Intel HEX record, is refused. (#41)
- The UART workers run in their own session on macOS and Linux and in their own process group on Windows, so `Ctrl+C` in the terminal reaches `juart` and not the worker, and `juart` releases the JTAG UART in order. (#45)
- On macOS, the driver switches the cable's JTAG outputs off when it closes the cable after `:d`, `:q`, a termination signal or a memory command. (#45)

### Fixed

- On macOS, a JTAG UART is found in a design that also holds other SLD nodes, such as a Nios II or Nios V debug module or In-System Sources and Probes. `--device` limits the scan to that device. (#44)
- On macOS, a failure in an idle session, such as an unplugged cable or a board that loses power, is reported with its cause. (#44)
- A time limit is reported as a timeout with the state code `timeout`, and the driver's own message is shown when it has one. (#42)
- A `Ctrl+C` typed in a `:!` shell leaves `juart` open and the log running. (#42)
- `:d` and `:q` succeed in a session that holds nothing while another `juart` process holds the hardware, on Windows and Linux as on macOS. (#40)
- `--cable` connects to the selected cable when `jtagconfig` reports a failure for another cable. (#40)
- The state directory and its missing parents are created private to the user under any umask, and the error for a directory that another account can replace names that directory and the variable that relocates the state. (#40)
- On Windows, the worker's `PATH` uses the directory named by `SystemRoot`. (#40)
- On Linux, the Quartus UART worker ends about 5 seconds after its `juart` process is killed, also while it waits in a Quartus library call. (#45)
- On macOS, a check for Tcl that a terminal signal ended is run again by the next memory command. (#45)

## [0.2.0] - 2026-12-03

### Added

- Memory commands for Windows and Linux: `:memeset` / `:mset` write a memory instance from a `.mif` or `.hex` file, and `:memget` / `:mget` dump an instance to a new file. They run Quartus `quartus_stp` with the Tcl scripts in the directory given by `--hdl-dir`. (#5)
- The UART connection is released for a memory operation and restored afterwards. Pending editor input is kept, and no bytes are replayed. (#5)
- A hardware lease shared by all juart processes of one user. A connected UART and a memory operation hold the same lease, so they cannot overlap. (#5)
- Recovery after an interrupted memory operation: new discovery and connections wait until `:d` (`:disconnect`) reconciles the interrupted operation. (#5)

### Changed

- Stop every running juart session before upgrading. Sessions from 0.1.x and unrelated JTAG tools do not take part in the hardware lease. (#5)
- Memory operations on Linux require kernel 5.3 or newer (pidfd support). (#5)
- A memory dump is written to a new file and never replaces an existing one. The destination filesystem must support hard links. (#5)

## [0.1.1] - 2026-12-03

### Added

- The MIT license, with license metadata in the wheel and the source distribution. (#1)

### Fixed

- Quitting while a `:!` shell command runs interrupts the command, so the terminal closes without waiting for it. (#3)
- Output that fails to print during a batched redraw is kept and printed with the final diagnostics. (#3)
- Cable discovery reads at most 1 MiB of `jtagconfig` output and reports an error beyond that limit. (#3)
- The final acknowledgement of a write is validated against the accepted-byte progress that the worker reported. (#3)

### Changed

- The READMEs describe installation from PyPI separately from installation from a source checkout. (#3)

## [0.1.0] - 2026-12-03

### Added

- Interactive JTAG UART terminal for Windows and Linux, using the Quartus `jtag_client` and `jtag_atlantic` libraries in a separate worker process.
- `direct` mode, which sends each key immediately, and `buffer` mode, which sends an edited line of up to 4096 bytes on Enter.
- `:hex <pairs>` sends 1 to 4096 exact bytes. `:view text` and `:view hex` select how received bytes are shown.
- `:d` (`:disconnect`) releases the UART while the terminal stays open, `:! [command]` runs a command or an interactive shell while disconnected, and `:c` (`:connect`) reconnects.
- `:log start <path>` and `:log stop` record sent and received bytes to a new JSONL file.
- Cable, device and UART instance selection with `--list-cables`, `--cable`, `--device` and `--instance`.
- English, Japanese and Korean READMEs and user guides.

[Unreleased]: https://github.com/snowykr/juart-cli/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/snowykr/juart-cli/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/snowykr/juart-cli/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/snowykr/juart-cli/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/snowykr/juart-cli/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/snowykr/juart-cli/releases/tag/v0.1.0
