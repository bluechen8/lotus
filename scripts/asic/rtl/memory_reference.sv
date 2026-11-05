// Synthesizable reference storage, NOT ASAP SRAM macros.
// All arrays are initialized by sequential writes, one port-A word per cycle.
// Hold the tile in reset for NUM_WORDS+1 clocks after releasing memory reset.
// Modes: 0 no-change, 1 write-first, 2 read-first, 3 write-only, 4 read-only.
module LotusReferenceMemory #(
 parameter ADDR_WIDTH=1, UNIT_WIDTH=8, A_LANES=1, B_LANES=1,
 B_ADDR_WIDTH=ADDR_WIDTH, NUM_WORDS=2**ADDR_WIDTH,
 MODEA=0, MODEB=0, READ_LATENCY=1,
 parameter [A_LANES*UNIT_WIDTH-1:0] INITIAL_VALUE=0
)(input clk, rst_n, enA, enB,
 input [A_LANES-1:0] weA, input [B_LANES-1:0] weB,
 input [ADDR_WIDTH-1:0] addrA, input [B_ADDR_WIDTH-1:0] addrB,
 input [A_LANES*UNIT_WIDTH-1:0] dinA,
 input [B_LANES*UNIT_WIDTH-1:0] dinB,
 output [A_LANES*UNIT_WIDTH-1:0] doutA,
 output [B_LANES*UNIT_WIDTH-1:0] doutB);
 reg [UNIT_WIDTH-1:0] ram [0:NUM_WORDS*A_LANES-1];
 reg [ADDR_WIDTH-1:0] clear_addr;
 reg clearing;
 reg [A_LANES*UNIT_WIDTH-1:0] qa [0:READ_LATENCY-1];
 reg [B_LANES*UNIT_WIDTH-1:0] qb [0:READ_LATENCY-1];
 reg [READ_LATENCY-1:0] ena, enb;
 always @(posedge clk) begin
   if (!rst_n) begin
     clear_addr<=0; clearing<=1; ena<=0; enb<=0;
     for(integer p=0;p<READ_LATENCY;p=p+1) begin
       qa[p]<=INITIAL_VALUE;
       for(integer j=0;j<B_LANES;j=j+1)
         qb[p][j*UNIT_WIDTH+:UNIT_WIDTH]<=INITIAL_VALUE[(j%A_LANES)*UNIT_WIDTH+:UNIT_WIDTH];
     end
   end else if(clearing) begin
     for(integer j=0;j<A_LANES;j=j+1)
       ram[clear_addr*A_LANES+j]<=INITIAL_VALUE[j*UNIT_WIDTH+:UNIT_WIDTH];
     if(clear_addr==ADDR_WIDTH'(NUM_WORDS-1)) clearing<=0;
     else clear_addr<=clear_addr+1'b1;
   end else begin
     ena[0]<=enA; enb[0]<=enB;
     for(integer p=1;p<READ_LATENCY;p=p+1) begin
       ena[p]<=ena[p-1]; enb[p]<=enb[p-1];
       if(ena[p-1]) qa[p]<=qa[p-1];
       if(enb[p-1]) qb[p]<=qb[p-1];
     end
     if(enA) begin
       for(integer j=0;j<A_LANES;j=j+1) begin
         if(weA[j] && MODEA!=4) ram[addrA*A_LANES+j]<=dinA[j*UNIT_WIDTH+:UNIT_WIDTH];
         if(MODEA!=3 && (MODEA!=0 || !(|weA)))
           qa[0][j*UNIT_WIDTH+:UNIT_WIDTH] <=
             (MODEA==1 && weA[j])?dinA[j*UNIT_WIDTH+:UNIT_WIDTH]:ram[addrA*A_LANES+j];
       end
     end
     if(enB) begin
       for(integer j=0;j<B_LANES;j=j+1) begin
         if(weB[j] && MODEB!=4) ram[addrB*B_LANES+j]<=dinB[j*UNIT_WIDTH+:UNIT_WIDTH];
         if(MODEB!=3 && (MODEB!=0 || !(|weB)))
           qb[0][j*UNIT_WIDTH+:UNIT_WIDTH] <=
             (MODEB==1 && weB[j])?dinB[j*UNIT_WIDTH+:UNIT_WIDTH]:ram[addrB*B_LANES+j];
       end
     end
   end
 end
 assign doutA=qa[READ_LATENCY-1]; assign doutB=qb[READ_LATENCY-1];
 // The FPGA wrapper does not promise dual-port collision behavior. Reject
 // overlapping accesses involving a write rather than inventing a guarantee.
`ifndef SYNTHESIS
 always @(posedge clk) if(rst_n && !clearing && enA && enB)
   for(integer a=0;a<A_LANES;a=a+1)
     for(integer b=0;b<B_LANES;b=b+1)
       if(addrA*A_LANES+a == addrB*B_LANES+b &&
          ((weA[a] && MODEA!=4)||(weB[b] && MODEB!=4)))
         $fatal(1,"Unsupported cross-port read/write or write/write collision");
`endif
endmodule

module XRAM1 #(parameter ADDR_WIDTH=1, DATA_WIDTH=1, MODE=0,
 INITIAL_VALUE=0, READ_LATENCY=1, STYLE="auto", NUM_WORDS=2**ADDR_WIDTH)(
 input clk, rst_n, en, we, input [ADDR_WIDTH-1:0] addr,
 input [DATA_WIDTH-1:0] din, output [DATA_WIDTH-1:0] dout);
 LotusReferenceMemory #(.ADDR_WIDTH(ADDR_WIDTH),.UNIT_WIDTH(DATA_WIDTH),
 .NUM_WORDS(NUM_WORDS),.MODEA(MODE),.MODEB(4),
 .INITIAL_VALUE(INITIAL_VALUE),.READ_LATENCY(READ_LATENCY)) mem(
 .clk(clk),.rst_n(rst_n),.enA(en),.weA(we),.addrA(addr),.dinA(din),.doutA(dout),
 .enB(1'b0),.weB(1'b0),.addrB({ADDR_WIDTH{1'b0}}),.dinB({DATA_WIDTH{1'b0}}),.doutB());
endmodule

module XRAM2 #(parameter ADDR_WIDTH=1, DATA_WIDTH=1, MODEA=0, MODEB=0,
 INITIAL_VALUE=0, READ_LATENCY=1, STYLE="auto", LOG_RATIOB=0,
 NUM_WORDS=2**ADDR_WIDTH)(
 input clk, rst_n, enA, weA, input [ADDR_WIDTH-1:0] addrA,
 input [DATA_WIDTH-1:0] dinA, output [DATA_WIDTH-1:0] doutA,
 input enB,weB, input [ADDR_WIDTH-LOG_RATIOB-1:0] addrB,
 input [DATA_WIDTH*(2**LOG_RATIOB)-1:0] dinB,
 output [DATA_WIDTH*(2**LOG_RATIOB)-1:0] doutB);
 LotusReferenceMemory #(.ADDR_WIDTH(ADDR_WIDTH),.UNIT_WIDTH(DATA_WIDTH),
 .B_LANES(2**LOG_RATIOB),.B_ADDR_WIDTH(ADDR_WIDTH-LOG_RATIOB),
 .NUM_WORDS(NUM_WORDS),.MODEA(MODEA),.MODEB(MODEB),
 .INITIAL_VALUE(INITIAL_VALUE),.READ_LATENCY(READ_LATENCY)) mem(
 .clk(clk),.rst_n(rst_n),.enA(enA),.weA(weA),.addrA(addrA),.dinA(dinA),.doutA(doutA),
 .enB(enB),.weB({(2**LOG_RATIOB){weB}}),.addrB(addrB),.dinB(dinB),.doutB(doutB));
endmodule

module XRAM2BE #(parameter ADDR_WIDTH=1, DATA_WIDTH=16, MODEA=0, MODEB=0,
 INITIAL_VALUE=0, READ_LATENCY=1, STYLE="auto", CHUNK_SIZE=8,
 NUM_WORDS=2**ADDR_WIDTH)(
 input clk, rst_n, enA, input [DATA_WIDTH/CHUNK_SIZE-1:0] weA,
 input [ADDR_WIDTH-1:0] addrA, input [DATA_WIDTH-1:0] dinA,
 output [DATA_WIDTH-1:0] doutA,
 input enB, input [DATA_WIDTH/CHUNK_SIZE-1:0] weB,
 input [ADDR_WIDTH-1:0] addrB, input [DATA_WIDTH-1:0] dinB,
 output [DATA_WIDTH-1:0] doutB);
 LotusReferenceMemory #(.ADDR_WIDTH(ADDR_WIDTH),.UNIT_WIDTH(CHUNK_SIZE),
 .A_LANES(DATA_WIDTH/CHUNK_SIZE),.B_LANES(DATA_WIDTH/CHUNK_SIZE),
 .NUM_WORDS(NUM_WORDS),.MODEA(MODEA),.MODEB(MODEB),
 .INITIAL_VALUE(INITIAL_VALUE),.READ_LATENCY(READ_LATENCY)) mem(
 .clk(clk),.rst_n(rst_n),.enA(enA),.weA(weA),.addrA(addrA),.dinA(dinA),.doutA(doutA),
 .enB(enB),.weB(weB),.addrB(addrB),.dinB(dinB),.doutB(doutB));
endmodule
