`default_nettype none
module uart_baud #(
    parameter CLKS_PER_BIT = 4
) (
    input  wire clk,
    input  wire reset,
    input  wire en,
    output reg  tick
);
    reg [15:0] cnt;

    always @(posedge clk) begin
        if (reset || !en) begin
            cnt  <= 16'd0;
            tick <= 1'b0;
        end else if (cnt == CLKS_PER_BIT[15:0] - 16'd1) begin
            cnt  <= 16'd0;
            tick <= 1'b1;
        end else begin
            cnt  <= cnt + 16'd1;
            tick <= 1'b0;
        end
    end
endmodule
`default_nettype wire
