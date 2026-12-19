`timescale 1ns/1ps
module tb_arbiter;
    reg clk = 0;
    reg reset = 1;
    reg [3:0] req = 4'b0000;
    wire [3:0] gnt;
    wire any_gnt;

    arbiter dut (
        .clk(clk), .reset(reset), .req(req),
        .gnt(gnt), .any_gnt(any_gnt)
    );

    always #5 clk = ~clk;

    initial begin
        @(negedge clk);
        reset = 0;
        if (gnt !== 4'b0000 || any_gnt) begin $display("FAIL: reset"); $finish; end

        // All 4 requesting -> round-robin should grant 0, 1, 2, 3 in order
        req = 4'b1111;
        @(posedge clk); #1;
        if (gnt !== 4'b0001 || !any_gnt) begin $display("FAIL: gnt0 got %b", gnt); $finish; end
        @(posedge clk); #1;
        if (gnt !== 4'b0010) begin $display("FAIL: gnt1 got %b", gnt); $finish; end
        @(posedge clk); #1;
        if (gnt !== 4'b0100) begin $display("FAIL: gnt2 got %b", gnt); $finish; end
        @(posedge clk); #1;
        if (gnt !== 4'b1000) begin $display("FAIL: gnt3 got %b", gnt); $finish; end

        $display("PASS");
        $finish;
    end
endmodule

