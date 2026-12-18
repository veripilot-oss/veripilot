`default_nettype none
module spi_clk #(
    parameter CLK_DIV = 2
) (
    input  wire clk,
    input  wire reset,
    input  wire en,
    output reg  sclk,
    output reg  sclk_edge
);
    reg [7:0] cnt;

    always @(posedge clk) begin
        if (reset || !en) begin
            cnt       <= 8'd0;
            sclk      <= 1'b0;
            sclk_edge <= 1'b0;
        end else if (cnt == CLK_DIV[7:0] - 8'd1) begin
            cnt       <= 8'd0;
            sclk      <= ~sclk;
            sclk_edge <= 1'b1;
        end else begin
            cnt       <= cnt + 8'd1;
            sclk_edge <= 1'b0;
        end
    end
endmodule
`default_nettype wire
