`timescale 1ps/1fs

module defer_tb;
    localparam integer WORDS = 1024;
    logic fire = 0;
    logic [47:0] word = 0, late = 0;
    wire [16:0] one, zero, ref_t, ref_f;
    defer_example dut (.*);
    logic [47:0] stimulus [0:WORDS-1];

    function automatic [16:0] reference(input logic [47:0] x);
        reference = {1'b0, x[47:32]};
        for (int lane = 0; lane < 4; lane++)
            reference += x[4*lane +: 4] * x[16+4*lane +: 4];
    endfunction

    initial begin
        stimulus[0] = '0;
        stimulus[1] = '1;
        stimulus[2] = '1;
        stimulus[3] = 48'hffff_0000_ffff;
        stimulus[4] = 48'hffff_0001_0001;
        stimulus[5] = 48'h0000_ffff_ffff;
        for (int i = 6; i < WORDS; i++)
            stimulus[i] = (i % 17 == 0) ? stimulus[i-1] :
                          stimulus[i-1]*48'h5deece66d + 48'd11;

        #3000;
        for (int i = 0; i < WORDS; i++) begin
            word = stimulus[i];
            late = 'x;
            #40 fire = 1;
            #270 fire = 0;
            // The first transmitter has closed. The shifted bank opens at 336 ps.
            #26 late = word;
            #384;
        end
    end

    initial begin
        #(3040 + 112*dut.DEPTH + 135);
        for (int i = 0; i < WORDS; i++) begin
            if (one !== reference(stimulus[i]) || zero !== ~one ||
                ref_t !== one || ref_f !== zero)
                $fatal(1, "wrong result at launch %0d, word %h", i, stimulus[i]);
            #720;
        end
        for (int level = 0; level <= dut.DEPTH; level++)
            if (dut.checked[level] != WORDS)
                $fatal(1, "missing observation at level %0d", level);
        $display("PASS defer_tb words=%0d", WORDS);
        $finish;
    end
endmodule
