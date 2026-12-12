`timescale 1ns/1ps
module tb_spi;
    reg clk = 0;
    reg reset = 1;
    reg start = 0;
    reg [7:0] data_in = 8'h00;
    wire sclk, mosi, cs_n, busy, done;
    wire [7:0] data_out;

    // Loopback mosi -> miso
    spi #(.CLK_DIV(2)) dut (
        .clk(clk), .reset(reset), .start(start), .data_in(data_in),
        .miso(mosi), .sclk(sclk), .mosi(mosi), .cs_n(cs_n),
        .data_out(data_out), .busy(busy), .done(done)
    );

    always #5 clk = ~clk;

    integer cyc;
    initial begin
        @(negedge clk);
        reset = 0;
        if (!cs_n || busy) begin $display("FAIL: idle"); $finish; end

        @(negedge clk);
        data_in = 8'h5A;
        start = 1;
        @(negedge clk);
        start = 0;

        cyc = 0;
        while (!done && cyc < 200) begin
            @(posedge clk);
            cyc = cyc + 1;
        end
        if (!done) begin $display("FAIL: timeout"); $finish; end
        if (data_out !== 8'h5A) begin
            $display("FAIL: loopback mismatch: got %h", data_out);
            $finish;
        end
        @(posedge clk);
        if (busy) begin $display("FAIL: still busy"); $finish; end

        $display("PASS");
        $finish;
    end
endmodule
