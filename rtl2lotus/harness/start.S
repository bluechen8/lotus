    .section .text.init,"ax",@progbits
    .globl _start
_start:
    la    sp, _stack_top
    call  main
hang:
    j     hang
