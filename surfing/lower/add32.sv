`timescale 1ns/1ps

module add32_wave (
    input  logic       clk,
    input  logic [31:0] a,
    input  logic [31:0] b,
    output logic [32:0] sum
);
    logic [31:0] a_q, b_q;

    always_ff @(posedge clk) begin
        a_q <= a;
        b_q <= b;
        sum <= {1'b0, a_q} + {1'b0, b_q};
    end
endmodule
