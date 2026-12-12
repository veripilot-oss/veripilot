`timescale 1ns/1ps
module tb_timer;
    reg clk = 0;
    reg reset = 1;
    reg start = 0;
    reg [15:0] reload_val = 16'd3;
    wire [15:0] count_out;
    wire running;
    wire timeout;

    timer #(.DIV(2)) dut (
        .clk(clk), .reset(reset), .start(start), .reload_val(reload_val),
        .count_out(count_out), .running(running), .timeout(timeout)
    );

    always #5 clk = ~clk;

    integer cyc;
    initial begin
        @(negedge clk);
        reset = 0;
        if (running || timeout) begin $display("FAIL: idle"); $finish; end

        @(negedge clk);
        start = 1;
        @(negedge clk);
        start = 0;
        if (!running) begin $display("FAIL: did not start"); $finish; end

        cyc = 0;
        while (!timeout && cyc < 50) begin
            @(posedge clk);
            cyc = cyc + 1;
        end
        if (!timeout) begin $display("FAIL: no timeout"); $finish; end
        if (count_out !== 16'd0) begin $display("FAIL: count_out=%0d", count_out); $finish; end

        $display("PASS");
        $finish;
    end
endmodule
