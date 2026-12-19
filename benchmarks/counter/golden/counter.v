`default_nettype none
`include "counter_pkg.vh"

module counter (
    input  wire                  clk,
    input  wire                  reset,
    input  wire                  en,
    input  wire                  up,
    output wire [`CNT_WIDTH-1:0] count,
    output wire                  wrap
);
    counter_core u_core (
        .clk(clk),
        .reset(reset),
        .en(en),
        .up(up),
        .count(count),
        .wrap(wrap)
    );
endmodule
`default_nettype wire

