// JTAG controller
// $Id$

// synthesis translate_off
`define _JTAG_START_OF_SIMULATION_PART_
// synthesis translate_on

module JTAG #(
	parameter INSTANCE_ID	= 0,
	parameter TX_DEPTH	= 64,		// tx fifo depth
	parameter RX_DEPTH	= 64		// rx fifo depth
)(
	input	logic		clock,
	input	logic		reset,
	output	logic		tx_ready,
	input	logic		tx_request,
	input	logic	[7:0]	tx_data,
	output	logic		rx_ready,
	input	logic		rx_request,
	output	logic	[7:0]	rx_data,
	output	logic		rx_interrupt
);

`ifndef _JTAG_START_OF_SIMULATION_PART_

alt_jtag_atlantic component (
	.clk		(clock),
	.rst_n		(~reset),
	.r_ena		(tx_ready),
	.r_val		(tx_request),
	.r_dat		(tx_data),
	.t_ena		(rx_ready),
	.t_dav		(rx_request),
	.t_dat		(rx_data),
	.t_pause	(rx_interrupt)
);

defparam
	component.INSTANCE_ID			= INSTANCE_ID,
	component.LOG2_TXFIFO_DEPTH		= $clog2(TX_DEPTH),
	component.LOG2_RXFIFO_DEPTH		= $clog2(RX_DEPTH),
	component.SLD_AUTO_INSTANCE_INDEX	= "YES";

`endif

endmodule
