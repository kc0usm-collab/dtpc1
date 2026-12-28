# -*- coding: utf-8 -*-
"""The DECtalk PC card: an 80C186, 1 MB of DRAM, the 16 KB boot ROM, and the
TMS320C15 speech processor behind a pair of I/O ports.

The card's own peripherals hang off the 186's programmable chip selects.  The
boot ROM programs PACS = 007Ch, which puts PCS0..PCS6 at I/O 400h, 480h, 500h,
580h, 600h, 680h and 700h, 128 bytes apart; everything the card talks to lives
at one of those seven addresses:

    400h  host mailbox   -- card reads the host's command word, writes status
    480h  host data      -- one 16-bit word each way
    500h  speech proc    -- 16-bit word to the DSP
    580h  speech status  -- read by the card between words
    680h  bulk in        -- DMA1's source; the host pushes download bytes here
    700h  board control  -- written once at reset

The 186's own peripheral control block sits at FF00h in I/O space.  Only the
parts the firmware uses are modelled: the three timers, the interrupt
controller, and the two DMA channels (the download path is DMA1 reading 680h).
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _add_unicorn(path=None):
    """Put the bundled Unicorn built for this process on sys.path.

    NVDA 2026.1 and later are 64-bit, and a 64-bit NVDA cannot load the 32-bit
    unicorn.dll.  It only ever worked there by borrowing a 64-bit Unicorn that
    another add-on had already loaded, which happens once the Select
    Synthesizer dialog has imported every driver but never at start-up, so
    NVDA fell back to OneCore whenever it started with this synthesiser.
    """
    arch = "x64" if sys.maxsize > 2 ** 32 else "x86"
    for cand in (path, os.path.join(_HERE, "..", "work", "lib", arch),
                 os.path.join(_HERE, "lib", arch)):
        if cand and os.path.isdir(cand) and cand not in sys.path:
            sys.path.insert(0, os.path.abspath(cand))
            return


_add_unicorn()
from unicorn import (Uc, UcError, UC_ARCH_X86, UC_MODE_16, UC_HOOK_INSN,
                     UC_HOOK_INTR,
                     UC_HOOK_CODE, UC_HOOK_MEM_INVALID, UC_PROT_ALL,
                     UC_PROT_READ, UC_PROT_EXEC)
from unicorn.x86_const import (
    UC_X86_INS_IN, UC_X86_INS_OUT, UC_X86_REG_CS, UC_X86_REG_IP,
    UC_X86_REG_SS, UC_X86_REG_SP, UC_X86_REG_AX, UC_X86_REG_BX,
    UC_X86_REG_CX, UC_X86_REG_DX, UC_X86_REG_SI, UC_X86_REG_DI,
    UC_X86_REG_BP, UC_X86_REG_DS, UC_X86_REG_ES, UC_X86_REG_EFLAGS)

RAM_END = 0xFC000          # the boot ROM's own memory test walks up to here
ROM_BASE = 0xFC000
ROM_SIZE = 0x4000
PCB = 0xFF00               # 186 peripheral control block, I/O space

P_MAILBOX = 0x400
P_DATA = 0x480
P_DSP = 0x500
P_DSPSTAT = 0x580
P_PCS4 = 0x600
P_BULK = 0x680
P_CTRL = 0x700

# A frame of speech on its way to the speech processor: its kind, which is 0,
# and seventeen parameters.
FRAME_WORDS = 18

REGS = (UC_X86_REG_AX, UC_X86_REG_BX, UC_X86_REG_CX, UC_X86_REG_DX,
        UC_X86_REG_SI, UC_X86_REG_DI, UC_X86_REG_BP, UC_X86_REG_SP,
        UC_X86_REG_CS, UC_X86_REG_DS, UC_X86_REG_ES, UC_X86_REG_SS,
        UC_X86_REG_IP, UC_X86_REG_EFLAGS)


def load_rom(dirname):
    lo = open(os.path.join(dirname, "pc_boot_hxl.am27c64.d6.e26"), "rb").read()
    hi = open(os.path.join(dirname, "pc_boot_hxh.am27c64.d8.e27"), "rb").read()
    rom = bytearray(len(lo) * 2)
    rom[0::2] = lo
    rom[1::2] = hi
    return bytes(rom)


class Timer(object):
    __slots__ = ("count", "maxa", "maxb", "mode", "alt")

    def __init__(self):
        self.count = 0
        self.maxa = 0
        self.maxb = 0
        self.mode = 0
        self.alt = False


class Card(object):
    """One DECtalk PC board.  `dsp` receives every word written to PCS2."""

    def __init__(self, rom, dsp=None, ram_end=RAM_END):
        self.rom = rom
        self.dsp = dsp
        self.uc = Uc(UC_ARCH_X86, UC_MODE_16)
        # The ROM has to be genuinely unwritable: the kernel sizes the board's
        # memory by writing and reading back, and if the top of the map answers
        # it walks past 1 MB and wraps its paragraph count to zero.
        self.uc.mem_map(0, ram_end, UC_PROT_ALL)
        self.uc.mem_map(ram_end, 0x100000 - ram_end,
                        UC_PROT_READ | UC_PROT_EXEC)
        self.uc.mem_write(ROM_BASE, rom)
        self.ram_end = ram_end
        self._bind_fast()

        # host <-> card mailboxes
        self.to_card = 0            # word the host last wrote to 400h
        self.to_host = 0            # word the card last wrote to 400h
        self.data_to_card = 0       # 480h, host -> card
        self.data_to_host = 0       # 480h, card -> host
        self.bulk = bytearray()     # bytes the host pushed at 680h
        self.ctrl = 0
        self.dsp_status = 0

        # 186 peripherals
        self.pcb = bytearray(0x100)
        self.timers = [Timer(), Timer(), Timer()]
        self.dma = [dict(src=0, dst=0, tc=0, con=0) for _ in range(2)]
        self.imask = 0x00FD
        self.inservice = 0
        self.request = 0
        self.icon = {0x38: 0x0F, 0x3A: 0x0F, 0x3C: 0x0F, 0x3E: 0x0F,
                     0x32: 0x0F, 0x34: 0x0F, 0x36: 0x0F}
        self.int_pending = []
        self.cycles = 0
        self.halted = False
        self.trap = None            # optional per-instruction callback
        self.io_trace = None        # set to a list to record port traffic
        self._interrupted = False
        # Diagnostics.  How many emu_start calls a stretch of speech took, and
        # how many of those ran to their full length, is the difference between
        # a release that keeps up and one that spends its time in a wait loop.
        self.slices = 0
        self.slices_full = 0
        # Speech frames handed to the speech processor, for whoever wants to
        # know where in the sound something happened: each makes 64 samples.
        self.frames = 0

        self.uc.hook_add(UC_HOOK_INSN, self._in, None, 1, 0, UC_X86_INS_IN)
        self.uc.hook_add(UC_HOOK_INSN, self._out, None, 1, 0, UC_X86_INS_OUT)
        self.uc.hook_add(UC_HOOK_INTR, self._intr)
        self.reset()

    # ------------------------------------------------------- fast accessors
    def _bind_fast(self):
        """Talk to the Unicorn library directly for the hot calls.

        Unicorn's Python wrapper works out a ctypes class for every register
        read and builds a new buffer for every memory read.  Between a key
        press and the first sound the card makes tens of thousands of those
        calls, and the wrapper, not the emulation, was most of the time.  These
        do the same library calls with buffers made once, and give back exactly
        what the wrapper would: a zeroed 64-bit register read, and bytes.
        """
        import ctypes
        try:
            from unicorn.unicorn_py3 import unicorn as ucm
            lib = ucm.uclib
            h = self.uc._uch
        except (ImportError, AttributeError):
            return              # an unfamiliar binding: keep the wrapper calls
        rbuf = ctypes.c_uint64(0)
        rref = ctypes.byref(rbuf)
        wbuf = ctypes.c_uint64(0)
        wref = ctypes.byref(wbuf)
        mbuf = ctypes.create_string_buffer(2)
        lib_rr, lib_rw = lib.uc_reg_read, lib.uc_reg_write
        lib_mr, lib_mw = lib.uc_mem_read, lib.uc_mem_write
        lib_start = lib.uc_emu_start
        uc = self.uc

        def reg(r):
            rbuf.value = 0
            if lib_rr(h, r, rref):
                return uc.reg_read(r)       # let the wrapper raise properly
            return rbuf.value

        def set_reg(r, v):
            wbuf.value = v & 0xFFFFFFFFFFFFFFFF
            if lib_rw(h, r, wref):
                uc.reg_write(r, v)

        def rw(addr):
            addr &= 0xFFFFF
            if lib_mr(h, addr, mbuf, 2):
                b = uc.mem_read(addr, 2)
                return b[0] | (b[1] << 8)
            raw = mbuf.raw
            return raw[0] | (raw[1] << 8)

        def ww(addr, v):
            addr &= 0xFFFFF
            data = bytes((v & 0xFF, (v >> 8) & 0xFF))
            if lib_mw(h, addr, data, 2):
                uc.mem_write(addr, data)

        def emu_start(begin, until, timeout, count):
            uc._hook_exception = None
            status = lib_start(h, begin, until, timeout, count)
            if status:
                raise UcError(status)
            if uc._hook_exception is not None:
                raise uc._hook_exception

        # An interrupt is the kernel's supervisor call, hundreds of times a
        # sentence.  Done one register and one word at a time it was fourteen
        # library calls; batched it is five, or eight when the frame being
        # pushed would wrap the stack segment or the top of memory.
        in_ids = (ctypes.c_int * 5)(UC_X86_REG_SS, UC_X86_REG_SP,
                                    UC_X86_REG_EFLAGS, UC_X86_REG_CS,
                                    UC_X86_REG_IP)
        in_vals = [ctypes.c_uint64(0) for _ in range(5)]
        in_ptrs = (ctypes.c_void_p * 5)(*[ctypes.addressof(v) for v in in_vals])
        out_ids = (ctypes.c_int * 4)(UC_X86_REG_SP, UC_X86_REG_EFLAGS,
                                     UC_X86_REG_CS, UC_X86_REG_IP)
        out_vals = [ctypes.c_uint64(0) for _ in range(4)]
        out_ptrs = (ctypes.c_void_p * 4)(*[ctypes.addressof(v) for v in out_vals])
        ivt = ctypes.create_string_buffer(4)
        lib_rrb, lib_rwb = lib.uc_reg_read_batch, lib.uc_reg_write_batch
        v_ss, v_sp, v_fl, v_cs, v_ip = in_vals
        o_sp, o_fl, o_cs, o_ip = out_vals
        slow_interrupt = self.interrupt

        def interrupt(intno):
            a = (intno * 4) & 0xFFFFF
            for v in in_vals:
                v.value = 0
            if (a > 0xFFFFC or lib_mr(h, a, ivt, 4)
                    or lib_rrb(h, in_ids, in_ptrs, 5)):
                slow_interrupt(intno)
                return
            raw = ivt.raw
            off = raw[0] | (raw[1] << 8)
            seg = raw[2] | (raw[3] << 8)
            ss = v_ss.value
            sp = (v_sp.value - 6) & 0xFFFF
            fl = v_fl.value
            base = ss * 16 + sp
            if sp <= 0xFFFA and base + 6 <= 0x100000:
                cs, ip = v_cs.value, v_ip.value
                frame = bytes((ip & 0xFF, (ip >> 8) & 0xFF,
                               cs & 0xFF, (cs >> 8) & 0xFF,
                               fl & 0xFF, (fl >> 8) & 0xFF))
                if lib_mw(h, base, frame, 6):
                    uc.mem_write(base, frame)
            else:
                ww(ss * 16 + ((sp + 4) & 0xFFFF), fl & 0xFFFF)
                ww(ss * 16 + ((sp + 2) & 0xFFFF), v_cs.value)
                ww(ss * 16 + sp, v_ip.value)
            o_sp.value = sp
            o_fl.value = fl & ~0x0300
            o_cs.value = seg
            o_ip.value = off
            if lib_rwb(h, out_ids, out_ptrs, 4):
                set_reg(UC_X86_REG_SP, sp)
                set_reg(UC_X86_REG_EFLAGS, fl & ~0x0300)
                set_reg(UC_X86_REG_CS, seg)
                set_reg(UC_X86_REG_IP, off)

        self._reg = reg
        self._set_reg = set_reg
        self._rw = rw
        self._ww = ww
        self._emu_start = emu_start
        self.interrupt = interrupt

    def _reg(self, r):
        return self.uc.reg_read(r)

    def _set_reg(self, r, v):
        self.uc.reg_write(r, v)

    def _emu_start(self, begin, until, timeout, count):
        self.uc.emu_start(begin, until, timeout, count)

    # ----------------------------------------------------------- interrupts
    def _intr(self, uc, intno, data):
        """Real-mode INT.  Unicorn never walks the IVT itself, and the kernel
        uses INT 31h as its own supervisor call, so this has to be here."""
        self.interrupt(intno)

    def interrupt(self, intno):
        u = self.uc
        off = self._rw(intno * 4)
        seg = self._rw(intno * 4 + 2)
        ss = self._reg(UC_X86_REG_SS)
        sp = (self._reg(UC_X86_REG_SP) - 6) & 0xFFFF
        fl = self._reg(UC_X86_REG_EFLAGS)
        self._ww(ss * 16 + ((sp + 4) & 0xFFFF), fl & 0xFFFF)
        self._ww(ss * 16 + ((sp + 2) & 0xFFFF), self._reg(UC_X86_REG_CS))
        self._ww(ss * 16 + sp, self._reg(UC_X86_REG_IP))
        self._set_reg(UC_X86_REG_SP, sp)
        self._set_reg(UC_X86_REG_EFLAGS, fl & ~0x0300)
        self._set_reg(UC_X86_REG_CS, seg)
        self._set_reg(UC_X86_REG_IP, off)

    def _rw(self, addr):
        b = self.uc.mem_read(addr & 0xFFFFF, 2)
        return b[0] | (b[1] << 8)

    def _ww(self, addr, v):
        self.uc.mem_write(addr & 0xFFFFF, bytes([v & 0xFF, (v >> 8) & 0xFF]))

    # ---------------------------------------------------------------- reset
    def reset(self):
        u = self.uc
        self._set_reg(UC_X86_REG_CS, 0xFFFF)
        self._set_reg(UC_X86_REG_IP, 0x0000)
        self._set_reg(UC_X86_REG_DS, 0)
        self._set_reg(UC_X86_REG_ES, 0)
        self._set_reg(UC_X86_REG_SS, 0)
        self._set_reg(UC_X86_REG_SP, 0)
        self._set_reg(UC_X86_REG_EFLAGS, 0x0002)
        self.pc = 0xFFFF0

    # ------------------------------------------------------------------ I/O
    def _in(self, uc, port, size, data):
        v = self._read(port, size)
        if self.io_trace is not None:
            self.io_trace.append(("i", port, v, self._pc()))
            if len(self.io_trace) > 40000:
                del self.io_trace[:20000]
        return v

    def _read(self, port, size):
        base = port & 0xFF80
        if port >= PCB:
            return self._pcb_read(port - PCB, size)
        if base == P_MAILBOX:
            return self.to_card
        if base == P_DATA:
            return self.data_to_card
        if base == P_DSPSTAT:
            return self.dsp_status
        if base == P_DSP:
            return self.dsp.read() if self.dsp else 0
        if base == P_BULK:
            return self._bulk_byte()
        if base == P_PCS4:
            return 0
        if base == P_CTRL:
            return self.ctrl
        return 0

    def _out(self, uc, port, size, value, data):
        if self.io_trace is not None:
            self.io_trace.append(("o", port, value & 0xFFFF, self._pc()))
            if len(self.io_trace) > 40000:
                del self.io_trace[:20000]
        base = port & 0xFF80
        if port >= PCB:
            self._pcb_write(port - PCB, value, size)
            return
        if base == P_MAILBOX:
            self.to_host = value & 0xFFFF
            self.on_status(value & 0xFFFF)
        elif base == P_DATA:
            self.data_to_host = value & 0xFFFF
        elif base == P_DSP:
            if self.dsp:
                self.dsp.write(value & 0xFFFF)
        elif base == P_CTRL:
            self.ctrl = value & 0xFFFF
        elif base == P_PCS4:
            pass

    def on_status(self, value):
        """Hook: the card published a new status word."""

    # ----------------------------------------------------------------- bulk
    def push_bulk(self, data):
        """Host side: hand the card download bytes.  DMA1 drains them."""
        self.bulk.extend(data)
        self._run_dma()

    def _out_channel(self, port):
        """A DMA channel running memory -> the I/O port `port`, if any."""
        for i, ch in enumerate(self.dma):
            if not (ch["con"] & 0x0002):        # ST/STOP
                continue
            if not ((ch["con"] >> 12) & 1):     # source must be memory
                continue
            if (ch["con"] >> 15) & 1:           # destination must be I/O
                continue
            if (ch["dst"] & 0xFF80) != port:
                continue
            yield i, ch

    def _advance_src(self, ch, step):
        if (ch["con"] >> 10) & 1:
            ch["src"] = (ch["src"] + step) & 0xFFFFF
        elif (ch["con"] >> 11) & 1:
            ch["src"] = (ch["src"] - step) & 0xFFFFF

    def _finish(self, i, ch):
        if ch["tc"]:
            return
        if (ch["con"] >> 9) & 1:
            ch["con"] &= ~0x0002
        if (ch["con"] >> 8) & 1:
            self.raise_irq("dma%d" % i)

    def drain_dsp(self):
        """Hand the speech processor everything the 186 has queued for it.

        The kernel sends parameter frames by DMA: words out of RAM into I/O
        500h, destination-synchronised so the real chip sets the pace.  Nothing
        here needs that pace -- the frames are rendered afterwards -- so the
        queue is emptied at once and the firmware is free to run ahead.
        """
        for i, ch in self._out_channel(P_DSP):
            word = ch["con"] & 1
            n = 0
            kind = None
            while ch["tc"] and (ch["con"] & 0x0002):
                src = ch["src"] & 0xFFFFF
                if word:
                    b = self.uc.mem_read(src, 2)
                    v = b[0] | (b[1] << 8)
                else:
                    v = self.uc.mem_read(src, 1)[0]
                if self.dsp is not None:
                    self.dsp.write(v)
                if not n:
                    kind = v
                self._advance_src(ch, 2 if word else 1)
                ch["tc"] = (ch["tc"] - 1) & 0xFFFF
                n += 1
                if n > 0x20000:
                    break
            if n == FRAME_WORDS and kind == 0:
                self.frames += 1
            self._finish(i, ch)
            return n
        return 0

    def _bulk_byte(self):
        """A card-side read of the bulk port: one byte out of RAM by DMA."""
        for i, ch in self._out_channel(P_BULK):
            if not ch["tc"]:
                continue
            b = self.uc.mem_read(ch["src"] & 0xFFFFF, 1)[0]
            self._advance_src(ch, 1)
            ch["tc"] = (ch["tc"] - 1) & 0xFFFF
            self._finish(i, ch)
            return b
        if self.bulk:
            return self.bulk.pop(0)
        return 0

    def host_read_bulk(self):
        """Host side of the same port: the card DMAs a byte out to the host."""
        return self._bulk_byte()

    def _run_dma(self):
        """Drain queued host bytes into whichever channel is set up for them."""
        for i, ch in enumerate(self.dma):
            if not (ch["con"] & 0x0002):        # ST/STOP
                continue
            if (ch["con"] >> 12) & 1:           # source in memory, not I/O
                continue
            if not ((ch["con"] >> 15) & 1):     # destination not memory
                continue
            while self.bulk and ch["tc"] and (ch["con"] & 0x0002):
                n = min(len(self.bulk), ch["tc"])
                if (ch["con"] >> 13) & 1:       # destination increments
                    self.uc.mem_write(ch["dst"] & 0xFFFFF, bytes(self.bulk[:n]))
                    ch["dst"] = (ch["dst"] + n) & 0xFFFFF
                else:
                    self.uc.mem_write(ch["dst"] & 0xFFFFF,
                                      bytes(self.bulk[n - 1:n]))
                del self.bulk[:n]
                ch["tc"] = (ch["tc"] - n) & 0xFFFF
                if ch["tc"] == 0:
                    if (ch["con"] >> 9) & 1:
                        ch["con"] &= ~0x0002
                    if (ch["con"] >> 8) & 1:
                        self.raise_irq("dma%d" % i)
            return

    # ------------------------------------------------------------------ PCB
    def _pcb_read(self, off, size):
        t = {0x50: 0, 0x58: 1, 0x60: 2}
        if off in (0x50, 0x58, 0x60):
            return self.timers[t[off]].count & 0xFFFF
        if off in (0x52, 0x5A, 0x62):
            return self.timers[{0x52: 0, 0x5A: 1, 0x62: 2}[off]].maxa
        if off in (0x54, 0x5C):
            return self.timers[{0x54: 0, 0x5C: 1}[off]].maxb
        if off in (0x56, 0x5E, 0x66):
            return self.timers[{0x56: 0, 0x5E: 1, 0x66: 2}[off]].mode
        if 0xC0 <= off <= 0xDB:
            ch = self.dma[0 if off < 0xD0 else 1]
            o = off & 0x0F
            return {0x00: ch["src"] & 0xFFFF, 0x02: (ch["src"] >> 16) & 0xF,
                    0x04: ch["dst"] & 0xFFFF, 0x06: (ch["dst"] >> 16) & 0xF,
                    0x08: ch["tc"], 0x0A: ch["con"]}.get(o, 0)
        if off == 0x28:
            return self.imask
        if off == 0x2C:
            return self.inservice
        if off == 0x2E:
            return self.request
        if off in self.icon:
            return self.icon[off]
        return self.pcb[off] | (self.pcb[off + 1] << 8)

    def _pcb_write(self, off, value, size):
        value &= 0xFFFF
        self.pcb[off] = value & 0xFF
        self.pcb[off + 1] = (value >> 8) & 0xFF
        if off in (0x50, 0x58, 0x60):
            self.timers[{0x50: 0, 0x58: 1, 0x60: 2}[off]].count = value
        elif off in (0x52, 0x5A, 0x62):
            self.timers[{0x52: 0, 0x5A: 1, 0x62: 2}[off]].maxa = value
        elif off in (0x54, 0x5C):
            self.timers[{0x54: 0, 0x5C: 1}[off]].maxb = value
        elif off in (0x56, 0x5E, 0x66):
            tm = self.timers[{0x56: 0, 0x5E: 1, 0x66: 2}[off]]
            tm.mode = value
            if value & 0x4000:              # INH: only then does EN apply
                pass
            tm.alt = False
        elif 0xC0 <= off <= 0xDB:
            ch = self.dma[0 if off < 0xD0 else 1]
            o = off & 0x0F
            if o == 0x00:
                ch["src"] = (ch["src"] & 0xF0000) | value
            elif o == 0x02:
                ch["src"] = (ch["src"] & 0xFFFF) | ((value & 0xF) << 16)
            elif o == 0x04:
                ch["dst"] = (ch["dst"] & 0xF0000) | value
            elif o == 0x06:
                ch["dst"] = (ch["dst"] & 0xFFFF) | ((value & 0xF) << 16)
            elif o == 0x08:
                ch["tc"] = value
            elif o == 0x0A:
                if value & 0x0004:          # CHG: the ST bit is meaningful
                    ch["con"] = value
                else:
                    ch["con"] = (ch["con"] & 0x0002) | (value & ~0x0002)
                self._run_dma()
                self.drain_dsp()
        elif off == 0x28:
            # IMASK and the per-source MSK bits are two views of one register
            # file; the boot ROM only ever writes one of them.
            self.imask = value
            for name, (con, bit, vec) in self.SOURCES.items():
                m = 0x08 if (value >> bit) & 1 else 0
                self.icon[con] = (self.icon.get(con, 0x0F) & ~0x08) | m
        elif off == 0x22:                   # EOI
            self.inservice = 0
        elif off in self.icon:
            self.icon[off] = value
            for name, (con, bit, vec) in self.SOURCES.items():
                if con == off:
                    if value & 0x08:
                        self.imask |= (1 << bit)
                    else:
                        self.imask &= ~(1 << bit)

    # ----------------------------------------------------- interrupt sources
    # (control register offset, IMASK bit, vector type)
    SOURCES = {
        "tmr0": (0x32, 0, 0x08), "tmr1": (0x32, 0, 0x12), "tmr2": (0x32, 0, 0x13),
        "dma0": (0x34, 1, 0x0A), "dma1": (0x36, 2, 0x0B),
        "int0": (0x38, 3, 0x0C), "int1": (0x3A, 4, 0x0D),
        "int2": (0x3C, 5, 0x0E), "int3": (0x3E, 6, 0x0F),
    }

    def raise_irq(self, name):
        if name not in self.int_pending:
            self.int_pending.append(name)
        # An interrupt can only be delivered between emu_start calls, and the
        # firmware sits in a tight wait for the DMA-complete one after every
        # speech frame.  Ending the slice here turns that wait from a whole
        # slice of spinning into a few instructions.
        #
        # Only for the DMA completions, though, and only when the vector could
        # actually be taken.  The timer is a scheduler heartbeat that can
        # perfectly well wait for the next slice, and stopping for it was a
        # feedback loop: more stops meant more slices, each of which advanced
        # the emulated timer again, which raised more ticks.  It cost the 1992
        # to 1995 releases a third of their speed, because their DMA channel
        # runs at the same interrupt priority as the timer and so loses the
        # arbitration that keeps the later ones out of it.
        if not name.startswith("dma"):
            return
        con, bit, _vec = self.SOURCES[name]
        if (self.icon.get(con, 0x0F) & 0x08) or (self.imask & (1 << bit)):
            return
        # The slice is ended even when the interrupt flag is clear.  The 1992
        # to 1995 kernels arm the transfer inside a critical section, so the
        # completion always lands with interrupts off; run() then re-enters in
        # short steps until the firmware lets it in, which costs a few
        # thousand instructions instead of the rest of the slice.
        self._interrupted = True
        self.uc.emu_stop()

    def _deliverable(self):
        """The highest-priority pending source the mask registers allow."""
        best = None
        for name in self.int_pending:
            con, bit, vec = self.SOURCES[name]
            if self.icon.get(con, 0x0F) & 0x08:      # MSK
                continue
            if self.imask & (1 << bit):
                continue
            pri = self.icon.get(con, 0x0F) & 7
            if best is None or pri < best[0]:
                best = (pri, name, vec)
        return best

    def _service_irq(self):
        """Take one interrupt if the CPU will have it.  True if one was taken."""
        if not self.int_pending:
            return False
        best = self._deliverable()
        if best is None:
            return False
        if not (self._reg(UC_X86_REG_EFLAGS) & 0x200):
            return False
        self.int_pending.remove(best[1])
        self.interrupt(best[2])
        return True

    # ------------------------------------------------------------------ run
    # Steps taken while an interrupt is waiting on the firmware to re-enable
    # them, and how many before giving up and letting the slice run on.
    WAIT_SLICE = 3000
    WAIT_MAX = 24

    def run(self, count=200000, subslices=64):
        """Advance the 186 by roughly `count` instructions.

        An interrupt raised from an I/O hook cuts the slice short, so the run
        is made of sub-slices: whatever is left is re-entered once the vector
        has been taken.  Nothing downstream needs the instruction count to be
        exact -- only the timers use it, and they pace work that is handshaked
        anyway -- so `count` is charged once.
        """
        u = self.uc
        self.cycles += count
        self._tick_timers(count)
        taken = 0
        waited = 0
        wait = self.WAIT_SLICE
        while True:
            self.slices += 1
            if self._service_irq():
                wait = self.WAIT_SLICE
            self._interrupted = False
            # A completion that arrived while the firmware had interrupts off
            # is not lost, only held; step in short bursts until it lets go
            # rather than spending the rest of the slice inside its wait loop.
            # The burst doubles each time, because how long a release keeps
            # interrupts off varies by an order of magnitude between them and
            # a fixed step is either too many calls or too much spinning.
            short = self._deliverable() is not None
            self.pc = self._pc()
            try:
                self._emu_start(self.pc, 0, 0, wait if short else count)
            except UcError:
                self.pc = self._pc()
                raise
            self.pc = self._pc()
            self.drain_dsp()
            if short:
                waited += 1
                wait = min(wait * 2, count)
                if waited > self.WAIT_MAX:
                    return self.pc
                continue
            if not self._interrupted:
                self.slices_full += 1
                return self.pc
            taken += 1
            if taken >= subslices:
                return self.pc
        return self.pc

    def _pc(self):
        return ((self._reg(UC_X86_REG_CS) << 4)
                + self._reg(UC_X86_REG_IP)) & 0xFFFFF

    def _tick_timers(self, count):
        # A 186 timer counts once per four CPU clocks.  Instructions are not
        # clocks, but nothing here needs the ratio to be exact -- the timers
        # only pace work that is otherwise handshaked.
        for i, tm in enumerate(self.timers):
            if not (tm.mode & 0x8000):          # EN
                continue
            mx = tm.maxb if tm.alt else tm.maxa
            if mx == 0:
                mx = 0x10000
            tm.count += count // 4
            while tm.count >= mx:
                tm.count -= mx
                if tm.mode & 0x0002:            # ALT
                    tm.alt = not tm.alt
                    mx = tm.maxb if tm.alt else tm.maxa
                    if mx == 0:
                        mx = 0x10000
                if tm.mode & 0x2000:            # INT
                    self.raise_irq("tmr%d" % i)
                if not (tm.mode & 0x0001):      # CONT clear: one shot
                    tm.mode &= ~0x8000
                    break

    # ------------------------------------------------------------ snapshots
    def save(self):
        ram = self.uc.mem_read(0, self.ram_end)
        regs = [self.uc.reg_read(r) for r in REGS]
        return {
            "ram": bytes(ram), "regs": regs, "pc": self.pc,
            "to_card": self.to_card, "to_host": self.to_host,
            "data_to_card": self.data_to_card, "data_to_host": self.data_to_host,
            "ctrl": self.ctrl, "pcb": bytes(self.pcb),
            "timers": [(t.count, t.maxa, t.maxb, t.mode, t.alt) for t in self.timers],
            "dma": [dict(d) for d in self.dma],
            "imask": self.imask, "icon": dict(self.icon),
            "int_pending": list(self.int_pending),
            "bulk": bytes(self.bulk), "cycles": self.cycles,
        }

    def restore(self, st, flush=False):
        self.uc.mem_write(0, st["ram"])
        # Unicorn keeps translated blocks of whatever used to be at these
        # addresses and writing over them does not throw them away, so a
        # different firmware release -- different code, same addresses --
        # needs the cache dropped or the board carries on running the release
        # it was restored from.  Restoring the same release does not: the code
        # is identical and the translations are still correct, and throwing
        # them away would make the utterance after every cancel re-translate
        # the kernel, which costs about a sixth of a second of latency.
        #
        # The whole cache is flushed rather than a range removed: asking for a
        # megabyte-wide removal, repeatedly, crashes inside Unicorn.
        if flush:
            self.uc.ctl_flush_tb()
        for r, v in zip(REGS, st["regs"]):
            self.uc.reg_write(r, v)
        self.pc = st["pc"]
        self.to_card = st["to_card"]
        self.to_host = st["to_host"]
        self.data_to_card = st["data_to_card"]
        self.data_to_host = st["data_to_host"]
        self.ctrl = st["ctrl"]
        self.pcb = bytearray(st["pcb"])
        for t, v in zip(self.timers, st["timers"]):
            t.count, t.maxa, t.maxb, t.mode, t.alt = v
        self.dma = [dict(d) for d in st["dma"]]
        self.imask = st["imask"]
        self.icon = dict(st["icon"])
        self.int_pending = list(st["int_pending"])
        self.bulk = bytearray(st["bulk"])
        self.cycles = st["cycles"]
