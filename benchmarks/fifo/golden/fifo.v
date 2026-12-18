`default_nettype none
module fifo #(
    parameter ADDR_WIDTH = 4,
    parameter WORD_WIDTH = 16
) (
    input  wire                    clk,
    input  wire                    reset,
    input  wire                    w_en,
    input  wire                    r_en,
    input  wire [WORD_WIDTH-1:0]   data,
    output reg  [WORD_WIDTH-1:0]   out,
    output wire                    full,
    output wire                    empty
);
    wire [ADDR_WIDTH-1:0] w_addr;
    wire [ADDR_WIDTH-1:0] r_addr;
    wire [WORD_WIDTH-1:0] r_data;

    fifo_ctrl #(.ADDR_WIDTH(ADDR_WIDTH)) u_ctrl (
        .clk(clk),
        .reset(reset),
        .w_en(w_en),
        .r_en(r_en),
        .w_addr(w_addr),
        .r_addr(r_addr),
        .full(full),
        .empty(empty)
    );

    fifo_mem #(.ADDR_WIDTH(ADDR_WIDTH), .WORD_WIDTH(WORD_WIDTH)) u_mem (
        .clk(clk),
        .w_en(w_en && !full),
        .w_addr(w_addr),
        .r_addr(r_addr),
        .w_data(data),
        .r_data(r_data)
    );

    always @(posedge clk) begin
        if (reset)
            out <= {WORD_WIDTH{1'b0}};
        else if (r_en && !empty)
            out <= r_data;
    end
endmodule
`default_nettype wire
