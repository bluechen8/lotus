module memory_tb;
 reg clk=0;
 always #5 clk=~clk;
 reg rst_n=0;
 reg enA=0,enB=0;
 reg [1:0] weA=0,weB=0;
 reg [2:0] addrA=0,addrB=0;
 reg [15:0] dinA=0,dinB=0;
 wire [15:0] qA,qB;
 XRAM2BE #(.ADDR_WIDTH(3),.DATA_WIDTH(16),.CHUNK_SIZE(8),
 .MODEA(1),.MODEB(2),.READ_LATENCY(2),.INITIAL_VALUE(16'h1234)) dut(
 .clk(clk),.rst_n(rst_n),.enA(enA),.enB(enB),.weA(weA),.weB(weB),
 .addrA(addrA),.addrB(addrB),.dinA(dinA),.dinB(dinB),.doutA(qA),.doutB(qB));
 reg ea=0,wa=0,eb=0,wb=0;
 reg [3:0] aa=0;reg [1:0] ab=0;
 reg [7:0] da=0;reg [31:0] db=0;
 wire [7:0] qa;wire [31:0] qb;
 XRAM2 #(.ADDR_WIDTH(4),.DATA_WIDTH(8),.LOG_RATIOB(2),
 .MODEA(0),.MODEB(0),.INITIAL_VALUE(8'h5a)) asym(
 .clk(clk),.rst_n(rst_n),.enA(ea),.weA(wa),.addrA(aa),.dinA(da),.doutA(qa),
 .enB(eb),.weB(wb),.addrB(ab),.dinB(db),.doutB(qb));
 task tick; @(posedge clk); #1; endtask
 initial begin
   repeat(2) tick(); @(negedge clk); rst_n=1;
   repeat(17) tick();
   @(negedge clk);enA=1;addrA=3;
   tick();tick();if(qA!==16'h1234)$fatal(1,"initial contents/latency");
   @(negedge clk);weA=1;dinA=16'habcd;
   tick();tick();if(qA!==16'h12cd)$fatal(1,"masked write-first");
   @(negedge clk);enA=0;weA=0;enB=1;addrB=3;weB=2;dinB=16'hef00;
   tick();@(negedge clk);weB=0;
   tick();if(qB!==16'h12cd)$fatal(1,"read-first old data");
   tick();if(qB!==16'hefcd)$fatal(1,"read-first subsequent data");
   @(negedge clk);enB=0;eb=1;wb=1;ab=1;db=32'h44332211;
   tick();@(negedge clk);eb=0;wb=0;ea=1;aa=4;
   tick();if(qa!==8'h11)$fatal(1,"wide write/narrow read lane0");
   @(negedge clk);aa=7;
   tick();if(qa!==8'h44)$fatal(1,"wide write/narrow read lane3");
   @(negedge clk);ea=0;rst_n=0;
   repeat(2) tick();@(negedge clk);rst_n=1;
   repeat(17) tick();@(negedge clk);eb=1;ab=1;enA=1;addrA=3;
   tick();tick();if(qb!==32'h5a5a5a5a || qA!==16'h1234)$fatal(1,"warm reset scrub");
   $display("PASS memory initialization, masks, modes, asymmetric ports, latency and warm reset");
   $finish;
 end
endmodule
