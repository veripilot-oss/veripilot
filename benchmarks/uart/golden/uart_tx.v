`default_nettype none
module uart_tx (
    input  wire       clk,
    input  wire       reset,
    input  wire       tx_start,
    input  wire [7:0] tx_data,
    input  wire       baud_tick,
    output reg        tx_line,
    output wire       tx_busy,
    output reg        tx_done
);
    localparam IDLE  = 2'd0;
    localparam START = 2'd1;
    localparam DATA  = 2'd2;
    localparam STOP  = 2'd3;

    reg [1:0] state;
    reg [2:0] bit_idx;
    reg [7:0] shift_reg;

    assign tx_busy = (state != IDLE);

    always @(posedge clk) begin
        if (reset) begin
            state     <= IDLE;
            bit_idx   <= 3'd0;
            shift_reg <= 8'd0;
            tx_line   <= 1'b1;
            tx_done   <= 1'b0;
        end else begin
            tx_done <= 1'b0;
            case (state)
                IDLE: begin
                    tx_line <= 1'b1;
                    if (tx_start) begin
                        shift_reg <= tx_data;
                        bit_idx   <= 3'd0;
                        state     <= START;
                    end
                end
                START: begin
                    tx_line <= 1'b0;
                    if (baud_tick)
                        state <= DATA;
                end
                DATA: begin
                    tx_line <= shift_reg[bit_idx];
                    if (baud_tick) begin
                        if (bit_idx == 3'd7)
                            state <= STOP;
                        else
                            bit_idx <= bit_idx + 3'd1;
                    end
                end
                STOP: begin
                    tx_line <= 1'b1;
                    if (baud_tick) begin
                        tx_done <= 1'b1;
                        state   <= IDLE;
                    end
                end
            endcase
        end
    end
endmodule
`default_nettype wire
