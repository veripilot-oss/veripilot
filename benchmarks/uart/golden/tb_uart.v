`timescale 1ns/1ps
module tb_uart;
    reg clk = 0;
    reg reset = 1;
    reg tx_start = 0;
    reg [7:0] tx_data = 8'h00;
    wire tx_line;
    wire tx_busy;
    wire tx_done;

    uart #(.CLKS_PER_BIT(4)) dut (
        .clk(clk), .reset(reset), .tx_start(tx_start),
        .tx_data(tx_data), .tx_line(tx_line), .tx_busy(tx_busy), .tx_done(tx_done)
    );

    always #5 clk = ~clk;

    integer i;
    reg [7:0] sampled;
    initial begin
        @(negedge clk);
        reset = 0;
        if (tx_line !== 1'b1 || tx_busy) begin $display("FAIL: idle"); $finish; end

        @(negedge clk);
        tx_data = 8'hA5;
        tx_start = 1;
        @(negedge clk);
        tx_start = 0;

        // Wait for start bit
        @(posedge clk);
        @(posedge clk); #1;
        if (!tx_busy || tx_line !== 1'b0) begin $display("FAIL: start bit"); $finish; end

        // Sample 8 data bits
        repeat (5) @(posedge clk); #1;
        sampled[0] = tx_line;
        for (i = 1; i < 8; i = i + 1) begin
            repeat (4) @(posedge clk); #1;
            sampled[i] = tx_line;
        end
        if (sampled !== 8'hA5) begin
            $display("FAIL: data mismatch: got %h", sampled);
            $finish;
        end

        // Wait for stop bit + tx_done
        repeat (4) @(posedge clk);
        if (tx_line !== 1'b1) begin $display("FAIL: stop bit"); $finish; end
        @(posedge clk);
        @(posedge clk); #1;
        if (tx_busy) begin $display("FAIL: still busy"); $finish; end

        $display("PASS");
        $finish;
    end
endmodule
