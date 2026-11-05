// Compact AXI4 slave memory for driving ExampleRocketSystem's mem_axi4 port.
//
// Deliberately much smaller than Chipyard's AXI4RAM (which is 256 MiB across 8
// byte-lane SRAMs -- far too large to map onto Lotus tiles).  Same shape: eight
// byte lanes, whole-element writes, so the generated netlist has no part-select
// memory writes.  One outstanding read burst and one write burst; INCR only,
// which is all TLToAXI4 emits.
//
// The index truncates the address, exactly as AXI4RAM does (it takes addr[3]
// upward and ignores the region base), so 0x80000000 aliases to word 0.
module axi_mem #(
    parameter LOGDEPTH = 11              // 2048 x 64b = 16 KiB
) (
    input             clock,
    input             reset,

    output            aw_ready,
    input             aw_valid,
    input      [3:0]  aw_id,
    input      [31:0] aw_addr,
    input      [7:0]  aw_len,

    output            w_ready,
    input             w_valid,
    input      [63:0] w_data,
    input      [7:0]  w_strb,
    input             w_last,

    input             b_ready,
    output            b_valid,
    output     [3:0]  b_id,
    output     [1:0]  b_resp,

    output            ar_ready,
    input             ar_valid,
    input      [3:0]  ar_id,
    input      [31:0] ar_addr,
    input      [7:0]  ar_len,

    input             r_ready,
    output            r_valid,
    output     [3:0]  r_id,
    output     [63:0] r_data,
    output     [1:0]  r_resp,
    output            r_last
);
    localparam DEPTH = (1 << LOGDEPTH);

    reg [7:0] mem0 [0:DEPTH-1];
    reg [7:0] mem1 [0:DEPTH-1];
    reg [7:0] mem2 [0:DEPTH-1];
    reg [7:0] mem3 [0:DEPTH-1];
    reg [7:0] mem4 [0:DEPTH-1];
    reg [7:0] mem5 [0:DEPTH-1];
    reg [7:0] mem6 [0:DEPTH-1];
    reg [7:0] mem7 [0:DEPTH-1];

    // ---- read channel -------------------------------------------------
    reg                rbusy;
    reg [LOGDEPTH-1:0] ridx;
    reg [7:0]          rcnt;
    reg [3:0]          rid;

    assign ar_ready = !rbusy;
    assign r_valid  = rbusy;
    assign r_id     = rid;
    assign r_resp   = 2'b00;
    assign r_last   = (rcnt == 8'd0);
    assign r_data   = {mem7[ridx], mem6[ridx], mem5[ridx], mem4[ridx],
                       mem3[ridx], mem2[ridx], mem1[ridx], mem0[ridx]};

    always @(posedge clock) begin
        if (reset) begin
            rbusy <= 1'b0;
            ridx  <= {LOGDEPTH{1'b0}};
            rcnt  <= 8'd0;
            rid   <= 4'd0;
        end else if (!rbusy) begin
            if (ar_valid) begin
                rbusy <= 1'b1;
                ridx  <= ar_addr[LOGDEPTH+2:3];
                rcnt  <= ar_len;
                rid   <= ar_id;
            end
        end else if (r_ready) begin
            if (rcnt == 8'd0) begin
                rbusy <= 1'b0;
            end else begin
                ridx <= ridx + 1'b1;
                rcnt <= rcnt - 8'd1;
            end
        end
    end

    // ---- write channel ------------------------------------------------
    // 0 = accept AW, 1 = accept W beats, 2 = emit B
    reg [1:0]          wstate;
    reg [LOGDEPTH-1:0] widx;
    reg [3:0]          wid;

    assign aw_ready = (wstate == 2'd0);
    assign w_ready  = (wstate == 2'd1);
    assign b_valid  = (wstate == 2'd2);
    assign b_id     = wid;
    assign b_resp   = 2'b00;

    always @(posedge clock) begin
        if (reset) begin
            wstate <= 2'd0;
            widx   <= {LOGDEPTH{1'b0}};
            wid    <= 4'd0;
        end else if (wstate == 2'd0) begin
            if (aw_valid) begin
                widx   <= aw_addr[LOGDEPTH+2:3];
                wid    <= aw_id;
                wstate <= 2'd1;
            end
        end else if (wstate == 2'd1) begin
            if (w_valid) begin
                if (w_strb[0]) mem0[widx] <= w_data[7:0];
                if (w_strb[1]) mem1[widx] <= w_data[15:8];
                if (w_strb[2]) mem2[widx] <= w_data[23:16];
                if (w_strb[3]) mem3[widx] <= w_data[31:24];
                if (w_strb[4]) mem4[widx] <= w_data[39:32];
                if (w_strb[5]) mem5[widx] <= w_data[47:40];
                if (w_strb[6]) mem6[widx] <= w_data[55:48];
                if (w_strb[7]) mem7[widx] <= w_data[63:56];
                widx <= widx + 1'b1;
                if (w_last) wstate <= 2'd2;
            end
        end else if (wstate == 2'd2) begin
            if (b_ready) wstate <= 2'd0;
        end
    end

`ifdef MEM_INIT_HEX
    integer i;
    initial begin
        for (i = 0; i < DEPTH; i = i + 1) begin
            mem0[i] = 8'h0; mem1[i] = 8'h0; mem2[i] = 8'h0; mem3[i] = 8'h0;
            mem4[i] = 8'h0; mem5[i] = 8'h0; mem6[i] = 8'h0; mem7[i] = 8'h0;
        end
        $readmemh("lane0.hex", mem0); $readmemh("lane1.hex", mem1);
        $readmemh("lane2.hex", mem2); $readmemh("lane3.hex", mem3);
        $readmemh("lane4.hex", mem4); $readmemh("lane5.hex", mem5);
        $readmemh("lane6.hex", mem6); $readmemh("lane7.hex", mem7);
    end
`endif
endmodule
