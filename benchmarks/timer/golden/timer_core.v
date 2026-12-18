`default_nettype none
module timer_core (
    input  wire        clk,
    input  wire        reset,
    input  wire        start,
    input  wire        tick,
    input  wire [15:0] reload_val,
    output reg  [15:0] count_out,
    output wire        running,
    output reg         timeout
);
    reg active;

    assign running = active;

    always @(posedge clk) begin
        if (reset) begin
            active    <= 1'b0;
            count_out <= 16'd0;
            timeout   <= 1'b0;
        end else begin
            timeout <= 1'b0;
            if (start && !active) begin
                active    <= 1'b1;
                count_out <= reload_val;
            end else if (active && tick) begin
                if (count_out == 16'd0) begin
                    active  <= 1'b0;
                    timeout <= 1'b1;
                end else begin
                    count_out <= count_out - 16'd1;
                end
            end
        end
    end
endmodule
`default_nettype wire
