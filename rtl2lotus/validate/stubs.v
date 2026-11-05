// Blackboxes that Chipyard supplies outside the netlist. Stubbed so Verilator
// can elaborate; none of them is part of the design under simulation.
module plusarg_reader #(parameter FORMAT="borked", parameter DEFAULT=0, parameter WIDTH=1)
  (output [WIDTH-1:0] out);
  assign out = DEFAULT;
endmodule

module SimDTM (
  input               clk,
  input               reset,
  output              debug_req_valid,
  input               debug_req_ready,
  output [6:0]        debug_req_bits_addr,
  output [1:0]        debug_req_bits_op,
  output [31:0]       debug_req_bits_data,
  input               debug_resp_valid,
  output              debug_resp_ready,
  input  [1:0]        debug_resp_bits_resp,
  input  [31:0]       debug_resp_bits_data,
  output [31:0]       exit
);
  assign debug_req_valid     = 1'b0;
  assign debug_req_bits_addr = 7'd0;
  assign debug_req_bits_op   = 2'd0;
  assign debug_req_bits_data = 32'd0;
  assign debug_resp_ready    = 1'b1;
  assign exit                = 32'd0;
endmodule

module EICG_wrapper (input in, input test_en, input en, output out);
  assign out = in & (en | test_en);
endmodule
