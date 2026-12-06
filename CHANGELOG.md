# Changelog

All notable changes to juart-cli are recorded in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[PEP 440](https://peps.python.org/pep-0440/) (`X.Y.Z`, with `X.Y.ZaN`, `X.Y.ZbN` or `X.Y.ZrcN`
for prereleases). Release dates are the UTC date of publication.

## [Unreleased]

### Added

- A native macOS backend. JTAG UART sessions and the memory commands (`:mset` / `:memeset`, `:mget` / `:memget`) run on macOS over a USB-Blaster I with Homebrew `libftdi` and `libusb`, without Quartus. `--driver auto` selects `macos` on macOS, and `--list-drivers` and `--list-cables` support it. (#7)
- Bundled example Tcl scripts (`memset.tcl`, `memget.tcl`) and FPGA test designs for the DE0-CV (UART echo, and UART echo with editable memory) in the wheel and the source distribution. (#6)
- `--copy-examples DIRECTORY` copies the bundled scripts and FPGA examples to a new directory. (#6)

### Changed

- The memory commands use the bundled example scripts by default. `--hdl-dir` selects a directory with custom `memset.tcl` / `memget.tcl` scripts. (#6)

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

[Unreleased]: https://github.com/snowykr/juart-cli/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/snowykr/juart-cli/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/snowykr/juart-cli/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/snowykr/juart-cli/releases/tag/v0.1.0
