// single port RAM module / with byte enable
// $Id$

// synthesis translate_off
`define _RAM_START_OF_SIMULATION_PART_
// synthesis translate_on

module ram #(
	parameter	WIDTH	= 32,
	parameter	DEPTH	= 4096,
	parameter	NAME	= "DMEM",
	parameter	INIT	= "DMEM.mif",
	parameter	ADRS	= $clog2(DEPTH),
	parameter	BYTE	= 8,
	parameter	BANK	= WIDTH / BYTE
)(
	input	logic				clk,
	input	logic [ADRS-1:0]		adrs,
	input	logic [BANK-1:0]		bank,
	input	logic				rreq,
	output	logic [BANK-1:0][BYTE-1:0]	rdat,
	input	logic				wreq,
	input	logic [BANK-1:0][BYTE-1:0]	wdat
);


`ifdef _RAM_START_OF_SIMULATION_PART_

logic	[ADRS-1:0]		r_adrs;
logic	[BANK-1:0]		r_bank;
logic				r_rreq;
logic				r_wreq;
logic	[BANK-1:0][BYTE-1:0]	r_wdat;

logic	[BANK-1:0][BYTE-1:0]	mem[0:DEPTH-1];

always @(posedge clk) begin
	r_adrs <= adrs;
	r_bank <= bank;
	r_rreq <= rreq;
	r_wreq <= wreq;
	r_wdat <= wdat;

	for (int n = 0; n < BANK; n++) begin
		if (wreq & bank[n]) begin
			mem[adrs][n] <= wdat[n];
		end
	end
end

always @(*) begin
	for (int n = 0; n < BANK; n++) begin
		if (wreq & bank[n]) begin
			rdat[n] = rreq ? wdat[n] : 'x;
		end else begin
			rdat[n] = rreq ? mem[adrs][n] : 'x;
		end
	end
end

`else	//////// START OF SYNTHESIS PART ////////

altsyncram component (
	.clock0		(clk),

	.address_a	(adrs),
	.addressstall_a	(1'b0),
	.byteena_a	(bank),
	.rden_a		(rreq),
	.q_a		(rdat),
	.wren_a		(wreq),
	.data_a		(wdat),

	.address_b	(1'b1),
	.addressstall_b	(1'b0),
	.byteena_b	(1'b1),
	.rden_b		(1'b1),
	.q_b		(),
	.wren_b		(1'b0),
	.data_b		(1'b1),

	.aclr0		(1'b0),
	.aclr1		(1'b0),
	.clock1		(1'b1),
	.clocken0	(1'b1),
	.clocken1	(1'b1),
	.clocken2	(1'b1),
	.clocken3	(1'b1),
	.eccstatus	()
);

defparam
	component.lpm_type			= "altsyncram",
	component.operation_mode		= "SINGLE_PORT",
	component.clock_enable_input_a		= "BYPASS",
	component.clock_enable_output_a		= "BYPASS",
	component.outdata_aclr_a		= "NONE",
	component.outdata_reg_a			= "UNREGISTERED",
	component.power_up_uninitialized	= "FALSE",
	component.read_during_write_mode_port_a	= "NEW_DATA_NO_NBE_READ",

	component.numwords_a			= DEPTH,
	component.width_a			= WIDTH,
	component.widthad_a			= ADRS,
	component.width_byteena_a		= BANK,
	component.byte_size			= BYTE,
	component.lpm_hint			= { "ENABLE_RUNTIME_MOD=YES,INSTANCE_NAME=", NAME },
	component.init_file			= INIT;

//	component.intended_device_family	= "Cyclone V",

`endif	//////// END OF SYNTHESIS PART ////////

endmodule
