// ASIC counterparts of Lotus support modules. Synchronous active-low reset.
// Original behavioral interfaces: lotus/utils and lotus/xram (MIT, GPL-2.0).
module NonBlockingPipe #(parameter WIDTH=1, STAGES=1, INITIAL_VALUE=0)(
 input clk, rst_n, input [WIDTH-1:0] in, output [WIDTH-1:0] out);
 reg [WIDTH-1:0] regs [0:STAGES-1];
 always @(posedge clk) begin
   if (!rst_n) begin
     for (integer i=0; i<STAGES; i=i+1) regs[i] <= INITIAL_VALUE;
   end else begin
     regs[0] <= in;
     for (integer i=1; i<STAGES; i=i+1) regs[i] <= regs[i-1];
   end
 end
 assign out=regs[STAGES-1];
endmodule

module ShiftRegister #(parameter WIDTH=64, DEPTH=16,
 parameter [WIDTH*DEPTH-1:0] INITIAL_VALUE=0)(
 input clk, rst_n, input [WIDTH-1:0] din, input shiftEn,
 input [$clog2(DEPTH)-1:0] addr, output [WIDTH-1:0] dout);
 reg [WIDTH-1:0] shiftReg [0:DEPTH-1];
 always @(posedge clk) begin
   if (!rst_n) begin
     for(integer i=0;i<DEPTH;i=i+1) shiftReg[i] <= INITIAL_VALUE[i*WIDTH+:WIDTH];
   end else if (shiftEn) begin
     shiftReg[0] <= din;
     for(integer i=1;i<DEPTH;i=i+1) shiftReg[i] <= shiftReg[i-1];
   end
 end
 assign dout=shiftReg[addr];
endmodule

module RegWithReset #(parameter WIDTH=1, INITIAL_VALUE=0)(
 input clk, rst_n, reset, wrEn, input [WIDTH-1:0] wrData,
 output [WIDTH-1:0] data);
 reg [WIDTH-1:0] val;
 always @(posedge clk)
   if (!rst_n || reset) val <= INITIAL_VALUE;
   else if (wrEn) val <= wrData;
 assign data=val;
endmodule

module CreditFIFO #(parameter WIDTH=1, MAX_CREDITS=1, BYPASS_CREDIT=0)(
 input clk, rst_n, input [WIDTH-1:0] recv_datain,
 input recv_datain_valid, output recv_creditout,
 output [WIDTH-1:0] send_dataout, output send_dataout_valid,
 input send_creditin);
 localparam CREDIT_BITS=(MAX_CREDITS>0)?$clog2(MAX_CREDITS+1):1;
 reg [CREDIT_BITS-1:0] downstreamCredits;
 reg creditOut, val_valid;
 reg [WIDTH-1:0] val;
 wire deq=val_valid && ((downstreamCredits!=0)||send_creditin);
 wire nonFull=!val_valid || (downstreamCredits!=0) || (BYPASS_CREDIT && send_creditin);
 always @(posedge clk) begin
   if (!rst_n) begin
     downstreamCredits<=0; creditOut<=1; val_valid<=0;
   end else begin
     if (nonFull) begin val_valid<=recv_datain_valid; val<=recv_datain; end
     else if (send_creditin) val_valid<=0;
     if (deq!=send_creditin) downstreamCredits<=downstreamCredits+(deq?-1:1);
     if (BYPASS_CREDIT) creditOut<=creditOut && send_creditin;
     else creditOut<=send_creditin;
   end
 end
 assign recv_creditout=BYPASS_CREDIT?(creditOut||send_creditin):creditOut;
 assign send_dataout_valid=val_valid;
 assign send_dataout=val;
endmodule

// Deliberately standard-cell storage: preserves the asynchronous multi-read
// contract. This is not claimed to be an SRAM-mapped register file.
module XRegFile #(parameter ADDR_WIDTH=1, DATA_WIDTH=16,
 INITIAL_VALUE=0, STYLE="distributed", NUM_WORDS=2**ADDR_WIDTH)(
 input clk, rstn, wrEn,
 input [ADDR_WIDTH-1:0] wrAddr, input [DATA_WIDTH-1:0] wrData,
 input [ADDR_WIDTH-1:0] rdAddr1, rdAddr2, rdAddr3, rdAddr4, rdAddr5,
 output [DATA_WIDTH-1:0] rdData1, rdData2, rdData3, rdData4, rdData5);
 reg [DATA_WIDTH-1:0] ram [0:NUM_WORDS-1];
 always @(posedge clk) begin
   if (!rstn) begin
     for(integer i=0;i<NUM_WORDS;i=i+1) ram[i]<=INITIAL_VALUE;
   end else if(wrEn) ram[wrAddr]<=wrData;
 end
 assign rdData1=ram[rdAddr1]; assign rdData2=ram[rdAddr2];
 assign rdData3=ram[rdAddr3]; assign rdData4=ram[rdAddr4];
 assign rdData5=ram[rdAddr5];
endmodule
