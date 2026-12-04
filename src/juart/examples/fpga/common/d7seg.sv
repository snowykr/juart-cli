// 7-segment LED Decoder
// $Id$

module d7seg(
	input	logic	[3:0]	in,
	output	logic	[6:0]	out
);

always_comb begin
	case (in)
	4'b0000: out = ~7'b0111111;	// 0
	4'b0001: out = ~7'b0000110;	// 1
	4'b0010: out = ~7'b1011011;	// 2
	4'b0011: out = ~7'b1001111;	// 3
	4'b0100: out = ~7'b1100110;	// 4
	4'b0101: out = ~7'b1101101;	// 5
	4'b0110: out = ~7'b1111101;	// 6
	4'b0111: out = ~7'b0000111;	// 7
	4'b1000: out = ~7'b1111111;	// 8
	4'b1001: out = ~7'b1101111;	// 9
`ifdef D7SEG_ONLY_BCD
	default: out = ~7'bxxxxxxx;
`else
	4'b1010: out = ~7'b1110111;	// A
	4'b1011: out = ~7'b1111100;	// b
	4'b1100: out = ~7'b0111001;	// C
	4'b1101: out = ~7'b1011110;	// d
	4'b1110: out = ~7'b1111001;	// E
	4'b1111: out = ~7'b1110001;	// F
`endif
	endcase
end

endmodule
