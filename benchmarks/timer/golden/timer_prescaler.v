`default_nettype none
module timer_prescaler #(
    parameter DIV = 2
) (
    input  wire clk,
    input  wire reset,
    input  wire en,
    output reg  tick
);
    reg [7:0] cnt;

    always @(posedge clk) begin
        if (reset || !en) begin
            cnt  <= 8'd0;
            tick <= 1'b0;
        end else if (cnt == DIV[7:0] - 8'd1) begin
            cnt  <= 8'd0;
            tick <= 1'b1;
        end else begin
            cnt  <= cnt + 8'd1;
            tick <= 1'b0;
        end
    end
endmodule
`default_nettype wire
