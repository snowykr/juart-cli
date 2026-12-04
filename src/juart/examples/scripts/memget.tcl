# SPDX-License-Identifier: MIT
# Invoke through juart for UART coordination and no-overwrite dump publication.
source [file join [file dirname [info script]] common.tcl]
::juart_examples::transfer read $argv
