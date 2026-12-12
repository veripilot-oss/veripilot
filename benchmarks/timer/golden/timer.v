`default_nettype none
module timer #(
    parameter DIV = 2
) (
    input  wire        clk,
    input  wire        reset,
    input  wire        start,
    input  wire [15:0] reload_val,
    output wire [15:0] count_out,
    output wire        running,
    output wire        timeout
);
    wire tick;

    timer_prescaler #(.DIV(DIV)) u_pre (
        .clk(clk),
        .reset(reset),
        .en(running),
        .tick(tick)
    );

    timer_core u_core (
        .clk(clk),
        .reset(reset),
        .start(start),
        .tick(tick),
        .reload_val(reload_val),
        .count_out(count_out),
        .running(running),
        .timeout(timeout)
    );
endmodule
`default_nettype wire
