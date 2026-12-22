# -*- coding: utf-8 -*-
"""A DECtalk PC board in software: 80C186, boot ROM, and the TMS320C15 SPC.

`Engine.load` restores a firmware release that was booted once at build time --
DIGITAL's own DT_DRIV and DT_LOAD downloading KERNEL.SYS, the dictionary, LTS,
PH, CMD and the language module into card RAM -- and `Engine.speak` then drives
the board exactly as the resident driver would, character by character through
the slot, collecting the parameter frames the kernel sends its speech processor
and rendering them.

Rendering is interleaved with sending, so audio starts coming back while the
rest of an utterance is still going in.
"""

import os
import pickle
import struct
import zlib
from time import monotonic as _now

from . import card as cardmod
from . import voicecache
from .card import Card
from .host import Host, CMD_FLUSH_SPEECH
from .spc import SAMPLE_RATE, Spc
from .tms import TMS, load_rom as load_dsp_rom

HERE = os.path.dirname(os.path.abspath(__file__))
ROMDIR = os.path.join(HERE, "rom")
FWDIR = os.path.join(HERE, "fw")
DSP_ROM = os.path.join(ROMDIR, "spc_034c__2-1-92.tms320p15nl.d3.bin")

# One pump is this many 186 instructions.
#
# This was a hundred and twenty thousand, on the assumption that fewer, larger
# slices cost less overhead.  They do not: measured over a whole utterance the
# board renders at the same two times real time anywhere between two thousand
# and a quarter of a million.  What the large slice did cost was latency.  A
# character can only be handed over once the kernel has taken the one before,
# which is a couple of thousand instructions of work, and the rest of the slice
# then went round the kernel's idle loop -- so a line of text went in two and a
# half times slower than it needed to, and the speech started that much later.
PUMP = 8000
# How many interrupt-terminated slices one pump may run.  Each speech frame
# ends in a DMA interrupt, so this is "at most two frames before coming back
# with the audio", which is what keeps the first sound of a key press close to
# the key press.
SUBSLICES = 2
# The most samples to render in one go, when nothing else says otherwise.
# The kernel can queue a couple of dozen frames at once -- a sixth of a second
# of speech -- and rendering all of them before returning is a sixth of a
# second in which the player is handed nothing, which is what a listener hears
# as a chop.  While an utterance is being spoken the caller asks for the piece
# size it is currently handing over instead, which starts at a single frame.
DRAIN_MAX = 1600
# Never sit on rendered audio longer than this waiting for a piece to fill up.
# Batching keeps the number of hand-overs down, but a piece that is still
# growing is a piece the player has not been given, and the player is the one
# with a deadline.
MAX_HOLD = 0.01
# When the board has finished, and when to give up on handing over a character.
# Both are budgets in 186 instructions rather than counts of calls, so that
# changing the pump size cannot quietly change what counts as silence.  The
# kernel feeds its processor continuously while speaking -- a pause between
# clauses is silent frames, not an absence of frames -- so the quiet budget
# only ever ends an utterance, it never interrupts one.
QUIET_CYCLES = 5400000
SEND_CYCLES = 72000000
# The most interpreted speech-processor steps one drain may take, and how many
# of them to take between looks at whether the speech is still wanted.  Eight
# thousand is about ten milliseconds.
SPC_CYCLES = 400000
SPC_SLICE = 8000
QUIET = max(8, QUIET_CYCLES // PUMP)
SEND_TRIES = max(50, SEND_CYCLES // PUMP)

# DECtalk's "speak what you have".
VT = chr(11)


class _Sink(object):
    """Stands in for the speech processor's parameter port."""

    def __init__(self):
        self.spc = None

    def write(self, w):
        q = self.spc.m.inq
        q.append(w)
        self.spc.m.bio = 1

    def read(self):
        return 0


def firmware_files(directory=FWDIR):
    out = {}
    if os.path.isdir(directory):
        for name in sorted(os.listdir(directory)):
            if name.endswith(".fw"):
                out[name[:-3]] = os.path.join(directory, name)
    return out


class Engine(object):
    def __init__(self):
        self.card = Card(cardmod.load_rom(ROMDIR))
        self.sink = _Sink()
        self.card.dsp = self.sink
        self.spc = Spc(TMS(load_dsp_rom(DSP_ROM)))
        self.sink.spc = self.spc
        self.host = Host(self.card)
        self.firmware = None
        self._image_path = None
        # Every release that has been asked for, unpacked, kept.  A megabyte
        # apiece and seventeen for all sixteen, against five to forty
        # milliseconds of reading and unpacking each time it is wanted again,
        # every one of which lands between a key press and the speech.
        self._images = {}

    # ------------------------------------------------------------- firmware
    def load(self, firmware, files=None):
        files = files or firmware_files()
        self._base = self._state = self.image(firmware, files)
        self.firmware = firmware
        self._image_path = files.get(firmware)
        self.reset(newcode=True)

    def image(self, firmware, files=None):
        """The release as it came off DT_LOAD, unpacked once and kept."""
        state = self._images.get(firmware)
        if state is None:
            files = files or firmware_files()
            with open(files[firmware], "rb") as f:
                state = pickle.loads(zlib.decompress(f.read()))
            self._images[firmware] = state
        return state

    # ------------------------------------------------------- resting states
    #
    # Everything the board is told costs about four milliseconds to act on
    # except the commands that define the voice -- the speaker itself and the
    # thirty-one `[:dv]` parameters.  Any one of those makes the kernel
    # rebuild the whole voice block and hand it to the speech processor, which
    # is better than half a second, and it is half a second whether one
    # parameter changed or all of them.
    #
    # Cancelling is a restore of a frozen board, so without this the speaker
    # would have to be named again after every cancel -- every announcement,
    # when the mouse is moving -- and everybody except Paul, whose name the
    # board already has, would answer half a second late.  So the voice is put
    # into the frozen board instead of in front of every utterance.
    #
    # Always built from the image the firmware was loaded with rather than
    # from the last resting state, so that what a cancel goes back to is
    # always the loaded board plus exactly one pass of commands, however many
    # times the voice has been changed.
    def bake(self, commands, abort=None):
        """Build the loaded board plus `commands`, without adopting it.

        The board is put back where it was before this was called, whether it
        finished or was abandoned, so this can be done speculatively while
        nothing is being spoken and dropped the moment there is something to
        say.  Returns None if it was abandoned.

        A board built once is kept on disk by `voicecache`, so after the first
        time ever this is a read of a quarter of a megabyte rather than two
        thirds of a second of the kernel rebuilding its voice block.
        """
        if self._image_path:
            state = voicecache.load(self._image_path, commands)
            if state is not None:
                return state
        keep = self._state
        self._state = self._base
        self.reset()
        # A word, not the commands on their own.  Reading a voice command
        # costs the board nothing; it rebuilds its voice block and hands it to
        # the speech processor when it next has something to say, so a board
        # frozen after the command alone is frozen a moment before the
        # expensive part and pays for it again after every restore.  The
        # samples this produces are thrown away -- this is the same thing
        # DT_LOAD's own start-up does, and the same thing the shipped images
        # were frozen after.
        for _piece in self.speak(commands + "a." + VT, abort=abort):
            pass
        state = None
        if abort is None or not abort():
            state = {"card": self.card.save(), "spc": self.spc.m.save()}
        self._state = keep
        self.reset()
        if state is not None and self._image_path:
            voicecache.save(self._image_path, commands, state)
        return state

    def base_state(self):
        """The release exactly as DT_LOAD left it."""
        return self._base

    def rest_at(self, state):
        """Adopt a resting state built earlier and go to it."""
        self._state = state
        self.reset()

    def reset(self, newcode=False):
        """Put the board back exactly where the firmware load left it.

        This is also how speech is cancelled.  The module's own FLUSH_SPEECH
        stops it and then needs an ENABLE before it will say anything again,
        and the board does not always come back from it; restoring the state
        the load ended in takes about six milliseconds, cannot wedge, and
        leaves nothing of the abandoned utterance behind.
        """
        self.card.restore(self._state["card"], flush=newcode)
        self.spc.m.restore(self._state["spc"])
        del self.spc.out[:]
        self.host.sync()

    # ---------------------------------------------------------------- speak
    def _run_spc(self, budget, abort):
        """spc.run(max_samples=budget, max_cycles=SPC_CYCLES), in slices.

        The interpreted parts of the speech processor are slow, and loading a
        new voice block is nearly all interpreted: one call took close to half
        a second, and a stop or a key press had to wait for the whole of it.
        `run` returns "cycles" only from an interpreted step, with every bit of
        state back in the machine, so the same number of steps taken in
        slices is the same computation -- `run` stops after max_cycles + 1
        steps, hence the - 1 -- and between slices there is a moment to ask
        whether anybody still wants it.
        """
        spc = self.spc
        left = SPC_CYCLES + 1
        while True:
            step = min(SPC_SLICE, left)
            before = len(spc.out)
            why = spc.run(max_samples=budget, max_cycles=step - 1)
            budget -= len(spc.out) - before
            left -= step
            if why != "cycles" or left <= 0 or budget <= 0 or abort():
                return

    def _drain(self, out, cap=DRAIN_MAX, abort=None):
        """Render at most `cap` samples into `out`; returns how many.

        The processor is left where it stands, so a queue holding more than
        that is picked up by the next call rather than rendered in one go that
        nothing can interrupt.
        """
        n = len(self.spc.m.inq)
        if n:
            # Bounded by what is actually queued -- a frame is eighteen words
            # and sixty-four samples -- so a processor that somehow stopped
            # consuming cannot turn this into an endless loop.
            limit = (n * 64) // 18 + 128
            if abort is None:
                self.spc.run(max_samples=min(limit, cap),
                             max_cycles=SPC_CYCLES)
            else:
                self._run_spc(min(limit, cap), abort)
        made = len(self.spc.out)
        if made:
            out.extend(self.spc.out)
            del self.spc.out[:]
        return made

    # The first handful of samples matter far more than the rest: they are the
    # difference between a key press that answers and one that lags.  The first
    # piece is a single speech frame, so the player starts as early as there is
    # anything to start on, and they grow from there into pieces big enough not
    # to spend the utterance handing them over.
    FIRST_CHUNK = 64
    MAX_CHUNK = 1600

    def speak(self, text, abort=None):
        """Yield 16-bit little-endian mono samples at 10 kHz as they appear."""
        if isinstance(text, str):
            text = text.encode("latin1", "replace")
        card, host, spc = self.card, self.host, self.spc
        buf = []
        chunk = self.FIRST_CHUNK
        # How far ahead of the player this is.  A piece may only be enlarged
        # while there is enough already handed over to cover making the next
        # one, or the growth outruns the renderer and drops a gap into the
        # first tenth of a second of a long utterance.  Measured rather than
        # assumed, because how fast a release renders varies by a third
        # between the oldest and the newest, and so does the machine.
        started = None
        ahead = 0.0
        held = _now()

        def emit():
            nonlocal chunk, started, ahead, held
            data = _pack(buf)
            del buf[:]
            now = _now()
            held = now
            if started is None:
                started = now
            ahead = ahead + len(data) / 2.0 / SAMPLE_RATE - (now - started)
            started = now
            if ahead > 2.0 * chunk / SAMPLE_RATE:
                chunk = min(chunk * 2, self.MAX_CHUNK)
            return data

        def due():
            """Is there audio that should not be held on to any longer?"""
            return buf and (len(buf) >= chunk or _now() - held >= MAX_HOLD)

        for ch in text:
            for _ in range(SEND_TRIES):
                if abort is not None and abort():
                    return
                if host.send_char(ch):
                    break
                card.run(PUMP, SUBSLICES)
                while self._drain(buf, chunk, abort):
                    if abort is not None and abort():
                        return
                    if due():
                        yield emit()
                if due():
                    yield emit()
            else:
                break
        quiet = 0
        while quiet < QUIET:
            if abort is not None and abort():
                return
            before = len(spc.m.inq) + len(spc.out) + len(buf)
            card.run(PUMP, SUBSLICES)
            while self._drain(buf, chunk, abort):
                if abort is not None and abort():
                    return
                if due():
                    yield emit()
            if due():
                yield emit()
            quiet = 0 if (len(spc.m.inq) + len(spc.out) + len(buf)) != before \
                else quiet + 1
            if len(buf) >= chunk:
                yield emit()
        while self._drain(buf, chunk, abort):
            if due():
                yield emit()
        if buf:
            yield emit()

    flush = reset


def _pack(samples):
    n = len(samples)
    return struct.pack("<%dh" % n,
                       *[-32768 if v < -32768 else (32767 if v > 32767 else v)
                         for v in samples])
