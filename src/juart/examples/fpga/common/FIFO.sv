// FIFO module
// $Id$

// synthesis translate_off
`define _FIFO_START_OF_SIMULATION_PART_
// synthesis translate_on

module FIFO #(
	parameter	DEPTH	= 16,
	parameter	WIDTH	= 8,
`ifdef _FIFO_START_OF_SIMULATION_PART_
	localparam	ADRS	= $clog2(DEPTH),
`endif
	parameter	FULL	= int'(DEPTH * 0.75),	// for almost full
	parameter	EMPTY	= int'(DEPTH * 0.25)	// for almost empty
)(
	input	logic			clock,
	input	logic			reset,
	input	logic			rreq,
	output	logic	[WIDTH-1:0]	rdat,
	input	logic			wreq,
	input	logic	[WIDTH-1:0]	wdat,
	output	logic	[ADRS -1:0]	used,
	output	logic			full,
	output	logic			almost_full,
	output	logic			almost_empty,
	output	logic			empty
);

`ifndef _FIFO_START_OF_SIMULATION_PART_		// for Quartus Prime Lite
	localparam	ADRS	= $clog2(DEPTH);
`endif


`ifdef _FIFO_START_OF_SIMULATION_PART_

logic	[WIDTH-1:0]	mem[0:DEPTH-1];
logic	[ADRS -1:0]	rptr			= 0;
logic	[ADRS -1:0]	wptr			= 0;

assign	used		=  wptr - rptr;
assign	almost_full	=  full | used >= FULL;
assign	almost_empty	= ~full & used <  EMPTY;
assign	empty		= ~full & (rptr == wptr);

always @(posedge clock, posedge reset) begin
	if (reset == 1) begin
		full <= 0;
		rptr <= 0;
		wptr <= 0;
	end else begin
		if (wreq & ~full) begin
			mem[wptr] <= wdat;
			wptr <= wptr + 1;
			if (rptr == ADRS'(wptr + 1)) begin
				full <= 1;
			end
		end
		if (rreq & ~empty) begin
			rdat <=  mem[rptr];
			rptr <= rptr + 1;
			if (full) begin
				full <= 0;
			end
		end
	end
end

`else	//////// START OF SYNTHESIS PART ////////

scfifo component (
	.clock		(clock),
	.aclr		(reset),
	.rdreq		(rreq),
	.q		(rdat),
	.wrreq		(wreq),
	.data		(wdat),
	.usedw		(used),
	.full		(full),
	.almost_full	(almost_full),
	.almost_empty	(almost_empty),
	.empty		(empty),
	.sclr		(),
	.eccstatus	()
);

defparam
	component.lpm_type			= "scfifo",
	component.lpm_showahead			= "OFF",
	component.use_eab			= "ON",

`ifdef _FIFO_ADD_OUTPUT_REGISTER_ON_
	component.add_ram_output_register	= "ON",		// best speed
`else
	component.add_ram_output_register	= "OFF",	// smallest area
`endif

`ifdef _FIFO_ERROR_CHECKING_OFF_
	component.overflow_checking		= "OFF",
	component.underflow_checking		= "OFF",
`else
	component.overflow_checking		= "ON",
	component.underflow_checking		= "ON",
`endif

	component.lpm_numwords			= DEPTH,
	component.lpm_width			= WIDTH,
	component.lpm_widthu			= ADRS,
	component.almost_full_value		= FULL,
	component.almost_empty_value		= EMPTY;

//	component.intended_device_family	= "MAX 10",

`endif	//////// END OF SYNTHESIS PART ////////

endmodule
