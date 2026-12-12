`timescale 1ns/1ps
module tb_fifo;
    reg clk = 0;
    reg reset = 1;
    reg w_en = 0;
    reg r_en = 0;
    reg [15:0] data = 0;
    wire [15:0] out;
    wire full;
    wire empty;

    fifo dut (
        .clk(clk), .reset(reset), .w_en(w_en), .r_en(r_en),
        .data(data), .out(out), .full(full), .empty(empty)
    );

    always #5 clk = ~clk;

    integer i;
    initial begin
        @(negedge clk);
        reset = 0;
        if (!empty || full) begin $display("FAIL: reset"); $finish; end

        // Write 16 items
        for (i = 0; i < 16; i = i + 1) begin
            @(negedge clk);
            w_en = 1; r_en = 0; data = 16'h1000 + i[15:0];
        end
        @(negedge clk); w_en = 0;
        if (!full || empty) begin $display("FAIL: full"); $finish; end

        // Read 16 items
        for (i = 0; i < 16; i = i + 1) begin
            @(negedge clk);
            r_en = 1;
            @(posedge clk); #1;
            if (out !== (16'h1000 + i[15:0])) begin
                $display("FAIL: data mismatch at %0d: got %h", i, out);
                $finish;
            end
        end
        @(negedge clk); r_en = 0;
        if (!empty || full) begin $display("FAIL: empty after drain"); $finish; end

        $display("PASS");
        $finish;
    end
endmodule
