// JTAG-UART controller
// $Id$

typedef struct packed {			// JTAG-UART tx/rx data
	logic [15:15]	command;	// W   |   1:command / ignore [10: 0]
					//     |   0:data    / ignore [14:13]
	logic [14:14]	tx_interrupt;	// R/W | R 1;active 0:inactive
	logic [13:13]	rx_interrupt;	//     | W 1:enable 0:disable
	logic [12:12]	tx_ready;	// R   |   1:ready  0:not-ready
	logic [11:11]	rx_ready;	// R   |   1:ready  0:not-ready
	logic [10: 8]	_reserved_;	// -   |
	logic [ 7: 0]	data;		// R/W |   receiving/transmit data
} juart_data_t;

typedef struct packed {			// JTAG-UART interrupt
	logic [1:1]	tx;		// transmit request / enable
	logic [0:0]	rx;		// receiving request / enable
} juart_irq_t;

module juart #(				// main module
	parameter TX_DEPTH	= 64,	// tx fifo depth
	parameter RX_DEPTH	= 64	// rx fifo depth
)(
	input	logic		clock,	// system clock
	input	logic		reset,	// reset active high
	input	logic [1:0]	enb,	// byte enable
	input	logic		rreq,	// rx request
	output	juart_data_t	rdat,	// rx data
	input	logic		wreq,	// tx request
	input	juart_data_t	wdat,	// tx data
	output	juart_irq_t	irq	// interrupt request
);

localparam	TX_EMPTY	= TX_DEPTH / 8;
localparam	TX_FULL		= TX_DEPTH - TX_EMPTY;
localparam	RX_EMPTY	= RX_DEPTH / 8;
localparam	RX_FULL		= RX_DEPTH - RX_EMPTY;


juart_irq_t	irq_active;
juart_irq_t	irq_enable		= 0;

logic		tx_request		= 0;

assign		irq_active.tx		= fifo_tx_empty;
assign		irq_active.rx		= ~fifo_rx_empty;
assign		irq			= irq_active & irq_enable;

assign		rdat.command		= 0;
assign		rdat.tx_interrupt	= irq_active.tx;
assign		rdat.rx_interrupt	= irq_active.rx;
assign		rdat.tx_ready		= ~fifo_tx_full;
assign		rdat.rx_ready		= ~fifo_rx_empty;
assign		rdat.data		= fifo_rx_rdat;


wire		rreq_status		= rreq & enb[1];
wire		rreq_data		= rreq & enb[0];
wire		wreq_command		= wreq & enb[1] & wdat.command;
wire		wreq_data		= wreq & enb[0]
					& (~enb[1] | ~wdat.command);

wire		fifo_tx_wreq		= wreq_data;
wire	[7:0]	fifo_tx_wdat		= wdat.data;
wire		fifo_tx_rreq		= ~fifo_tx_empty & juart_tx_ready
					& ~tx_request;
wire	[7:0]	fifo_tx_rdat;		// -> juart_tx_data
wire		fifo_tx_full;		// -> rdat.tx_ready
wire		fifo_tx_almost_full;	// not used
wire		fifo_tx_almost_empty;	// not used
wire		fifo_tx_empty;		// -> fifo_tx_rreq

wire		fifo_rx_wreq		= ~fifo_rx_full & juart_rx_ready;
wire	[7:0]	fifo_rx_wdat		= juart_rx_data;
wire		fifo_rx_rreq		= ~fifo_rx_empty & rreq_data;
wire	[7:0]	fifo_rx_rdat;		// -> rdat.data
wire		fifo_rx_full;		// -> fifo_rx_wreq
wire		fifo_rx_almost_full;	// not used
wire		fifo_rx_almost_empty;	// not used
wire		fifo_rx_empty;		// -> rdat.rx_ready

wire		juart_tx_ready;		// -> fifo_tx_rreq
wire		juart_tx_request	= tx_request;
wire	[7:0]	juart_tx_data		=  fifo_tx_rdat;
wire		juart_rx_ready;		// -> fifo_rx
wire		juart_rx_request	= ~fifo_rx_full;
wire	[7:0]	juart_rx_data;		// -> fifo_rx
wire		juart_rx_interrupt;	// not used


always @(posedge clock) begin
	if (reset == 1) begin
		irq_enable.tx <= 0;
		irq_enable.rx <= 0;
		tx_request    <= 0;
	end else begin
		if (wreq_command == 1) begin
			irq_enable.tx <= wdat.tx_interrupt;
			irq_enable.rx <= wdat.rx_interrupt;
		end
		tx_request <= fifo_tx_rreq;
	end
end


FIFO #(
	.WIDTH		(8),
	.DEPTH		(TX_DEPTH),
	.FULL		(TX_FULL),
	.EMPTY		(TX_EMPTY)
) fifo_tx (
	.clock		(clock),
	.reset		(reset),
	.rreq		(fifo_tx_rreq),
	.rdat		(fifo_tx_rdat),
	.wreq		(fifo_tx_wreq),
	.wdat		(fifo_tx_wdat),
	.full		(fifo_tx_full),
	.almost_full	(fifo_tx_almost_full),
	.almost_empty	(fifo_tx_almost_empty),
	.empty		(fifo_tx_empty)
);

FIFO #(
	.WIDTH		(8),
	.DEPTH		(RX_DEPTH),
	.FULL		(RX_FULL),
	.EMPTY		(RX_EMPTY)
) fifo_rx (
	.clock		(clock),
	.reset		(reset),
	.rreq		(fifo_rx_rreq),
	.rdat		(fifo_rx_rdat),
	.wreq		(fifo_rx_wreq),
	.wdat		(fifo_rx_wdat),
	.full		(fifo_rx_full),
	.almost_full	(fifo_rx_almost_full),
	.almost_empty	(fifo_rx_almost_empty),
	.empty		(fifo_rx_empty)
);

JTAG #(
	.TX_DEPTH	(TX_DEPTH),
	.RX_DEPTH	(RX_DEPTH)
) JTAG (
	.clock		(clock),
	.reset		(reset),
	.tx_ready	(juart_tx_ready),
	.tx_request	(juart_tx_request),
	.tx_data	(juart_tx_data),
	.rx_ready	(juart_rx_ready),
	.rx_request	(juart_rx_request),
	.rx_data	(juart_rx_data),
	.rx_interrupt	(juart_rx_interrupt)
);

endmodule
