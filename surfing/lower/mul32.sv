`timescale 1ns/1ps

module mul32 (
    input  logic        clk,
    input  logic [63:0] x,
    output logic [63:0] y
);
    logic [63:0] q;

    always_ff @(posedge clk) begin
        q <= x;
        y <= q[31:0] * q[63:32];
    end
endmodule
