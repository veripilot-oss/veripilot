`default_nettype none
module spi #(
    parameter CLK_DIV = 2
) (
    input  wire       clk,
    input  wire       reset,
    input  wire       start,
    input  wire [7:0] data_in,
    input  wire       miso,
    output wire       sclk,
    output wire       mosi,
    output wire       cs_n,
    output wire [7:0] data_out,
    output wire       busy,
    output wire       done
);
    wire sclk_edge;

    spi_clk #(.CLK_DIV(CLK_DIV)) u_clk (
        .clk(clk),
        .reset(reset),
        .en(!cs_n),
        .sclk(sclk),
        .sclk_edge(sclk_edge)
    );

    spi_shift u_shift (
        .clk(clk),
        .reset(reset),
        .start(start),
        .data_in(data_in),
        .sclk(sclk),
        .sclk_edge(sclk_edge),
        .miso(miso),
        .mosi(mosi),
        .data_out(data_out),
        .cs_n(cs_n),
        .busy(busy),
        .done(done)
    );
endmodule
`default_nettype wire
