# -*- coding: utf-8 -*-
"""The DECtalk PC speech processor, fast enough to talk with.

The SPC ROM spends most of its time in two straight-line stretches: the source
generator (375h-3ABh, four passes per output sample) and the vocal tract
(499h-56Bh: a three-tap filter on the source, six cascade resonators and five
parallel sections summed with alternating signs).  Those are written out here
in Python, over the same data memory the interpreter uses and in the same fixed
point; everything else -- command parsing, the frame loader at 10Eh, the
once-per-pitch-period pulse at 3B0h, the digitised-sound path -- is left to the
interpreter in `tms.py`, which is exact.

Between one frame boundary and the next the route through those two stretches
never varies: noise, four excitation passes, tract, sixty-four times over, with
a single escape when the excitation reaches the pitch pulse and has to go back
to the ROM.  So `run` does not re-dispatch on `m.pc` once a sample.  It works
out where in the sample it is being resumed, loads the machine into local
variables, and then loops there until the pitch pulse, the frame boundary, the
sample budget or a dry input queue sends it back.

The hoist that makes that loop cheap rests on one fact about the ROM: the only
code that can write a resonator coefficient, a gain or the pitch period is the
frame loader or the pitch pulse, and reaching either of them means leaving the
loop.  So for as long as the loop runs those ninety-odd cells are constants and
are read once, sign-extended once, and never written back.  The forty-five
cells the loop does write -- the delay lines, the phase, the noise state, the
sample counter -- live in locals for the duration and are stored back on the
way out, so the data memory the interpreter sees is exactly what the ROM would
have left there, never a half-finished sample.  The two sets do not intersect,
and every store the loop makes names an address that was written into this file
rather than computed from data, so that stays true whatever the voice does.

Nothing is cached on the instance.  `Engine.reset` cancels speech by calling
`TMS.restore`, which binds a *new* list in place of `m.ram`, and it does that to
the same `Spc` object that was rendering the abandoned utterance; `ram` is
therefore re-bound at the top of every call and the coefficients are re-read on
every entry to the loop.  A cache that survived that would not crash, it would
quietly speak the last voice.

There is one place where holding data memory in locals can be caught out, and
it is guarded rather than argued away: the digitised ring is addressed through
a pointer in C2h, and where that pointer goes is data.  If it were aimed at a
held word the ROM would read what it had just written and this loop would read
what it had written a frame ago.  The output stage below checks the pointer
against the window that is provably none of the loop's business and writes the
held words out before the read anywhere else.  `work/merge_ring.py` aims the
pointer at every held address in turn; without that guard the samples differ on
eighty-eight of ninety-eight cases, including two the ROM's own ring can reach.

Two identities are used throughout and neither is obvious.

The chip's `SACH dma,n` is written in the ROM as ((ACC << n) & FFFFFFFFh) >> 16
and here as (ACC >> (16 - n)) & FFFFh.  Both select bits (16-n)..(31-n) of the
accumulator.  Reducing modulo 2**32 cannot disturb a bit below 32, and Python's
>> on a negative integer is an arithmetic shift of the infinite two's-complement
representation, which is what the final mask to sixteen bits reads -- so the two
agree for every integer of either sign, including the sums that really do leave
thirty-two bits, which the three-tap filter and the cascade produce.  It saves a
shift and a mask in each of the twenty-odd stores a sample makes.

Sign extension is a table, `_SGN`, indexed by the unsigned word.  Every index in
this file is masked to sixteen bits first, so a value that escaped its range
would raise IndexError here rather than wrap quietly somewhere later.

WHAT THIS IS WORTH, and where the next second is.  On the bundled 32-bit
interpreter this renders the two captured streams at about 49000 samples a
second against the shipped model's 28000 -- 1.6x to 1.8x, measured by
alternating the two files inside one process, because a single `spcbench.py`
figure on a machine with a screen reader on it wanders by thirty per cent.
Through the whole board, speaking a sentence with `Engine`, it is 2.2x real
time against 3.2x-3.8x on six firmware releases, with the audio byte for byte
the same.

The interesting number is the one that says to stop here.  The ROM is still
executing about nine instructions per output sample -- the frame loader at 10Eh
and the pitch pulse at 3B0h -- and `TMS.step` costs about 1.6 microseconds
each, so the interpreter is now something like seven tenths of `run` and this
file is the other three.  Roughly six of those nine instructions belong to the
pitch pulse, and a third of the entire interpreted budget is one self-contained
leaf routine at 655h-689h: forty-two instructions, a polynomial over six cells
of data memory, called four hundred and thirty-four times per six thousand
samples.  `work/merge_where.py` prints that breakdown.  Making the tract faster
again buys very little -- deleting all six cascade resonators outright only
gains eight per cent -- so the next real speed-up is that routine, and after it
the rest of the pulse.

The output FIFO and its 10 kHz interrupt are skipped.  They exist to pace the
chip against a DAC and nothing here is being paced; samples come out of `out`
in the order the DAC would have seen them.

ONE THING HERE IS NOT WHAT THE CHIP DOES, on purpose.  From the three-tap
filter at 4C1h to the last subtraction before the DAC, the chip cuts every
result to sixteen bits, and a result that does not fit wraps: a little too loud
comes back as very loud, with the wrong sign.  Inside a resonator that feeds on
itself, and what is heard is a high squeal over a broken voice.  The software
up to 4.5 does not get there, but for a few places in the 4.5 news release at
the very highest pitch.  4.6 raised the early gains -- Frank's first from 63 to
74, Wendy's second from 62 to 71 -- and then Frank, Wendy, Betty and Ursula go
over at any pitch.  So here those values are as wide as they need to be, and a
sample is cut to size once, at the very end, in `engine._pack`, where it is
held at the limit instead of wrapping.  A voice that always fitted is not
touched: while nothing leaves sixteen bits, the two ways of working give the
same numbers.  What the interpreter in `tms.py` does is still what the chip
does, wrap and all.

A delay cell that does not fit has to survive in the data memory from one call
to the next, so it is left there with WIDE added, which a word of the chip's
own can never be.  WIDE is a multiple of 65536, so whatever masks the cell to
sixteen bits, as the interpreter does with every cell it reads, sees the word
the chip would have had.

None of the above is taken on trust.  `work/spcbench.py` renders both captured
streams through an interpreter of the ROM and requires every sample to be
identical; `work/review_resume.py` and `work/verify_frameloop_resume.py` render
one call against many short ones and compare the whole machine, not just the
samples; `work/review_restore.py` and `work/verify_frameloop_restore.py` cancel
in the middle and restore to a different firmware's board; `work/review_fuzz.py`
and `work/probe_fuzz_micro.py` drop adversarial data memory in and compare all
256 words against the shipped model; `work/verify_frameloop_gaps.py` settles the
store identity and both arms of the output stage in closed form; and
`work/merge_ring.py` aims the digitised pointer at every held cell.

Two things the gate does not do, and the next person should know both.  It
compares `range(min(len(want), len(got)))`, so a model that returned early
would still print EXACT -- the sample count in the same line is what says it
did not.  And the two captured streams leave parts of this file dark: C3h is
zero throughout both, so the digitised arm of the output stage never runs under
the gate; three of the five parallel sections never take their all-zero
shortcut; nothing ever enters at 499h; and the ring guard never fires.  Those
are exactly what the fuzz and the closed-form checks are for.

`work/audit_writes.py` reports the store *sequence* as differing, and that is
expected rather than a failure: the ROM writes a delay cell the instant it
computes it and this file writes it when the loop ends, so the order and the
count differ even though the same file reports the final memory identical.  A
model that stores as it goes, like `work/spc_cand_hoist.py`, passes it; this
one cannot and should not be made to.
"""

# Kept because they are part of this module's published surface; the hot code
# below spells both masks out as literals instead, because a constant is one
# bytecode and a global is not.
M16 = 0xFFFF
M32 = 0xFFFFFFFF

SAMPLE_RATE = 10000          # the 186's timer 0 clocks the SPC at this rate
FRAME_SAMPLES = 64           # 108h counts 40h samples before the next frame

# Sign extension is the commonest operation in the signal path -- every value
# read out of a 16-bit memory has to become a Python int of the right sign
# before it can be multiplied -- and a lookup costs about half what the
# conditional costs.  The table is 65536 entries: a quarter of a megabyte of
# pointers plus the integer objects they point at, about 1.3 MB in all on the
# bundled 32-bit build, and 1.2 ms to build at import.  That is paid once for
# the life of the process, and the add-on already keeps about a megabyte per
# frozen firmware board.
_SGN = list(range(0x8000)) + list(range(-0x8000, 0))

# What marks a delay cell of the tract that is wider than the chip's sixteen
# bits; see the top of this file.
WIDE = 1 << 48


def _s16(v):
    v &= M16
    return v - 0x10000 if v & 0x8000 else v


class Spc(object):
    """Wraps a `tms.TMS` running the SPC ROM."""

    def __init__(self, machine):
        self.m = machine
        self.out = []

    # ---------------------------------------------------------------- drive
    def run(self, max_samples=None, max_cycles=8000000):
        """Advance until the parameter queue runs dry or the budget is spent."""
        m = self.m
        ram = m.ram
        out_append = self.out.append
        mstep = m.step
        sgn = _SGN
        cycles = 0
        produced = 0
        # A budget of None becomes a number no run will ever reach, so the
        # per-sample test is one comparison rather than a test for None and a
        # comparison.  A budget of zero or less still lets one sample out and
        # then notices, which is what the old length test did with it.
        budget = max_samples if max_samples is not None else 1 << 62

        while True:
            pc = m.pc

            # Three entry points, and only three: the top of a sample, the top
            # of an excitation pass (where the pitch pulse comes back to), and
            # the top of the tract.  Anywhere else is the ROM's business.
            if pc == 0x375:
                stage = 0
            elif pc == 0x395:
                stage = 1
            elif pc == 0x499:
                stage = 2
            else:
                if not m.inq and pc == 0x10E:
                    return "dry"
                mstep()
                cycles += 1
                if cycles > max_cycles:
                    return "cycles"
                continue

            # ------------------------------------------------- coefficients
            # Read-only for as long as the loop below runs.  The frame loader
            # at 10Eh and the pitch pulse at 3B0h are the only things that
            # rewrite them, and both of those are on the other side of a break.
            k2B = sgn[ram[0x2B]]
            k7C = sgn[ram[0x7C]]
            k28 = sgn[ram[0x28]]
            k6F = sgn[ram[0x6F]]
            k2A = sgn[ram[0x2A]]
            k15 = sgn[ram[0x15]]
            k74 = sgn[ram[0x74]]
            k73 = sgn[ram[0x73]]
            k16 = sgn[ram[0x16]]
            k13 = sgn[ram[0x13]]
            k7E = sgn[ram[0x7E]]
            k14 = sgn[ram[0x14]]
            k66 = sgn[ram[0x66]]
            k67 = sgn[ram[0x67]]
            k68 = sgn[ram[0x68]]
            kC1 = ram[0xC1]
            kC3 = ram[0xC3]
            # 4B0h-4B5h asks whether the aspiration gain and the frication gain
            # together clear one unit in the high byte.  Both are coefficients,
            # so the answer is one as well, and the test need not be repeated a
            # thousand times a frame.
            q7D = 1 if k16 + k13 - 256 <= 0 else 0

            c0b2 = sgn[ram[0x65]]
            c0b1 = sgn[ram[0x64]]
            c0b0 = sgn[ram[0x63]]
            c1b2 = sgn[ram[0x62]]
            c1b1 = sgn[ram[0x61]]
            c1b0 = sgn[ram[0x60]]
            c2b2 = sgn[ram[0x5F]]
            c2b1 = sgn[ram[0x5E]]
            c2b0 = sgn[ram[0x5D]]
            c3b2 = sgn[ram[0x5C]]
            c3b1 = sgn[ram[0x5B]]
            c3b0 = sgn[ram[0x5A]]
            c4b2 = sgn[ram[0x59]]
            c4b1 = sgn[ram[0x58]]
            c4b0 = sgn[ram[0x57]]
            c5b2 = sgn[ram[0x56]]
            c5b1 = sgn[ram[0x55]]
            c5b0 = sgn[ram[0x54]]

            p0b2 = sgn[ram[0x53]]
            p0b1 = sgn[ram[0x52]]
            p0b0 = sgn[ram[0x51]]
            p1b2 = sgn[ram[0x50]]
            p1b1 = sgn[ram[0x4F]]
            p1b0 = sgn[ram[0x4E]]
            p2b2 = sgn[ram[0x4D]]
            p2b1 = sgn[ram[0x4C]]
            p2b0 = sgn[ram[0x4B]]
            p3b2 = sgn[ram[0x4A]]
            p3b1 = sgn[ram[0x49]]
            p3b0 = sgn[ram[0x48]]
            p4b2 = sgn[ram[0x47]]
            p4b1 = sgn[ram[0x46]]
            p4b0 = sgn[ram[0x45]]
            # A parallel section whose five words are all zero can only produce
            # zero, so the ROM's output for it is the running sum negated.
            # Three of the five are coefficients, so that much of the question
            # is settled once and the per-sample test is down to three words.
            p0nz = p0b2 or p0b1 or p0b0
            p1nz = p1b2 or p1b1 or p1b0
            p2nz = p2b2 or p2b1 or p2b0
            p3nz = p3b2 or p3b1 or p3b0
            p4nz = p4b2 or p4b1 or p4b0

            # -------------------------------------------------------- state
            # Everything the fast path writes.  It is read back out of these
            # locals until the loop ends and then stored, so the interpreter
            # never sees a half-finished sample.
            lfsr = sgn[ram[0x20]]
            n78 = sgn[ram[0x78]]
            n79 = sgn[ram[0x79]]
            n7A = sgn[ram[0x7A]]
            f0F = sgn[ram[0x0F]]
            nu = ram[0x21]
            ns = sgn[nu]
            ph71 = sgn[ram[0x71]]
            s10 = sgn[ram[0x10]]
            cc6 = sgn[ram[0xC6]]
            cc7 = sgn[ram[0xC7]]
            sc = sgn[ram[0x11]]
            r42 = sgn[ram[0x42]]
            s75 = sgn[ram[0x75]]
            s7B = sgn[ram[0x7B]]
            s7D = sgn[ram[0x7D]]
            t43 = sgn[ram[0x43]]
            t44 = sgn[ram[0x44]]
            fc = ram[0x27]

            # The delay lines of the tract, 41h down to 2Ch.
            (c0z2, c0z1, c1z2, c1z1, c2z2, c2z1,
             c3z2, c3z1, c4z2, c4z1, c5z2, c5z1,
             p0z2, p0z1, p1z2, p1z1, p2z2, p2z1,
             p3z2, p3z1, p4z2, p4z1) = [
                sgn[v] if v < 0x10000 else v - WIDE for v in ram[0x41:0x2B:-1]]

            cnt = 0
            stop = 0
            nextpc = 0x375
            # 6Ch is the ROM's count of excitation passes still owed, and it is
            # ours to write only from the moment this loop runs a noise block,
            # which is where the ROM itself sets it to four.  Entering at 499h
            # means the excitation for this sample is already behind us, so
            # until then 6Ch belongs to whoever put the machine there and is
            # handed back untouched.
            own6C = stage != 2

            # ------------------------------------------------- a whole frame
            while True:
                if stage:
                    # Resumed part-way through a sample.  6Ch is the ROM's own
                    # count, so picking it up is all it takes to carry on where
                    # the pulse left off.
                    cnt = sgn[ram[0x6C]] if stage == 1 else 0
                    stage = 0
                else:
                    # ------------------------------------ 375h: the noise
                    # Three of the ROM's sixteen-bit wraps cannot happen and so
                    # are not written.  A word shifted right two still fits in
                    # a word.  24574 times a word is under 2**31, so that
                    # product shifted down fifteen lands within plus or minus
                    # 24574.  And those two ranges sum to -32766..32764, two
                    # counts inside a signed word, so the store into 21h that
                    # the ROM makes here and overwrites unread a few
                    # instructions later cannot wrap either -- which is also
                    # why only the second of those two stores is kept.
                    lfsr = sgn[(lfsr * 20077 + 12345) & 0xFFFF]
                    n21 = lfsr >> 2
                    f0F = 24574 * n78 >> 15
                    t = f0F + n21
                    acc = n7A * 1499 + n79 * -2913 + (t << 12)
                    n7A = n79
                    n79 = t
                    n78 = t
                    nu = (acc >> 12) & 0xFFFF
                    ns = sgn[nu]
                    if k2B > sc:
                        # Halving a signed word cannot leave a signed word, so
                        # the mask is only owed on the way back to 21h.
                        ns >>= 1
                        nu = ns & 0xFFFF
                    ram[0x21] = nu
                    cnt = 4
                    own6C = True

                # ------------------------------- 395h: the excitation passes
                while cnt > 0:
                    cnt -= 1
                    if k7C >= sc:
                        # The glottal ramp is held down.  The phase is zero,
                        # and the only thing done to the phase before it
                        # becomes the source is a multiply by the pulse
                        # amplitude, so the source is zero as well and both
                        # the multiply and the sign extension can go.  This is
                        # seven or eight passes in ten on the captured
                        # streams, and a zero source then adds nothing to the
                        # mixer below either.
                        ph71 = 0
                        src = 0
                    else:
                        s10 = sgn[(s10 - k28) & 0xFFFF]
                        ph71 = sgn[((s10 << 12) + (ph71 << 16)) >> 16 & 0xFFFF]
                        src = sgn[(ph71 * k6F >> 12) & 0xFFFF]
                    if k2A == sc:
                        # The pitch pulse.  42h is the one thing 488h reads
                        # from us, and the count in 6Ch is how it finds its way
                        # back into the middle of this loop.
                        r42 = src
                        nextpc = 0x3B0
                        stop = 3
                        break
                    acc = cc7 * -2896 + cc6 * 5903
                    if src:
                        acc += src * 1360
                    cc7 = cc6
                    cc6 = sgn[(acc >> 12) & 0xFFFF]
                    r42 = cc6
                    # The ROM wraps this counter to sixteen bits.  Adding one
                    # to a signed word can only leave the range at one value,
                    # so the table is not worth asking.
                    sc += 1
                    if sc == 0x8000:
                        sc = -0x8000
                if stop:
                    break

                # --------------------------------------- 499h: the tract
                acc = s75 * k15 + r42 * k74
                s75 = sgn[(acc >> 15) & 0xFFFF]
                ram[0x1F] = nu
                acc = k73 * ns + (s75 << 15)
                v = sgn[(acc >> 15) & 0xFFFF]

                if sc > k7C:
                    s7B = k16
                    s7D = q7D
                v = sgn[(v * s7B >> 12) & 0xFFFF]
                acc = k13 * ns + (v << 15)
                src = sgn[(acc >> 15) & 0xFFFF]
                r42 = src

                # 4C1h: three-tap filter over the source.  From here to the
                # last subtraction nothing is cut to sixteen bits, where the
                # chip would cut everything: that is the squeal, and the top
                # of this file says why.
                acc = t44 * k68 + t43 * k67 + src * k66
                t44 = t43
                t43 = src
                x = acc >> 12

                # Six cascade resonators, written out rather than walked with a
                # pair of moving pointers: the addresses are fixed in the ROM,
                # so making them names costs nothing.  The ROM's rounding step
                # sits between the first product and the second, so it tests
                # that product's sign alone.
                acc = c0z2 * c0b2
                if acc <= 0:
                    acc += 8192
                acc += c0z1 * c0b1 + x * c0b0
                c0z2 = c0z1
                x = c0z1 = acc >> 12

                acc = c1z2 * c1b2
                if acc <= 0:
                    acc += 8192
                acc += c1z1 * c1b1 + x * c1b0
                c1z2 = c1z1
                x = c1z1 = acc >> 12

                acc = c2z2 * c2b2
                if acc <= 0:
                    acc += 8192
                acc += c2z1 * c2b1 + x * c2b0
                c2z2 = c2z1
                x = c2z1 = acc >> 12

                acc = c3z2 * c3b2
                if acc <= 0:
                    acc += 8192
                acc += c3z1 * c3b1 + x * c3b0
                c3z2 = c3z1
                x = c3z1 = acc >> 12

                acc = c4z2 * c4b2
                if acc <= 0:
                    acc += 8192
                acc += c4z1 * c4b1 + x * c4b0
                c4z2 = c4z1
                x = c4z1 = acc >> 12

                acc = c5z2 * c5b2
                if acc <= 0:
                    acc += 8192
                acc += c5z1 * c5b1 + x * c5b0
                c5z2 = c5z1
                x = c5z1 = acc >> 12

                # 519h: squelch a cascade output that has gone quiet.  7Dh is
                # only ever a one or a zero here, but the ROM may have left
                # something else in it, so its sign is still what is tested;
                # and a negative threshold fails both halves of the ROM's
                # compare exactly as it fails this one.
                if s7D > 0:
                    if (-x if x < 0 else x) <= k7E:
                        x = 128

                # Five parallel sections, alternating sign, noise-driven
                if p0z2 or p0z1 or p0nz:
                    acc = p0z2 * p0b2 + p0z1 * p0b1 + ns * p0b0
                    p0z2 = p0z1
                    p0z1 = acc >> 12
                    x = p0z1 - x
                else:
                    x = -x

                if p1z2 or p1z1 or p1nz:
                    acc = p1z2 * p1b2 + p1z1 * p1b1 + ns * p1b0
                    p1z2 = p1z1
                    p1z1 = acc >> 12
                    x = p1z1 - x
                else:
                    x = -x

                if p2z2 or p2z1 or p2nz:
                    acc = p2z2 * p2b2 + p2z1 * p2b1 + ns * p2b0
                    p2z2 = p2z1
                    p2z1 = acc >> 12
                    x = p2z1 - x
                else:
                    x = -x

                if p3z2 or p3z1 or p3nz:
                    acc = p3z2 * p3b2 + p3z1 * p3b1 + ns * p3b0
                    p3z2 = p3z1
                    p3z1 = acc >> 12
                    x = p3z1 - x
                else:
                    x = -x

                if p4z2 or p4z1 or p4nz:
                    acc = p4z2 * p4b2 + p4z1 * p4b1 + ns * p4b0
                    p4z2 = p4z1
                    p4z1 = acc >> 12
                    x = p4z1 - x
                else:
                    x = -x

                x -= sgn[(k14 * ns >> 15) & 0xFFFF]
                ram[0x0E] = x & 0xFFFF

                # 60Ah without the FIFO: mix in the digitised path and emit.
                # Both arms of 629h add the same two words with the same shift,
                # so the sum is formed once; the twelve-bit store then takes the
                # half of it or, with the ROM's rounding unit added in first,
                # the whole of it -- 4096 divided through by the 4096 shift is
                # the +1.  C3h is zero on both captured streams, so the first
                # arm is reached only by the closed-form check in
                # `work/verify_frameloop_gaps.py` and by the fuzz.
                #
                # This is the one place the hoist can be caught out.  The ring
                # is addressed through a pointer in C2h, and where that pointer
                # goes is data, not code: if it lands on a cell the loop is
                # holding in a local it would read what the loop has not
                # written back yet and the ROM would have read what it had just
                # written.  On every board this driver can produce it cannot --
                # the ROM walks the pointer down to 80h and reloads it from
                # C1h, and all sixteen frozen firmware images hold C0h in both,
                # so it only ever reads 80h..C0h, which this loop never writes.
                # Rather than rest on that, the pointer is checked against the
                # window that is provably none of the loop's business, and
                # anywhere else the held words are put where the ROM would look
                # before the read.  Two comparisons a sample, and the branch has
                # never been taken by a board, only by the fuzz that found the
                # hole.
                ar1 = ram[0xC2] & 0xFF
                if ar1 < 0x80 or ar1 > 0xC5:
                    for a, w in ((0x0F, f0F), (0x10, s10), (0x11, sc),
                                 (0x20, lfsr), (0x27, fc), (0x42, r42),
                                 (0x43, t43), (0x44, t44), (0x71, ph71),
                                 (0x75, s75), (0x78, n78), (0x79, n79),
                                 (0x7A, n7A), (0x7B, s7B), (0x7D, s7D),
                                 (0xC6, cc6), (0xC7, cc7),
                                 (0x41, c0z2), (0x40, c0z1),
                                 (0x3F, c1z2), (0x3E, c1z1),
                                 (0x3D, c2z2), (0x3C, c2z1),
                                 (0x3B, c3z2), (0x3A, c3z1),
                                 (0x39, c4z2), (0x38, c4z1),
                                 (0x37, c5z2), (0x36, c5z1),
                                 (0x35, p0z2), (0x34, p0z1),
                                 (0x33, p1z2), (0x32, p1z1),
                                 (0x31, p2z2), (0x30, p2z1),
                                 (0x2F, p3z2), (0x2E, p3z1),
                                 (0x2D, p4z2), (0x2C, p4z1)):
                        ram[a] = w & 0xFFFF
                    if own6C:
                        ram[0x6C] = cnt & 0xFFFF
                y = x + sgn[ram[ar1]]
                ar1 = (ar1 - 1) & 0xFF
                ram[0xC2] = ar1
                # Not cut to size here: `engine._pack` holds it at the limit.
                if kC3:
                    out_append(y >> 1)
                else:
                    out_append(y + 1)
                if ar1 == 0x80:
                    ram[0xC5] = 1
                    ram[0xC2] = kC1

                # 56Dh-10Bh: count the sample off against the frame length.
                # Left to the ROM these are seven interpreted instructions in
                # every sample, and an interpreted instruction costs about 1.6
                # microseconds, so they are written out too.
                produced += 1
                fcv = (fc + 1) & 0xFFFF
                if sgn[fcv] < 0x40:
                    fc = fcv
                    if produced < budget:
                        continue
                    stop = 2
                else:
                    fc = 0
                    nextpc = 0x10E
                    stop = 2 if produced >= budget else 1
                break

            # -------------------------------------------- hand the chip back
            ram[0x20] = lfsr & 0xFFFF
            ram[0x78] = n78 & 0xFFFF
            ram[0x79] = n79 & 0xFFFF
            ram[0x7A] = n7A & 0xFFFF
            ram[0x0F] = f0F & 0xFFFF
            if own6C:
                ram[0x6C] = cnt & 0xFFFF
            ram[0x71] = ph71 & 0xFFFF
            ram[0x10] = s10 & 0xFFFF
            ram[0xC6] = cc6 & 0xFFFF
            ram[0xC7] = cc7 & 0xFFFF
            ram[0x11] = sc & 0xFFFF
            ram[0x42] = r42 & 0xFFFF
            ram[0x75] = s75 & 0xFFFF
            ram[0x7B] = s7B & 0xFFFF
            ram[0x7D] = s7D & 0xFFFF
            ram[0x43] = t43 & 0xFFFF
            ram[0x44] = t44 & 0xFFFF
            ram[0x27] = fc
            ram[0x41:0x2B:-1] = [
                v & 0xFFFF if -0x8000 <= v < 0x8000 else v + WIDE
                for v in (c0z2, c0z1, c1z2, c1z1, c2z2, c2z1,
                          c3z2, c3z1, c4z2, c4z1, c5z2, c5z1,
                          p0z2, p0z1, p1z2, p1z1, p2z2, p2z1,
                          p3z2, p3z1, p4z2, p4z1)]
            m.pc = nextpc
            m.acc = 0
            if stop == 2:
                return "samples"
