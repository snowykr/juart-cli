# SPDX-License-Identifier: MIT
# Invoke through juart for UART coordination, target checks, and private input staging.
source [file join [file dirname [info script]] common.tcl]
::juart_examples::transfer write $argv
