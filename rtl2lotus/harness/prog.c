/* Small self-contained workload for the Rocket core: an LCG pass over an array
   plus a reduction, repeated.  Loads, stores, multiplies and branches, all
   inside the 16 KiB DRAM window, with no MMIO and no syscalls. */
#define N 128
static unsigned long a[N];

int main(void) {
    unsigned long s = 1;
    for (int iter = 0; iter < 64; ++iter) {
        for (int i = 0; i < N; ++i)
            a[i] = a[i] * 6364136223846793005UL + 1442695040888963407UL + i;
        s = 0;
        for (int i = 0; i < N; ++i)
            s += a[i];
        a[iter & (N - 1)] ^= s;
    }
    /* completion marker: a store the testbench can spot on the write channel */
    *(volatile unsigned long *)0x80003f00UL = 0xC0FFEE0000000000UL | (s & 0xffffffffUL);
    return (int)s;
}
