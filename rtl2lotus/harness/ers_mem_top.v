// ExampleRocketSystem + an AXI4 memory on its mem_axi4 port.
//
// The only top-level inputs are clock and reset, so the design is closed: the
// core boots the on-chip TLROM (reset PC 0x10040), which ends in `c.jr s0` with
// s0 = 1<<31, jumping to 0x80000000 -- served by axi_mem below.
//
// mmio_axi4 stays tied off (nothing should touch it), debug is held inactive so
// no external DTM is needed, and resetctrl/dmactiveAck are driven to the values
// the harness would drive.
module ers_mem_top(
    input clock,
    input reset,
    // observation only -- lets a testbench see the core's DRAM traffic without
    // reaching into the hierarchy
    output        dbg_ar_valid,
    output [31:0] dbg_ar_addr,
    output        dbg_w_valid,
    output [63:0] dbg_w_data,
    output [31:0] dbg_aw_addr
);
    assign dbg_ar_valid = mem_ar_valid;
    assign dbg_ar_addr  = mem_ar_addr;
    assign dbg_w_valid  = mem_w_valid;
    assign dbg_w_data   = mem_w_data;
    assign dbg_aw_addr  = mem_aw_addr;
    wire        mem_aw_ready, mem_aw_valid;
    wire [3:0]  mem_aw_id;
    wire [31:0] mem_aw_addr;
    wire [7:0]  mem_aw_len;
    wire        mem_w_ready, mem_w_valid, mem_w_last;
    wire [63:0] mem_w_data;
    wire [7:0]  mem_w_strb;
    wire        mem_b_ready, mem_b_valid;
    wire [3:0]  mem_b_id;
    wire [1:0]  mem_b_resp;
    wire        mem_ar_ready, mem_ar_valid;
    wire [3:0]  mem_ar_id;
    wire [31:0] mem_ar_addr;
    wire [7:0]  mem_ar_len;
    wire        mem_r_ready, mem_r_valid, mem_r_last;
    wire [3:0]  mem_r_id;
    wire [63:0] mem_r_data;
    wire [1:0]  mem_r_resp;

    ExampleRocketSystem ldut (
        .clock (clock),
        .reset (reset),

        .mem_axi4_0_aw_ready    (mem_aw_ready),
        .mem_axi4_0_aw_valid    (mem_aw_valid),
        .mem_axi4_0_aw_bits_id  (mem_aw_id),
        .mem_axi4_0_aw_bits_addr(mem_aw_addr),
        .mem_axi4_0_aw_bits_len (mem_aw_len),
        .mem_axi4_0_aw_bits_size(),
        .mem_axi4_0_aw_bits_burst(),
        .mem_axi4_0_w_ready     (mem_w_ready),
        .mem_axi4_0_w_valid     (mem_w_valid),
        .mem_axi4_0_w_bits_data (mem_w_data),
        .mem_axi4_0_w_bits_strb (mem_w_strb),
        .mem_axi4_0_w_bits_last (mem_w_last),
        .mem_axi4_0_b_ready     (mem_b_ready),
        .mem_axi4_0_b_valid     (mem_b_valid),
        .mem_axi4_0_b_bits_id   (mem_b_id),
        .mem_axi4_0_b_bits_resp (mem_b_resp),
        .mem_axi4_0_ar_ready    (mem_ar_ready),
        .mem_axi4_0_ar_valid    (mem_ar_valid),
        .mem_axi4_0_ar_bits_id  (mem_ar_id),
        .mem_axi4_0_ar_bits_addr(mem_ar_addr),
        .mem_axi4_0_ar_bits_len (mem_ar_len),
        .mem_axi4_0_ar_bits_size(),
        .mem_axi4_0_ar_bits_burst(),
        .mem_axi4_0_r_ready     (mem_r_ready),
        .mem_axi4_0_r_valid     (mem_r_valid),
        .mem_axi4_0_r_bits_id   (mem_r_id),
        .mem_axi4_0_r_bits_data (mem_r_data),
        .mem_axi4_0_r_bits_resp (mem_r_resp),
        .mem_axi4_0_r_bits_last (mem_r_last),

        // no MMIO device: never grant, never respond
        .mmio_axi4_0_aw_ready   (1'b0),
        .mmio_axi4_0_aw_valid   (),
        .mmio_axi4_0_aw_bits_id (),
        .mmio_axi4_0_aw_bits_addr(),
        .mmio_axi4_0_aw_bits_len(),
        .mmio_axi4_0_aw_bits_size(),
        .mmio_axi4_0_aw_bits_burst(),
        .mmio_axi4_0_w_ready    (1'b0),
        .mmio_axi4_0_w_valid    (),
        .mmio_axi4_0_w_bits_data(),
        .mmio_axi4_0_w_bits_strb(),
        .mmio_axi4_0_w_bits_last(),
        .mmio_axi4_0_b_ready    (),
        .mmio_axi4_0_b_valid    (1'b0),
        .mmio_axi4_0_b_bits_id  (4'b0),
        .mmio_axi4_0_b_bits_resp(2'b0),
        .mmio_axi4_0_ar_ready   (1'b0),
        .mmio_axi4_0_ar_valid   (),
        .mmio_axi4_0_ar_bits_id (),
        .mmio_axi4_0_ar_bits_addr(),
        .mmio_axi4_0_ar_bits_len(),
        .mmio_axi4_0_ar_bits_size(),
        .mmio_axi4_0_ar_bits_burst(),
        .mmio_axi4_0_r_ready    (),
        .mmio_axi4_0_r_valid    (1'b0),
        .mmio_axi4_0_r_bits_id  (4'b0),
        .mmio_axi4_0_r_bits_data(64'b0),
        .mmio_axi4_0_r_bits_resp(2'b0),
        .mmio_axi4_0_r_bits_last(1'b0),

        .resetctrl_hartIsInReset_0 (reset),

        // debug module present but idle
        .debug_clock                    (clock),
        .debug_reset                    (reset),
        .debug_clockeddmi_dmi_req_ready (),
        .debug_clockeddmi_dmi_req_valid (1'b0),
        .debug_clockeddmi_dmi_req_bits_addr(7'b0),
        .debug_clockeddmi_dmi_req_bits_data(32'b0),
        .debug_clockeddmi_dmi_req_bits_op  (2'b0),
        .debug_clockeddmi_dmi_resp_ready(1'b1),
        .debug_clockeddmi_dmi_resp_valid(),
        .debug_clockeddmi_dmi_resp_bits_data(),
        .debug_clockeddmi_dmi_resp_bits_resp(),
        .debug_clockeddmi_dmiClock      (clock),
        .debug_clockeddmi_dmiReset      (reset),
        .debug_ndreset                  (),
        .debug_dmactive                 (),
        .debug_dmactiveAck              (1'b1)
    );

    axi_mem #(.LOGDEPTH(11)) dram (
        .clock   (clock),
        .reset   (reset),
        .aw_ready(mem_aw_ready), .aw_valid(mem_aw_valid),
        .aw_id   (mem_aw_id),    .aw_addr (mem_aw_addr), .aw_len(mem_aw_len),
        .w_ready (mem_w_ready),  .w_valid (mem_w_valid),
        .w_data  (mem_w_data),   .w_strb  (mem_w_strb),  .w_last(mem_w_last),
        .b_ready (mem_b_ready),  .b_valid (mem_b_valid),
        .b_id    (mem_b_id),     .b_resp  (mem_b_resp),
        .ar_ready(mem_ar_ready), .ar_valid(mem_ar_valid),
        .ar_id   (mem_ar_id),    .ar_addr (mem_ar_addr), .ar_len(mem_ar_len),
        .r_ready (mem_r_ready),  .r_valid (mem_r_valid),
        .r_id    (mem_r_id),     .r_data  (mem_r_data),
        .r_resp  (mem_r_resp),   .r_last  (mem_r_last)
    );
endmodule
