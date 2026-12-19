`default_nettype none
`include "counter_pkg.vh"

module counter_core (
    input  wire                  clk,
    input  wire                  reset,
    input  wire                  en,
    input  wire                  up,
    output reg  [`CNT_WIDTH-1:0] count,
    output wire                  wrap
);
    assign wrap = en && ((up && count == `CNT_MAX) || (!up && count == {`CNT_WIDTH{1'b0}}));

    always @(posedge clk) begin
        if (reset)
            count <= {`CNT_WIDTH{1'b0}};
        else if (en) begin
            if (up)
                count <= count + {{(`CNT_WIDTH-1){1'b0}}, 1'b1};
            else
                count <= count - {{(`CNT_WIDTH-1){1'b0}}, 1'b1};
        end
    end
endmodule
`default_nettype wire

