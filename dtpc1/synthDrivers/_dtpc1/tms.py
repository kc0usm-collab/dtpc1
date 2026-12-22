# -*- coding: utf-8 -*-
"""A TMS320C15 interpreter, enough to run the DECtalk PC's SPC ROM.

This is the reference, not the shipping synthesiser: it is perhaps a hundred
times too slow to speak with.  Its job is to turn a captured parameter stream
into the samples the real chip would have produced, so a fast model of the same
signal flow has something exact to be measured against.

Word conventions follow the TMS32010: the accumulator is 32 bits, the
multiplier leaves a full 32-bit product in P (two Q15 operands give Q30, which
is why the ROM stores results with `SACH x,1`), and `SACH x,n` stores
((ACC << n) >> 16).
"""

M16 = 0xFFFF
M32 = 0xFFFFFFFF


def s16(v):
    v &= M16
    return v - 0x10000 if v & 0x8000 else v


def s32(v):
    v &= M32
    return v - 0x100000000 if v & 0x80000000 else v


class TMS(object):
    def __init__(self, prog, ram_words=256):
        self.prog = list(prog)
        self.ram = [0] * ram_words
        self.acc = 0            # 32-bit, held as unsigned
        self.p = 0              # 32-bit product
        self.t = 0
        self.ar = [0, 0]
        self.arp = 0
        self.dp = 0
        self.ovm = 0
        self.ov = 0
        self.intm = 1
        self.stack = []
        self.pc = 0
        self.cycles = 0
        self.bio = 0            # BIOZ loops while low, so low = nothing waiting
        self.inq = []           # words the 186 has queued for PA1
        self.out = []           # samples written to PA1
        self.int_period = 500   # 5 MIPS / 10 kHz
        self._next_int = self.int_period
        self.halted = False

    # ------------------------------------------------------------- helpers
    def _dma(self, w):
        """Data address for the low byte of an instruction word.

        Indirect operands name the next ARP in bit 0 unconditionally.  The SPC
        ROM only works that way: its filters walk two pointers at once, AR1
        over the delay line and AR0 over the coefficients, alternating on every
        instruction, and the routine that hands a finished sample to the output
        FIFO lands on the head slot the interrupt drains only under this rule.
        """
        lo = w & 0xFF
        if not (lo & 0x80):
            return (self.dp << 7) | (lo & 0x7F)
        a = self.ar[self.arp] & 0xFF
        if lo & 0x20:
            self.ar[self.arp] = (a + 1) & 0xFFFF
        elif lo & 0x10:
            self.ar[self.arp] = (a - 1) & 0xFFFF
        self.arp = lo & 1
        return a

    def _setacc(self, v):
        v = int(v)
        if v > 0x7FFFFFFF or v < -0x80000000:
            self.ov = 1
            if self.ovm:
                v = 0x7FFFFFFF if v > 0 else -0x80000000
        self.acc = v & M32

    def _status(self):
        st = (self.ov << 15) | (self.ovm << 14) | (self.intm << 13) | 0x1E00
        return st | (self.arp << 8) | 0x00FE | self.dp

    def _loadstatus(self, v):
        self.ov = (v >> 15) & 1
        self.ovm = (v >> 14) & 1
        self.intm = (v >> 13) & 1
        self.arp = (v >> 8) & 1
        self.dp = v & 1

    # ---------------------------------------------------------------- I/O
    def port_in(self, pa):
        if self.inq:
            return self.inq.pop(0)
        return 0

    def port_out(self, pa, value):
        if pa == 1:
            self.out.append(s16(value))

    def _update_bio(self):
        self.bio = 1 if self.inq else 0

    # --------------------------------------------------------------- step
    def step(self):
        w = self.prog[self.pc]
        self.pc = (self.pc + 1) & 0xFFF
        hi = w >> 8
        self.cycles += 1

        if hi <= 0x0F:                              # ADD dma, shift
            a = self._dma(w)
            self._setacc(s32(self.acc) + (s16(self.ram[a]) << hi))
        elif hi <= 0x1F:                            # SUB
            a = self._dma(w)
            self._setacc(s32(self.acc) - (s16(self.ram[a]) << (hi - 0x10)))
        elif hi <= 0x2F:                            # LAC
            a = self._dma(w)
            self._setacc(s16(self.ram[a]) << (hi - 0x20))
        elif hi in (0x30, 0x31):                    # SAR
            a = self._dma(w)
            self.ram[a] = self.ar[hi - 0x30] & M16
        elif hi in (0x38, 0x39):                    # LAR
            a = self._dma(w)
            self.ar[hi - 0x38] = self.ram[a] & M16
        elif 0x40 <= hi <= 0x47:                    # IN
            a = self._dma(w)
            self.ram[a] = self.port_in(hi - 0x40) & M16
            self._update_bio()
        elif 0x48 <= hi <= 0x4F:                    # OUT
            a = self._dma(w)
            self.port_out(hi - 0x48, self.ram[a])
        elif 0x50 <= hi <= 0x57:                    # SACL
            a = self._dma(w)
            self.ram[a] = (self.acc << (hi - 0x50)) & M16
        elif 0x58 <= hi <= 0x5F:                    # SACH
            a = self._dma(w)
            self.ram[a] = ((self.acc << (hi - 0x58)) >> 16) & M16
        elif hi == 0x60:                            # ADDH
            a = self._dma(w)
            self._setacc(s32(self.acc) + (s16(self.ram[a]) << 16))
        elif hi == 0x61:                            # ADDS
            a = self._dma(w)
            self._setacc(s32(self.acc) + (self.ram[a] & M16))
        elif hi == 0x62:                            # SUBH
            a = self._dma(w)
            self._setacc(s32(self.acc) - (s16(self.ram[a]) << 16))
        elif hi == 0x63:                            # SUBS
            a = self._dma(w)
            self._setacc(s32(self.acc) - (self.ram[a] & M16))
        elif hi == 0x64:                            # SUBC
            a = self._dma(w)
            d = (self.ram[a] & M16) << 15
            acc = self.acc & M32
            r = acc - d
            if r & 0x80000000:
                self.acc = (acc << 1) & M32
            else:
                self.acc = ((r << 1) | 1) & M32
        elif hi == 0x65:                            # ZALH
            a = self._dma(w)
            self.acc = ((self.ram[a] & M16) << 16) & M32
        elif hi == 0x66:                            # ZALS
            a = self._dma(w)
            self.acc = self.ram[a] & M16
        elif hi == 0x67:                            # TBLR
            a = self._dma(w)
            self.ram[a] = self.prog[self.acc & 0xFFF] & M16
        elif hi == 0x68:                            # MAR / LARP
            self._dma(w)
        elif hi == 0x69:                            # DMOV
            a = self._dma(w)
            self.ram[(a + 1) & 0xFF] = self.ram[a]
        elif hi == 0x6A:                            # LT
            a = self._dma(w)
            self.t = self.ram[a] & M16
        elif hi == 0x6B:                            # LTD
            a = self._dma(w)
            self._setacc(s32(self.acc) + s32(self.p))
            self.t = self.ram[a] & M16
            self.ram[(a + 1) & 0xFF] = self.ram[a]
        elif hi == 0x6C:                            # LTA
            a = self._dma(w)
            self._setacc(s32(self.acc) + s32(self.p))
            self.t = self.ram[a] & M16
        elif hi == 0x6D:                            # MPY
            a = self._dma(w)
            self.p = (s16(self.t) * s16(self.ram[a])) & M32
        elif hi == 0x6E:                            # LDPK
            self.dp = w & 1
        elif hi == 0x6F:                            # LDP
            a = self._dma(w)
            self.dp = self.ram[a] & 1
        elif 0x70 <= hi <= 0x71:                    # LARK
            self.ar[hi - 0x70] = w & 0xFF
        elif hi == 0x78:                            # XOR
            a = self._dma(w)
            self.acc = (self.acc ^ (self.ram[a] & M16)) & M32
        elif hi == 0x79:                            # AND
            a = self._dma(w)
            self.acc = (self.acc & (self.ram[a] & M16)) & 0xFFFF
        elif hi == 0x7A:                            # OR
            a = self._dma(w)
            self.acc = (self.acc | (self.ram[a] & M16)) & M32
        elif hi == 0x7B:                            # LST
            a = self._dma(w)
            self._loadstatus(self.ram[a])
        elif hi == 0x7C:                            # SST
            lo = w & 0xFF
            a = ((1 << 7) | (lo & 0x7F)) if not (lo & 0x80) else self._dma(w)
            self.ram[a] = self._status()
        elif hi == 0x7D:                            # TBLW
            a = self._dma(w)
            self.prog[self.acc & 0xFFF] = self.ram[a]
        elif hi == 0x7E:                            # LACK
            self._setacc(w & 0xFF)
        elif hi == 0x7F:
            self._misc(w)
        elif 0x80 <= hi <= 0x9F:                    # MPYK
            k = w & 0x1FFF
            if k & 0x1000:
                k -= 0x2000
            self.p = (s16(self.t) * k) & M32
        elif hi in _BRANCH:
            self._branch(hi)
        else:
            raise RuntimeError("bad opcode %04X at %03X" % (w, self.pc - 1))

    def _misc(self, w):
        if w == 0x7F80:
            pass
        elif w == 0x7F81:
            self.intm = 1
        elif w == 0x7F82:
            self.intm = 0
        elif w == 0x7F88:
            self._setacc(abs(s32(self.acc)))
        elif w == 0x7F89:
            self.acc = 0
        elif w == 0x7F8A:
            self.ovm = 0
        elif w == 0x7F8B:
            self.ovm = 1
        elif w == 0x7F8C:                           # CALA
            self.stack.append(self.pc)
            self.pc = self.acc & 0xFFF
        elif w == 0x7F8D:                           # RET
            self.pc = self.stack.pop() if self.stack else 0
        elif w == 0x7F8E:                           # PAC
            self._setacc(s32(self.p))
        elif w == 0x7F8F:                           # APAC
            self._setacc(s32(self.acc) + s32(self.p))
        elif w == 0x7F90:                           # SPAC
            self._setacc(s32(self.acc) - s32(self.p))
        elif w == 0x7F9C:                           # PUSH
            self.stack.append(self.acc & M16)
        elif w == 0x7F9D:                           # POP
            self._setacc(self.stack.pop() if self.stack else 0)
        else:
            raise RuntimeError("bad misc %04X" % w)

    def _branch(self, hi):
        target = self.prog[self.pc]
        self.pc = (self.pc + 1) & 0xFFF
        a = s32(self.acc)
        take = False
        if hi == 0xF9:
            take = True
        elif hi == 0xF8:                            # CALL
            self.stack.append(self.pc)
            take = True
        elif hi == 0xF4:                            # BANZ
            take = (self.ar[self.arp] & M16) != 0
            self.ar[self.arp] = (self.ar[self.arp] - 1) & M16
        elif hi == 0xF5:                            # BV
            take = bool(self.ov)
            self.ov = 0
        elif hi == 0xF6:                            # BIOZ
            take = self.bio == 0
        elif hi == 0xFA:
            take = a < 0
        elif hi == 0xFB:
            take = a <= 0
        elif hi == 0xFC:
            take = a > 0
        elif hi == 0xFD:
            take = a >= 0
        elif hi == 0xFE:
            take = a != 0
        elif hi == 0xFF:
            take = a == 0
        if take:
            self.pc = target & 0xFFF

    # ---------------------------------------------------------- snapshots
    def save(self):
        """Everything the chip carries across a frame.

        The speech processor is configured once, by a voice block the kernel
        sends when it starts; a board restored from a snapshot never sends it
        again, so the processor's own state has to travel with the board or
        the first utterance comes out squelched.
        """
        return {"ram": list(self.ram), "pc": self.pc, "acc": self.acc,
                "p": self.p, "t": self.t, "ar": list(self.ar),
                "arp": self.arp, "dp": self.dp, "ovm": self.ovm,
                "ov": self.ov, "intm": self.intm, "stack": list(self.stack),
                "cycles": self.cycles}

    def restore(self, st):
        self.ram = list(st["ram"])
        self.pc = st["pc"]
        self.acc = st["acc"]
        self.p = st["p"]
        self.t = st["t"]
        self.ar = list(st["ar"])
        self.arp = st["arp"]
        self.dp = st["dp"]
        self.ovm = st["ovm"]
        self.ov = st["ov"]
        self.intm = st["intm"]
        self.stack = list(st["stack"])
        self.cycles = st["cycles"]
        self._next_int = self.cycles + self.int_period
        self.inq = []
        self.bio = 0

    # ---------------------------------------------------------------- run
    def run(self, limit=None):
        """Execute until the input queue is exhausted, or `limit` cycles."""
        n = 0
        while True:
            if self.cycles >= self._next_int:
                self._next_int += self.int_period
                if not self.intm:
                    self.intm = 1
                    self.stack.append(self.pc)
                    self.pc = 2
            self.step()
            n += 1
            if limit is not None and n >= limit:
                return "limit"
            if self.halted:
                return "halt"


_BRANCH = {0xF4, 0xF5, 0xF6, 0xF8, 0xF9, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE, 0xFF}


def load_rom(path):
    b = open(path, "rb").read()
    return [(b[i] << 8) | b[i + 1] for i in range(0, len(b), 2)]
