# SPDX-License-Identifier: MIT
# Internal 50 MHz clock only; board I/O timing is not production-certified.
create_clock -name clock -period 20.000 [get_ports {clock}]
derive_clock_uncertainty
