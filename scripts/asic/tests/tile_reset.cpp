#include "VmkTileAsic.h"
#include "verilated.h"
#include <cassert>
#include <iostream>
int main(int argc,char** argv) {
 Verilated::commandArgs(argc,argv);
 VmkTileAsic t;
 t.RST_N=0; t.CLK=0;
 auto tick=[&](){t.CLK=0;t.eval();t.CLK=1;t.eval();
   assert(!Verilated::gotFinish());};
 for(int reset=0;reset<2;reset++) {
   t.RST_N=0;tick();tick();
   assert(!t.INIT_DONE && !t.RDY_outTokenPacket_dataout && !t.sip_resp);
   t.RST_N=1;
   for(int i=0;i<32768;i++){tick();assert(!t.INIT_DONE);}
   tick();assert(t.INIT_DONE);
   for(int i=0;i<20;i++)tick();
 }
 std::cout<<"PASS full tile startup and warm reset\n";
}
