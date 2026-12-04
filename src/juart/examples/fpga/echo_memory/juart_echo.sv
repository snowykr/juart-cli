// $Id$

`define CTRL_D		8'h04

module juart_echo (
	input	logic		clock,
	input	logic [1:0]	KEY,
	input	logic [9:0]	SW,
	output	logic [9:0]	LEDR,
	output	logic [6:0]	HEX1, HEX0
);

typedef enum logic [1:0] {
	ST_READ, ST_WRITE, ST_TERM
} state_t;

state_t		state	= ST_READ;

logic [1:0]	enb;
logic		rreq;
juart_data_t	rdat;
logic		wreq;
juart_data_t	wdat;
juart_irq_t	irq;

assign		enb	= 2'b11;
assign		rreq	= (state == ST_READ);
assign		wreq	= (state == ST_WRITE);
assign		wdat	= rdat;

wire		rst_n	= KEY[1];

always @(posedge clock) begin
	if (rst_n == 0) begin
		state <= ST_READ;
	end else begin
		if ((state == ST_READ) & (rdat.rx_ready)) begin
			state <= ST_WRITE;
		end
		if (state == ST_WRITE) begin
			if (rdat.data == `CTRL_D) begin
				state <= ST_TERM;
			end else begin
				state <= ST_READ;
			end
		end
	end
end


assign	LEDR[9:8]	= state;
assign	LEDR[7]		= wreq;
assign	LEDR[6]		= rreq;
assign	LEDR[5]		= irq.tx;
assign	LEDR[4]		= irq.rx;
assign	LEDR[3]		= rdat.tx_interrupt;
assign	LEDR[2]		= rdat.rx_interrupt;
assign	LEDR[1]		= rdat.tx_ready;
assign	LEDR[0]		= rdat.rx_ready;

logic [31:0] memory_data;
ram #(.WIDTH(32), .DEPTH(256), .NAME("DMEM"), .INIT("DMEM.mif")) validation_memory (
    .clk(clock), .adrs(SW[7:0]), .bank(4'b1111), .rreq(1'b1),
    .rdat(memory_data), .wreq(1'b0), .wdat(32'b0)
);
d7seg d1(memory_data[7:4], HEX1);
d7seg d0(memory_data[3:0], HEX0);


juart juart (
	.clock		(clock),
	.reset		(~rst_n),
	.enb		(2'b11),
	.rreq		(rreq),
	.rdat		(rdat),
	.wreq		(wreq),
	.wdat		(wdat),
	.irq		(irq)
);

endmodule
