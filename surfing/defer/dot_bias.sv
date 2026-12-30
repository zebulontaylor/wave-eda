`timescale 1ps/1fs

// Four unsigned nibble products plus an independent unsigned residual.
// Maximum sum = 4 * 15 * 15 + 65535 = 66435.
module dot_bias (
    input wire clk,
    input wire [15:0] a, b, bias,
    output logic [16:0] sum
);
    logic [15:0] x, y, residual;
    wire [9:0] dot = x[3:0]*y[3:0] + x[7:4]*y[7:4] +
                     x[11:8]*y[11:8] + x[15:12]*y[15:12];
    always_ff @(posedge clk) begin
        x <= a;
        y <= b;
        residual <= bias;
        sum <= residual + dot;
    end
endmodule
