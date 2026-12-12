`default_nettype none
module uart #(
    parameter CLKS_PER_BIT = 4
) (
    input  wire       clk,
    input  wire       reset,
    input  wire       tx_start,
    input  wire [7:0] tx_data,
    output wire       tx_line,
    output wire       tx_busy,
    output wire       tx_done
);
    wire baud_tick;

    uart_baud #(.CLKS_PER_BIT(CLKS_PER_BIT)) u_baud (
        .clk(clk),
        .reset(reset),
        .en(tx_busy),
        .tick(baud_tick)
    );

    uart_tx u_tx (
        .clk(clk),
        .reset(reset),
        .tx_start(tx_start),
        .tx_data(tx_data),
        .baud_tick(baud_tick),
        .tx_line(tx_line),
        .tx_busy(tx_busy),
        .tx_done(tx_done)
    );
endmodule
`default_nettype wire
