`default_nettype none
module arbiter_rr (
    input  wire       clk,
    input  wire       reset,
    input  wire [3:0] req,
    output reg  [3:0] gnt
);
    reg [1:0] ptr;

    always @(posedge clk) begin
        if (reset) begin
            ptr <= 2'd0;
            gnt <= 4'b0000;
        end else begin
            gnt <= 4'b0000;
            if (req[ptr]) begin
                gnt[ptr] <= 1'b1;
                ptr      <= ptr + 2'd1;
            end else if (req[ptr + 2'd1]) begin
                gnt[ptr + 2'd1] <= 1'b1;
                ptr             <= ptr + 2'd2;
            end else if (req[ptr + 2'd2]) begin
                gnt[ptr + 2'd2] <= 1'b1;
                ptr             <= ptr + 2'd3;
            end else if (req[ptr + 2'd3]) begin
                gnt[ptr + 2'd3] <= 1'b1;
                ptr             <= ptr + 2'd0;
            end
        end
    end
endmodule
`default_nettype wire

