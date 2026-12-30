`timescale 1ns/1ps

// Multiply one polynomial-basis symbol by x modulo x^10 + x^3 + 1.
module alpha_wave (
    input  logic       clk,
    input  logic [9:0] symbol,
    output logic [9:0] result
);
    logic [9:0] q;
    always_ff @(posedge clk) begin
        q <= symbol;
        result <= {q[8:3], q[2] ^ q[9], q[1:0], q[9]};
    end
endmodule
