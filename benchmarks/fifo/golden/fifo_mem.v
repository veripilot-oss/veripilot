`default_nettype none
module fifo_mem #(
    parameter ADDR_WIDTH = 4,
    parameter WORD_WIDTH = 16
) (
    input  wire                    clk,
    input  wire                    w_en,
    input  wire [ADDR_WIDTH-1:0]   w_addr,
    input  wire [ADDR_WIDTH-1:0]   r_addr,
    input  wire [WORD_WIDTH-1:0]   w_data,
    output wire [WORD_WIDTH-1:0]   r_data
);
    localparam DEPTH = 1 << ADDR_WIDTH;
    reg [WORD_WIDTH-1:0] mem [0:DEPTH-1];

    always @(posedge clk) begin
        if (w_en)
            mem[w_addr] <= w_data;
    end

    assign r_data = mem[r_addr];
endmodule
`default_nettype wire
