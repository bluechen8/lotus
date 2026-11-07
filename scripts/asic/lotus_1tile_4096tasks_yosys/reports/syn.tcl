yosys -import
setundef -zero
read_verilog -sv /home/ubuntu/lotus_boru/build/hammer-native-1.3ns/synthesis_input.v
read_liberty -lib "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib"
read_liberty -lib "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib"
read_liberty -lib "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib"
read_liberty -lib "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib"
read_liberty -lib "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib"
# TODO: verify this command, it was in yosys manual but not in OpenLANE script
puts "(hammer) yosys proc"
yosys proc
puts "(hammer) hierarchy -check -top mkTile"
hierarchy -check -top mkTile

puts "(hammer) synth -top mkTile"
synth -top mkTile

# Optimize the design
puts "(hammer) opt -purge"
opt -purge

# Technology mapping of latches
puts "(hammer) techmap -map /home/ubuntu/tools/hammer/hammer/technology/asap7/latch_map.v"
techmap -map /home/ubuntu/tools/hammer/hammer/technology/asap7/latch_map.v

# Technology mapping of flip-flops
puts "dfflibmap -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib}" 
dfflibmap -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib}
puts "opt" 
opt
# Technology mapping for cells
# Pass every selected cell group to ABC (requires Yosys 0.62).
puts "(hammer) abc -D 1300"
abc -D 1300 \
    -constr "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.mapped.sdc" \
    -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib} \
    -showtmp

# Replace undef values with defined constants
# TODO: do we need this??
puts "(hammer) setundef -zero"
setundef -zero

# Split multi-bit nets into single-bit nets.
# Splitting nets resolves unwanted compound assign statements in netlist (assign [..] = [..])
puts "(hammer) splitnets"
splitnets

# Remove unused cells and wires
puts "(hammer) opt_clean -purge"
opt_clean -purge
puts "(hammer) tee -o /home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.synth_check.rpt check -assert"
tee -o /home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.synth_check.rpt check -assert

puts "(hammer) tee -o /home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.synth_stat.txt stat -top mkTile -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib}"
tee -o /home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.synth_stat.txt stat -top mkTile -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_AO_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_INVBUF_RVT_TT_nldm_220122.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_OA_RVT_TT_nldm_211120.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SEQ_RVT_TT_nldm_220123.lib} -liberty {/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/derived_libraries/asap7sc7p5t_SIMPLE_RVT_TT_nldm_211120.lib}
puts "(hammer) write_verilog -noattr -noexpr -nohex -nodec -defparam \"/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.mapped.v\""
write_verilog -noattr -noexpr -nohex -nodec -defparam "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.mapped.v"

# flatten

# # OpenROAD will throw an error if the verilog from Yosys is not flattened
# # UPDATE ON THIS: nvm, it somehow works now...
# write_verilog -noattr -noexpr -nohex -nodec -defparam "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.mapped.v"

# BLIF file seems to be easier to parse than mapped verilog for find_regs functions so leave for now
# write_blif -top mkTile "/home/ubuntu/lotus_boru/build/hammer-native-1.3ns/obj/syn-rundir/mkTile.mapped.blif"
exit