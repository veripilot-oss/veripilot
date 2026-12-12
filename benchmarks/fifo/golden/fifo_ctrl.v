`default_nettype none
module fifo_ctrl #(
    parameter ADDR_WIDTH = 4
) (
    input  wire                  clk,
    input  wire                  reset,
    input  wire                  w_en,
    input  wire                  r_en,
    output wire [ADDR_WIDTH-1:0] w_addr,
    output wire [ADDR_WIDTH-1:0] r_addr,
    output wire                  full,
    output wire                  empty
);
    reg [ADDR_WIDTH:0] write_ptr;
    reg [ADDR_WIDTH:0] read_ptr;

    assign w_addr = write_ptr[ADDR_WIDTH-1:0];
    assign r_addr = read_ptr[ADDR_WIDTH-1:0];
    always @(posedge clk) begin
        if (reset)
            write_ptr <= {(ADDR_WIDTH + 1){1'b0}};
        else if (w_en && !full)
            write_ptr <= write_ptr + 1'b1;
    end

    always @(posedge clk) begin
        if (reset)
            read_ptr <= {(ADDR_WIDTH + 1){1'b0}};
        else if (r_en && !empty)
            read_ptr <= read_ptr + 1'b1;
    end

    assign empty = (write_ptr == read_ptr);
    assign full  = (read_ptr == {~write_ptr[ADDR_WIDTH], write_ptr[ADDR_WIDTH-1:0]});
endmodule
`default_nettype wire
