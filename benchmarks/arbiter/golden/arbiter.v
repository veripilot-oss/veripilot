`default_nettype none
module arbiter (
    input  wire       clk,
    input  wire       reset,
    input  wire [3:0] req,
    output wire [3:0] gnt,
    output wire       any_gnt
);
    arbiter_rr u_rr (
        .clk(clk),
        .reset(reset),
        .req(req),
        .gnt(gnt)
    );

    assign any_gnt = |gnt;
endmodule
`default_nettype wire

