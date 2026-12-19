`timescale 1ns/1ps
`include "counter_pkg.vh"

module tb_counter;
    reg clk = 0;
    reg reset = 1;
    reg en = 0;
    reg up = 1;
    wire [`CNT_WIDTH-1:0] count;
    wire wrap;

    counter dut (
        .clk(clk), .reset(reset), .en(en), .up(up),
        .count(count), .wrap(wrap)
    );

    always #5 clk = ~clk;

    initial begin
        @(negedge clk);
        reset = 0;
        if (count !== 8'd0 || wrap) begin $display("FAIL: reset"); $finish; end

        // Count up 5 cycles
        en = 1; up = 1;
        repeat (5) @(posedge clk); #1;
        if (count !== 8'd5) begin $display("FAIL: count up got %0d", count); $finish; end

        // Count down 2 cycles
        @(negedge clk); up = 0;
        repeat (2) @(posedge clk); #1;
        if (count !== 8'd3) begin $display("FAIL: count down got %0d", count); $finish; end

        // Count down to 0 and check wrap
        repeat (3) @(posedge clk); #1;
        if (count !== 8'd0 || !wrap) begin $display("FAIL: wrap at 0"); $finish; end

        $display("PASS");
        $finish;
    end
endmodule

