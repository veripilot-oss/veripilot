`default_nettype none
module spi_shift (
    input  wire       clk,
    input  wire       reset,
    input  wire       start,
    input  wire [7:0] data_in,
    input  wire       sclk,
    input  wire       sclk_edge,
    input  wire       miso,
    output wire       mosi,
    output reg  [7:0] data_out,
    output wire       cs_n,
    output wire       busy,
    output reg        done
);
    localparam IDLE     = 2'd0;
    localparam TRANSFER = 2'd1;
    localparam FINISH   = 2'd2;

    reg [1:0] state;
    reg [2:0] bit_cnt;
    reg [7:0] shift_out;
    reg [7:0] shift_in;

    assign cs_n = (state != TRANSFER);
    assign busy = (state != IDLE);
    assign mosi = shift_out[7];

    always @(posedge clk) begin
        if (reset) begin
            state     <= IDLE;
            bit_cnt   <= 3'd0;
            shift_out <= 8'd0;
            shift_in  <= 8'd0;
            data_out  <= 8'd0;
            done      <= 1'b0;
        end else begin
            done <= 1'b0;
            case (state)
                IDLE: begin
                    if (start) begin
                        shift_out <= data_in;
                        bit_cnt   <= 3'd0;
                        state     <= TRANSFER;
                    end
                end
                TRANSFER: begin
                    if (sclk_edge) begin
                        if (!sclk) begin
                            shift_in <= {shift_in[6:0], miso};
                        end else begin
                            if (bit_cnt == 3'd7)
                                state <= FINISH;
                            else begin
                                shift_out <= {shift_out[6:0], 1'b0};
                                bit_cnt   <= bit_cnt + 3'd1;
                            end
                        end
                    end
                end
                FINISH: begin
                    data_out <= shift_in;
                    done     <= 1'b1;
                    state    <= IDLE;
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule
`default_nettype wire
