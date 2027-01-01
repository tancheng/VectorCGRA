/*
==========================================================================
iterative_division.v
==========================================================================
Iterative integer division module for VectorCGRA.

Author : Jiajun Qin
  Date : 24 November, 2026
*/

module iterative_division #(
    parameter WIDTH = 32,
    parameter CYCLE = 4
) (
    input  clk,
    input  reset,
    input  first,
    input  advance,
    input  [WIDTH-1:0] dividend,
    input  [WIDTH-1:0] divisor,
    output [WIDTH-1:0] quotient,
    output [WIDTH-1:0] remainder
);

    localparam STEPS = (WIDTH + CYCLE - 1) / CYCLE;
    // Leading zero bits let each cycle use exactly the same number of steps.
    localparam SHIFT_WIDTH = CYCLE * STEPS;

    reg [SHIFT_WIDTH-1:0] shift_reg, shift_next;
    reg [WIDTH-1:0]       rem_reg;
    reg [WIDTH:0]         rem_next, difference;

    wire [SHIFT_WIDTH-1:0] initial_shift;
    generate
        if (SHIFT_WIDTH > WIDTH) begin
            assign initial_shift = {{(SHIFT_WIDTH - WIDTH){1'b0}}, dividend};
        end else begin
            assign initial_shift = dividend;
        end
    endgenerate

    always @(*) begin
        integer i;

        shift_next = first ? initial_shift : shift_reg;
        rem_next   = first ? 0 : {1'b0, rem_reg};

        for (i = 0; i < STEPS; i = i + 1) begin
            rem_next = {rem_next[WIDTH-1:0], shift_next[SHIFT_WIDTH-1]};
            shift_next = shift_next << 1;
            difference = rem_next - {1'b0, divisor};
            // A nonnegative trial difference supplies both the quotient bit and remainder.
            if (!difference[WIDTH]) begin
                rem_next = difference;
                shift_next[0] = 1'b1;
            end
        end
    end

    // The first cycle bypasses both registers, including after reset.
    always @(posedge clk) begin
        if (advance && !reset) begin
            shift_reg <= shift_next;
            rem_reg <= rem_next[WIDTH-1:0];
        end
    end

    assign quotient  = shift_next[WIDTH-1:0];
    assign remainder = rem_next[WIDTH-1:0];

endmodule
