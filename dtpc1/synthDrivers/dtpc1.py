# -*- coding: UTF-8 -*-
"""NVDA synthesiser driver for the DECtalk PC card.

There is no DECtalk library here and no DECtalk process.  The add-on carries
the card: an 80C186 with its 16 KB boot ROM, a megabyte of DRAM, and the
TMS320C15 speech processor whose mask ROM does the actual synthesis.  Sixteen
releases of DIGITAL's DECtalk PC software were downloaded onto that emulated
board once, by the vendor's own DT_CONF, DT_DRIV and DT_LOAD, and frozen;
picking a firmware in the settings restores one of those images in a few
milliseconds.

Speaking works the way the resident driver worked: characters go through the
slot one at a time, the kernel's letter-to-sound and phoneme modules turn them
into speech parameters, and those parameters are rendered by a model of the
speech processor that is checked sample-for-sample against an interpreter of
its ROM.

DECtalk's start-up message comes from DTSTART.EXE, a separate program that only
sends a sentence.  It is never run, so nothing is spoken until NVDA asks.
"""

import os
import sys
import threading
import time
from collections import OrderedDict, deque
from queue import Empty, Queue

import config
from autoSettingsUtils.driverSetting import (
    BooleanDriverSetting,
    DriverSetting,
    NumericDriverSetting,
)
from autoSettingsUtils.utils import StringParameterInfo
from logHandler import log
from nvwave import WavePlayer
from speech.commands import (
    CharacterModeCommand,
    IndexCommand,
    PitchCommand,
    RateCommand,
    SpeechCommand,
    VolumeCommand,
)
from synthDriverHandler import (
    SynthDriver as _SynthDriverBase,
    VoiceInfo,
    synthDoneSpeaking,
    synthIndexReached,
)

try:
    _
except NameError:
    def _(s):
        return s

sys.path.insert(0, os.path.dirname(__file__))
from _dtpc1 import engine as E      # noqa: E402
from _dtpc1 import voices as VO     # noqa: E402
sys.path.pop(0)

SAMPLE_RATE = E.SAMPLE_RATE

# How much audio to hand the player at a time.  Small enough that a cancel is
# heard at once, large enough not to spend the utterance inside feed().
#
# This is what bounds how long a cancel takes to return.  NVDA's player
# serialises stop() against feed(), and feed() returns only when the device
# has taken the lot, so a cancel arriving while a piece is going over waits
# for that piece.  Eighty milliseconds of audio is as long as anyone should
# have to wait to be interrupted, and the extra calls cost nothing measurable.
FEED_BYTES = 1600

# How much finished audio to keep ready ahead of the player.
#
# Rendering and playing are on separate threads with this much audio between
# them.  NVDA's player blocks in feed() once the device has all it will hold,
# so a driver that renders and feeds on one thread can never be further ahead
# than that, and every pause in rendering -- the board thinking between
# clauses is a tenth of a second and more, and the kernel can hand its
# processor a couple of dozen frames at once -- arrives as a gap in the
# speech.  Half a second covers the longest of those several times over.
#
# It is a ceiling rather than a target: once this much is ready the renderer
# stops, so an emulated 80C186 is not holding the interpreter at the moment
# NVDA wants it.
LOOKAHEAD = 0.5

# How much audio to have in hand before starting to play.
#
# Handing the player the first piece the instant it exists is the lowest
# latency there is, but that piece is one speech frame -- six milliseconds --
# and if the one behind it is a few milliseconds late the player has already
# run dry.  That is the stumble at the start of a word, and it is the thing
# that is heard when speech is being interrupted and restarted several times a
# second.  The board renders at about twice real time, so waiting for this much
# costs about half of it in latency.
#
# Four hundredths is what it takes.  The 1993 and 1994 releases stall for about
# twenty milliseconds a few frames into every utterance, reliably enough to
# name the phrase it happens on, and a smaller cushion than that leaves the
# player dry in the middle of the first word of an announcement.
#
# On Linux, with the card talking to Unicorn's library directly, no release
# was found to need any cushion at all: measured over four phrases three times
# each, every one of the sixteen rendered ahead of the player from the first
# piece, the 1993 and 1994 stall included.  Two hundredths is kept for the
# moments when something else in Linda has the interpreter, and a gap that is
# heard still grows it, as below.
PRIME = 0.02
# The longest anybody waits to hear anything, in seconds of waiting rather
# than seconds of audio.  Building a second of speech takes a second and a half
# on a board running at two thirds of real time, so a ceiling on the cushion is
# not a ceiling on the wait, and the wait is what is noticed.
#
# This was thirty seconds of audio, on the reasoning that a board which cannot
# keep up should render the whole utterance before playing any of it.  That is
# right for a sentence and absurd for a page: reading a paragraph began with
# eight seconds of silence, because the arithmetic asked for a cushion covering
# the whole five minutes of it.  A machine too slow for the text in front of it
# will gap somewhere in the middle whatever is buffered first, short of waiting
# out the whole paragraph, and waiting out the whole paragraph is a hang.
PRIME_WAIT_MAX = 1.0
# The longest utterance the cushion arithmetic is applied to.  Past this the
# cushion is at its ceiling anyway, and multiplying a rough guess at the length
# of a page by a rough guess at the speed stops meaning anything.
EXPECT_MAX = 8.0

# How much faster than real time the board is assumed to render until it has
# been watched doing it.  Slightly pessimistic on purpose: the guess only
# lasts one utterance, and being wrong the other way makes the first thing a
# slow machine says stutter rather than making it a tenth of a second late.
RATE_GUESS = 0.9
# Grown by as much as the silence that was actually heard, plus a little, so
# that one bad utterance is enough to learn from rather than five; and given
# back slowly, because being late is a great deal better than stuttering and a
# machine that stuttered once will stutter again.
PRIME_MARGIN = 0.05
# The board is taken to be this much slower than it was measured to be.
#
# Applied to the speed rather than to the shortfall, because the shortfall is
# nothing at all just above real time and that is exactly where the arithmetic
# most needs a margin: a board rendering at 1.08 times real time is keeping up
# only until something else on the machine wants the processor for a moment.
# It costs nothing on a board comfortably faster than real time, where there is
# still no shortfall after the discount.
PRIME_SAFETY = 1.4
PRIME_DECAY = 0.97
# ...but never wait longer than this for it.  A very short utterance can be
# finished and gone before the cushion is there.
PRIME_WAIT = 0.07

# How many frozen boards to keep, one per set of voice commands.  Each is a
# megabyte or so of card memory, and the point of keeping them is that going
# back to a speaker used earlier costs the seven milliseconds of a restore
# rather than the half second of a rebuild.  Twelve covers the nine speakers
# with room for a few positions of the pitch and inflection sliders.
REST_CACHE = 12
# How long nothing has to be said before the capital-letter voice is built.
CAPITAL_IDLE = 0.3

# What the frozen images already are: DECtalk's own default speaker, with his
# own voice parameters.
DEFAULT_SETUP = (("voice", "[:n%s]" % VO.SPEAKER_CODE[VO.DEFAULT_VOICE]),)

# Setting a speaker up is left until it is actually asked for.  Doing the other
# eight speculatively in the idle moments was tried and taken out again: it
# works -- ten seconds of quiet and every speaker answers at once -- but a bake
# already running when a key is pressed puts a sixth of a second in front of
# the answer, and a screen reader that is occasionally slow to speak is worse
# than one that is slow once when you change voice.


class _Cancelled(Exception):
    """Raised on the synthesis thread when its work is no longer wanted."""


def _clamp(value, lo=0, hi=100):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, value))


def _dectalk_text(text):
    """Make text safe to hand DECtalk as text rather than as commands.

    "[:" opens a command, so a line of source code or a wiki table could
    otherwise reconfigure the voice or swallow itself.  A space between the two
    characters ends that without removing anything the user can hear: NVDA has
    already turned punctuation into words by the time it reaches us.
    """
    return text.replace("[:", "[ :")


class SynthDriver(_SynthDriverBase):
    name = "dtpc1"
    description = _("DECtalk PC")

    supportedCommands = {
        IndexCommand,
        CharacterModeCommand,
        PitchCommand,
        RateCommand,
        VolumeCommand,
    }
    supportedNotifications = {synthIndexReached, synthDoneSpeaking}

    @classmethod
    def check(cls):
        if not os.path.isfile(E.DSP_ROM):
            return False
        return bool(E.firmware_files())

    # ------------------------------------------------------------------ init
    def __init__(self):
        # Every field a setting touches has to exist before the base class
        # runs: SynthDriver inherits AutoSettings, whose __init__ reads the
        # saved configuration and assigns each supported setting, so the
        # setters below run before anything else in this method would.
        self._firmwareFiles = E.firmware_files()
        self._voice = VO.DEFAULT_VOICE
        self._firmware = (VO.DEFAULT_FIRMWARE if VO.DEFAULT_FIRMWARE
                          in self._firmwareFiles
                          else sorted(self._firmwareFiles)[0])
        self._rate = 50
        self._rateBoost = False
        self._pitch = 50
        self._inflection = 50
        self._volume = 100
        self._punct = VO.DEFAULT_PUNCT
        self._saymode = VO.DEFAULT_SAY
        self._numeric = {n[0]: n[4] for n in VO.NUMERIC}
        self._flags = {b[0]: b[2] for b in VO.BOOLEAN}
        self._dv = VO.defaults_for(VO.DEFAULT_VOICE)
        self._generation = 0
        self._genLock = threading.Lock()
        self._engine = None
        self._player = None
        self._playerLock = threading.Lock()
        self._boardState = {}
        self._needReset = False
        self._wantFirmware = None
        # Frozen boards that already have a given set of voice commands, and
        # which of them the engine is currently resting on.
        self._restCache = OrderedDict()
        self._restKey = None
        self._capitalFailed = None
        # How much has to be ready before playing starts, and whether the
        # player was heard to run dry during the utterance just finished.
        # This machine is not the only machine: on an older desktop the board
        # can render more slowly than it speaks, and then no fixed cushion is
        # the right one.  It is measured instead.
        self._prime = PRIME
        self._worstGap = 0.0
        # Seconds of speech the board renders per second of work, and how long
        # the renderer has spent held back rather than working, which does not
        # count against it.
        # Deliberately not _rate: that is the rate setting, a slider from
        # nought to a hundred, and giving this the same name quietly wrote the
        # measured speed into it after every utterance.  The speech went to a
        # crawl, NVDA refused the value for being a float rather than an
        # integer, and the Voice Settings dialog would not open at all.
        self._renderRate = RATE_GUESS
        self._parked = 0.0
        # Seconds of speech per character of text, which is how the length of
        # what is about to be said is guessed before any of it exists.  It
        # moves with the rate setting and with the speaker, so it is learnt
        # rather than assumed.
        self._perChar = 0.06
        self._need = PRIME
        # Finished audio on its way to the player, and how many seconds of it
        # there are.  The condition is re-entrant, so _queueIndex may reach
        # into the queue while holding it.
        self._out = deque()
        self._outCond = threading.Condition()
        self._queued = 0.0

        super().__init__()

        t0 = time.time()
        self._engine = E.Engine()
        self._engine.load(self._firmware, self._firmwareFiles)
        log.debug("DECtalk PC: %s ready in %.3fs"
                  % (self._firmware, time.time() - t0))

        self._player = WavePlayer(
            channels=1, samplesPerSec=SAMPLE_RATE, bitsPerSample=16,
            outputDevice=config.conf["audio"]["outputDevice"])
        self._jobs = Queue()
        self._thread = threading.Thread(
            target=self._run, name="DECtalk PC", daemon=True)
        self._feeder = threading.Thread(
            target=self._play, name="DECtalk PC audio", daemon=True)
        self._thread.start()
        self._feeder.start()

    def terminate(self):
        with self._genLock:
            self._generation += 1
        self._wake()
        self._jobs.put(("quit", None, None, None))
        # Stopped before either thread is waited on: the feeder may be inside
        # feed(), which returns only when the player has room or has been
        # stopped, and NVDA will not finish shutting down until this returns.
        with self._playerLock:
            player = self._player
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass
        self._put(("quit", None, None, None))
        # Two seconds each rather than four: this runs on NVDA's own thread,
        # both threads are daemons and cannot hold the process open, and a
        # screen reader that will not change synthesiser is worse than one
        # that leaves a board running for a moment longer.
        for thread in (self._thread, self._feeder):
            try:
                thread.join(timeout=2)
            except Exception:
                pass
        with self._playerLock:
            player, self._player = self._player, None
        if player is not None:
            try:
                player.close()
            except Exception:
                pass
        self._engine = None
        # The base class saves the settings and lets go of the hook NVDA uses
        # to save them later.  Everything above has already been shut down, so
        # a failure here costs this session's settings and nothing else;
        # letting it out would leave the driver half terminated and NVDA
        # unable to switch away from it.
        try:
            super().terminate()
        except Exception:
            log.debugWarning("DECtalk PC: could not save settings on shutdown",
                             exc_info=True)

    # --------------------------------------------------------------- speech
    def speak(self, speechSequence):
        """Split the sequence into segments, one per index mark.

        Each segment is rendered on its own, so an index is answered when
        exactly that much audio has been handed to the player rather than
        estimated from a characters-per-second figure.  The pieces go to the
        player back to back, so the seams are not audible.
        """
        segments = []               # [text, [indexes], (rate, pitch, volume), spelling]
        pending = []
        spelling = False
        rate, pitch, volume = self._rate, self._pitch, self._volume
        current = []

        def flush():
            # Joined with single spaces rather than run together: one focus
            # change arrives as several separate strings -- "OK", " ",
            # "button" -- and concatenating them hands DECtalk "OKbutton".
            text = " ".join(p.strip() for p in current if p.strip())
            del current[:]
            if not text:
                return False
            segments.append([text, [], (rate, pitch, volume), spelling])
            return True

        for item in speechSequence:
            if isinstance(item, str):
                current.append(item)
            elif isinstance(item, IndexCommand):
                if flush() or segments:
                    segments[-1][1].append(item.index)
                else:
                    pending.append(item.index)
            elif isinstance(item, CharacterModeCommand):
                flush()
                spelling = bool(item.state)
            elif isinstance(item, RateCommand):
                flush()
                rate = self._scaled(self._rate, item)
            elif isinstance(item, PitchCommand):
                flush()
                pitch = self._scaled(self._pitch, item)
            elif isinstance(item, VolumeCommand):
                flush()
                volume = self._scaled(self._volume, item)
            elif isinstance(item, SpeechCommand):
                log.debugWarning("DECtalk PC: unsupported command %r" % (item,))
        flush()

        with self._genLock:
            gen = self._generation
        self._jobs.put(("speak", gen, segments, pending))

    @staticmethod
    def _scaled(base, command):
        """Apply one of NVDA's relative rate/pitch/volume commands."""
        try:
            multiplier = command.multiplier
        except Exception:
            # NVDA works this out as a ratio against the setting's default,
            # which it fetches from whichever synthesiser is current.  It can
            # divide by zero, and during a change of synthesiser there may be
            # no current one to ask.  This runs on NVDA's own thread inside
            # speak(), so letting either out would stop speech altogether for
            # the sake of one capital letter at the wrong pitch.
            return base
        return _clamp(round(base * multiplier))

    def cancel(self):
        with self._genLock:
            self._generation += 1
            # The board is put back by whichever thread next has work to do:
            # it owns the emulator, and a cancel arrives on NVDA's own thread.
            self._needReset = True
        # Whatever is already rendered belongs to the utterance being dropped.
        # It is not thrown away here -- the audio thread skips past it in a few
        # microseconds, and the end marker behind it is what tells NVDA this
        # utterance is over.
        self._wake()
        with self._playerLock:
            player = self._player
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass

    def pause(self, switch):
        with self._playerLock:
            player = self._player
        if player is None:
            return
        try:
            player.pause(switch)
        except Exception:
            log.error("DECtalk PC: pausing failed", exc_info=True)

    # -------------------------------------------------------------- the work
    # Said to nobody when the synthesiser starts.  Long enough to be measured
    # (the speed is only believed over four tenths of a second of speech),
    # short enough to be over in a moment.
    WARM_UP_TEXT = "Testing the board, one, two, three." + E.VT

    def _warmUp(self):
        """Get ready for the first thing there is to say, before it is said.

        Three things are otherwise paid for in front of the first utterance:
        setting up the saved speaker if it is not Paul (half a second of the
        board rebuilding its voice block), Unicorn translating the kernel's
        code for the first time (ten times slower than every run after it),
        and the cushion arithmetic assuming a board slower than real time
        until it has watched this one speak.  All three are done here, to a
        phrase nobody hears.  Anything arriving to be said stops it at once:
        the speaker setup it may have finished is kept, and the board is put
        back before the next utterance as after any cancel.
        """
        engine = self._engine
        if engine is None:
            return
        abort = lambda: not self._jobs.empty()     # noqa: E731
        try:
            self._ready()
            if abort():
                return
            t0 = time.time()
            made = 0
            try:
                for piece in engine.speak(self.WARM_UP_TEXT, abort=abort):
                    made += len(piece)
            finally:
                # Whatever happened, the board has been spoken through, so it
                # is put back -- now if nothing is waiting, else in front of
                # the next utterance the way a cancel is.
                if abort():
                    self._needReset = True
                else:
                    engine.reset()
            busy = time.time() - t0
            seconds = made / 2.0 / SAMPLE_RATE
            if not abort() and seconds > 0.4 and busy > 0.05:
                self._renderRate = seconds / busy
                log.debug("DECtalk PC: warmed up, rendering at %.2f times "
                          "real time" % self._renderRate)
        except Exception:
            log.error("DECtalk PC: warm-up failed", exc_info=True)
            self._needReset = True

    def _run(self):
        self._warmUp()
        while True:
            try:
                # A wait with no deadline unless the board is waiting to
                # be put back, in which case there is work to do if nothing
                # else arrives in the next twenty milliseconds.
                if self._needReset:
                    wait = 0.02
                elif self._capitalKey()[0] is not None:
                    wait = CAPITAL_IDLE
                else:
                    wait = None
                kind, gen, segments, pending = self._jobs.get(timeout=wait)
            except Empty:
                if self._needReset:
                    self._settle()
                else:
                    self._prepareCapital()
                continue
            except Exception:
                return
            if kind == "quit":
                return
            try:
                self._render(gen, segments, pending)
            except _Cancelled:
                pass
            except Exception:
                log.error("DECtalk PC: synthesis failed", exc_info=True)
            finally:
                # Behind the audio, not in front of it: NVDA is told the
                # utterance is finished when the last of it has been played,
                # not when the last of it has been rendered.
                self._put(("end", gen, None, None))

    def _capitalKey(self):
        """(cache key, setup) for the pitch NVDA will ask for on a capital
        letter, when that board has not been built yet; else (None, None).

        NVDA raises a capital by PitchCommand(offset=capPitchChange), and the
        multiplier that comes to speak() works out to exactly the setting
        plus that offset, so the pitch it will want is known in advance.
        """
        engine = self._engine
        if engine is None or self._wantFirmware:
            return None, None
        try:
            cap = int(config.conf["speech"][self.name]["capPitchChange"])
        except Exception:
            return None, None
        pitch = _clamp(self._pitch + cap)
        if cap == 0 or pitch == self._pitch:
            return None, None
        setup = self._voiceSetup(pitch)
        key = (engine.firmware, setup)
        if key in self._restCache or key == self._capitalFailed:
            return None, None
        return key, setup

    def _prepareCapital(self):
        """Build the capital-letter board while nothing is being said.

        Leaving it to the first capital letter put two thirds of a second in
        front of that letter.  This was once thought too risky to do ahead of
        time, because a bake could not be stopped and a key pressed during it
        waited for the whole of it; it now gives way within about ten
        milliseconds of anything arriving, and puts the board back as it was.
        """
        key, setup = self._capitalKey()
        if key is None:
            return
        try:
            state = self._engine.bake("".join(c for _k, c in setup),
                                      abort=lambda: not self._jobs.empty())
        except Exception:
            log.error("DECtalk PC: could not build the capital-letter voice",
                      exc_info=True)
            self._capitalFailed = key
            state = None
        # bake() puts the board back on its resting image, so whatever was
        # sent since then is gone; the next utterance is told so.
        rest = self._restKey[1] if self._restKey else DEFAULT_SETUP
        self._boardState = self._restedState(rest)
        self._needReset = False
        if state is not None:
            self._remember(key, state)
            log.debug("DECtalk PC: capital-letter voice ready")

    def _stale(self, gen):
        with self._genLock:
            return gen != self._generation

    def _settle(self):
        """Put a cancelled board back while nothing is waiting on it.

        Restoring the frozen image costs five to fifteen milliseconds.  Done
        in front of the next utterance that is five to fifteen milliseconds
        between the key press and the speech, and a cancel is nearly always
        followed by something else to say -- moving the mouse across a window
        is a cancel and a new announcement several times a second.  Done here
        it costs nothing anyone can hear.
        """
        try:
            self._ready()
        except Exception:
            log.error("DECtalk PC: could not put the board back", exc_info=True)

    def _remember(self, key, state):
        if state is None:
            return
        self._restCache[key] = state
        while len(self._restCache) > REST_CACHE:
            self._restCache.popitem(last=False)

    def _voiceSetup(self, pitch=None):
        """The commands that define the voice, which is all the costly ones.

        `pitch` is the pitch slider position to build for, when it is not the
        setting's -- a capital letter, which NVDA raises by a PitchCommand.
        Average pitch is a voice parameter like any other: sent in front of
        the text, it had the board rebuild its voice block for every capital
        letter and again for the small letter after it, better than half a
        second each.  Frozen like the speaker, a pitch costs that once and a
        restore after that.

        The speaker and any `[:dv]` parameter that is not where this speaker
        leaves it.  Naming a speaker puts every one of its parameters back, so
        a parameter that already matches its speaker's own value need not be
        sent at all.
        """
        pairs = [("voice", "[:n%s]" % VO.SPEAKER_CODE.get(self._voice, "p"))]
        base = VO.defaults_for(self._voice)
        dv = dict(self._dv)
        dv["dvAveragePitch"] = self._slide(
            "dvAveragePitch", self._pitch if pitch is None else pitch)
        dv["dvPitchRange"] = self._slide("dvPitchRange", self._inflection)
        for sid in VO.DV_IDS:
            value = VO.clamp(sid, dv.get(sid, base.get(sid, 0)))
            if value != base.get(sid):
                pairs.append((sid, "[:dv %s %d]" % (VO.DV_CODE[sid], value)))
        return tuple(pairs)

    def _ready(self, pitch=None, abort=None):
        """Get the board on to the right frozen image before speaking.

        The voice lives in the frozen image rather than in front of every
        utterance, because the board spends better than half a second
        rebuilding its voice block whenever it is named -- and it does that
        when it next speaks, not when it reads the command, which is why the
        image has to be frozen after a word and not after the command alone.

        Changing speaker therefore costs that once.  Coming back to a speaker
        used earlier costs a restore, and speaking in the speaker already set
        costs nothing at all, which is what it costs Paul and used to cost
        only Paul.
        """
        engine = self._engine
        if engine is None:
            return
        if self._wantFirmware and self._wantFirmware != engine.firmware:
            engine.load(self._wantFirmware, self._firmwareFiles)
            self._wantFirmware = None
            # The frozen boards are not thrown away: they are already kept per
            # release, so going back to a release used earlier finds its
            # speakers still set up.
            self._restKey = None
            self._needReset = False
            self._boardState = self._restedState()
        setup = self._voiceSetup(pitch)
        key = (engine.firmware, setup)
        if key != self._restKey:
            state = self._restCache.get(key)
            if state is None and setup == DEFAULT_SETUP:
                # The image every release was frozen as: DT_LOAD leaves the
                # board on Paul with his own parameters, so asking for exactly
                # that is asking for the board as it already is, and there is
                # nothing to build.
                state = engine.base_state()
            if state is None:
                state = engine.bake("".join(c for _k, c in setup),
                                    abort=abort)
                if state is None:
                    # Abandoned for something newer; the board is as it was.
                    raise _Cancelled
                self._remember(key, state)
            engine.rest_at(state)
            self._restKey = key
            self._needReset = False
            self._boardState = self._restedState(setup)
        elif self._needReset:
            # Something was cancelled part way through.  The board goes back
            # to the frozen image, which is a set of settings that are known,
            # so the next utterance only has to send what actually differs.
            engine.reset()
            self._needReset = False
            self._boardState = self._restedState(setup)

    def _render(self, gen, segments, pending):
        engine = self._engine
        if engine is None:
            return
        abort = lambda: self._stale(gen)     # noqa: E731
        self._ready(segments[0][2][1] if segments else None, abort)
        if self._stale(gen):
            raise _Cancelled
        for index in pending:
            self._queueIndex(gen, index)
        for text, indexes, params, spelling in segments:
            if self._stale(gen):
                raise _Cancelled
            # The pitch a PitchCommand asked for is a frozen board of its own.
            self._ready(params[1], abort)
            self._render_one(gen, text, params, spelling)
            for index in indexes:
                self._queueIndex(gen, index)

    def _render_one(self, gen, text, params, spelling):
        engine = self._engine
        rate, pitch, volume = params
        prefix = self._prefix(rate, pitch, spelling)
        # A vertical tab is DECtalk's "speak what you have"; DTSTART.EXE uses
        # the same character.
        payload = prefix + _dectalk_text(text) + "\x0b"
        # How much has to be ready before this one starts playing.  A board
        # that renders more slowly than it speaks falls behind by the
        # difference for every second of it, so the cushion has to cover that
        # difference across the whole utterance; a board that renders faster
        # needs only enough to cross the stall the kernel takes a few frames
        # in.  Guessing the length from the text is rough, but it is the
        # difference between a quarter of a second of latency on an
        # announcement and four seconds of it.
        self._put(("expect", gen, len(text) * self._perChar, None))
        scale = volume / 100.0
        started = None
        parked = 0.0
        made = 0
        for chunk in engine.speak(payload, abort=lambda: self._stale(gen)):
            if self._stale(gen):
                raise _Cancelled
            if started is None:
                # Timed from the first sample, not from the beginning.  Before
                # the board says anything it has to put the text through its
                # dictionary and its letter-to-sound rules, and that happens
                # before anyone is listening; counting it as slow rendering
                # made a board running at three times real time read as nine
                # tenths of it, and the paragraph after that waited seconds
                # before it started.
                started = time.time()
                parked = self._parked
            made += len(chunk)
            self._put(["audio", gen, _scale(chunk, scale), []])
            self._park(gen)
        if started is None:
            return
        # How fast this machine is once the speech is flowing, over the time
        # the board was working rather than waiting for the player to catch
        # up.  That is the number the cushion arithmetic wants: what happens
        # after playing has started.
        busy = (time.time() - started) - (self._parked - parked)
        seconds = made / 2.0 / SAMPLE_RATE
        if seconds > 0.4 and busy > 0.05:
            # Bad news is believed at once and good news slowly.  Being wrong
            # about a machine being fast costs a stutter; being wrong about it
            # being slow costs a little latency, and one of those two is much
            # worse than the other.
            rate = seconds / busy
            self._renderRate = (rate if rate < self._renderRate
                                else 0.8 * self._renderRate + 0.2 * rate)
        if len(text) > 8 and seconds > 0.4:
            self._perChar = 0.8 * self._perChar + 0.2 * (seconds / len(text))

    # What the board already has when a firmware image is restored: DECtalk's
    # own defaults, straight out of COMMAND.TXT.  Starting from these rather
    # than from "unknown" is what keeps an utterance from carrying forty
    # commands it does not need, since a cancel puts the board back here.
    def _restedState(self, setup=None):
        rested = {
            "voice": "[:np]",
            "rate": "[:rate %d]" % VO.RATE_DEFAULT,
            "punct": "[:punct %s]" % VO.DEFAULT_PUNCT,
            "say": "[:say %s]" % VO.DEFAULT_SAY,
            "spell": "[:mode spell off]",
        }
        for sid, label, lo, hi, default, template in VO.NUMERIC:
            rested[sid] = template % default
        for bid, label, default, on, off in VO.BOOLEAN:
            rested[bid] = on if default else off
        # Whatever was frozen into the image on top of those.
        for key, command in (setup or ()):
            rested[key] = command
        return rested

    def _prefix(self, rate, pitch, spelling):
        """Only the commands whose value the board does not already have.

        Every character costs a slot transaction and a slice of 186 time, so
        an unchanged setting is not re-sent.
        """
        want = OrderedDict()
        want["voice"] = "[:n%s]" % VO.SPEAKER_CODE.get(self._voice, "p")
        want["rate"] = "[:rate %d]" % self._wpm(rate)
        want["punct"] = "[:punct %s]" % self._punct
        want["say"] = "[:say %s]" % self._saymode
        want["spell"] = "[:mode spell %s]" % ("on" if spelling else "off")
        for sid, label, lo, hi, default, template in VO.NUMERIC:
            want[sid] = template % self._numeric[sid]
        for bid, label, default, on, off in VO.BOOLEAN:
            want[bid] = on if self._flags[bid] else off
        # Average pitch and pitch range are [:dv] parameters in their own
        # right, and they are also what NVDA's Pitch and Inflection sliders
        # move.  The slider scales whatever the parameter is set to rather
        # than replacing it, so both controls keep working and the [:dv] one
        # decides where the middle of the slider sits.
        base = VO.defaults_for(self._voice)
        dv = dict(self._dv)
        dv["dvAveragePitch"] = self._slide("dvAveragePitch", pitch)
        dv["dvPitchRange"] = self._slide("dvPitchRange", self._inflection)
        for sid in VO.DV_IDS:
            value = VO.clamp(sid, dv.get(sid, base.get(sid, 0)))
            if value != base.get(sid) or sid in self._boardState:
                want[sid] = "[:dv %s %d]" % (VO.DV_CODE[sid], value)
        parts = []
        for key, command in want.items():
            if self._boardState.get(key) != command:
                parts.append(command)
                self._boardState[key] = command
        return "".join(parts)

    def _wpm(self, rate):
        """0 to 100 over DECtalk's words per minute, with 50 at its default."""
        top = VO.RATE_BOOST_MAX if self._rateBoost else VO.RATE_MAX
        r = _clamp(rate)
        if r >= 50:
            return int(round(VO.RATE_DEFAULT
                             + (top - VO.RATE_DEFAULT) * (r - 50) / 50.0))
        return int(round(VO.RATE_MIN
                         + (VO.RATE_DEFAULT - VO.RATE_MIN) * r / 50.0))

    def _slide(self, sid, position):
        """Move a [:dv] parameter with a 0-100 slider, 50 leaving it alone."""
        _id, _code, _label, lo, hi = VO.DV_BY_ID[sid]
        centre = VO.clamp(sid, self._dv.get(sid, VO.defaults_for(
            self._voice).get(sid, lo)))
        p = _clamp(position)
        if p >= 50:
            return int(round(centre + (hi - centre) * (p - 50) / 50.0))
        return int(round(lo + (centre - lo) * p / 50.0))

    # --------------------------------------------------------------- output
    def _put(self, item):
        with self._outCond:
            if item[0] == "audio":
                self._queued += len(item[2]) / 2.0 / SAMPLE_RATE
            self._out.append(item)
            self._outCond.notify_all()

    def _wake(self):
        with self._outCond:
            self._outCond.notify_all()

    def _park(self, gen):
        """Hold the emulator back once the player has enough to be going on.

        Without this the board would render a sentence four times faster than
        it is spoken and spend that time holding the interpreter, which is
        felt as the whole screen reader answering late.
        """
        # A machine that needs a big cushion needs to be allowed to build
        # one, so the ceiling is never lower than twice what is being waited
        # for before playing starts.
        limit = max(LOOKAHEAD, 2.0 * self._need)
        with self._outCond:
            while self._queued > limit and not self._stale(gen):
                held = time.time()
                self._outCond.wait(0.1)
                self._parked += time.time() - held

    def _queueIndex(self, gen, index):
        """Report an index when the audio in front of it has been played.

        Attached to the last piece of audio still waiting, so NVDA hears about
        it at the point in the speech it marks rather than half a second early,
        which is what say-all uses to follow along.
        """
        with self._outCond:
            if self._out and self._out[-1][0] == "audio":
                self._out[-1][3].append(index)
                return
        self._put(("index", gen, index, None))

    def _play(self):
        """Hand rendered audio to the player, a cushion behind the renderer."""
        playing = False
        started = 0.0
        fed = 0.0
        while True:
            item = self._take(playing)
            kind, gen = item[0], item[1]
            if kind == "quit":
                return
            try:
                if kind == "audio":
                    if not self._stale(gen):
                        now = time.time()
                        if not playing:
                            started, fed = now, 0.0
                        else:
                            # Everything handed over has already been played
                            # and this is only arriving now, so that much
                            # silence was heard in the middle of the speech.
                            gap = (now - started) - fed
                            if gap > self._worstGap:
                                self._worstGap = gap
                        fed += len(item[2]) / 2.0 / SAMPLE_RATE
                        self._feed(item[2], item[3], gen)
                        playing = True
                elif kind == "expect":
                    safe = self._renderRate / PRIME_SAFETY
                    short = max(0.0, 1.0 - safe) * min(item[2], EXPECT_MAX)
                    # The margin is for a board that falls behind.  Added to
                    # a shortfall of nothing it made every key press wait for
                    # five hundredths of audio on a board well ahead of real
                    # time, twice the cushion it was measured to need.
                    self._need = min(
                        PRIME_WAIT_MAX * max(self._renderRate, 0.2),
                        max(self._prime,
                            short + PRIME_MARGIN if short > 0.0 else 0.0))
                elif kind == "index":
                    if not self._stale(gen):
                        self._notifyIndex(item[2])
                else:
                    self._settleCushion()
                    self._notifyDone(stale=self._stale(gen))
                    playing = False
            except Exception:
                log.error("DECtalk PC: playing failed", exc_info=True)
                playing = False

    def _settleCushion(self):
        """Take the last utterance as evidence about this machine."""
        was = self._prime
        if self._worstGap > 0.0:
            self._prime = min(self._prime + self._worstGap + PRIME_MARGIN,
                              PRIME_WAIT_MAX * max(self._renderRate, 0.2))
        else:
            self._prime = max(PRIME, self._prime * PRIME_DECAY)
        self._worstGap = 0.0
        if abs(self._prime - was) > 0.02:
            log.debug("DECtalk PC: rendering at %.2f times real time, "
                      "cushion now %.0f ms"
                      % (self._renderRate, 1000 * self._prime))

    def _take(self, playing):
        """The next thing to do, once there is enough behind it to start on."""
        deadline = None
        with self._outCond:
            while True:
                if not self._out:
                    deadline = None
                    self._outCond.wait()
                    continue
                if playing or self._out[0][0] != "audio":
                    break
                if self._queued >= self._need:
                    break
                if any(item[0] == "end" for item in self._out):
                    # The whole utterance is already rendered and waiting.
                    # Nothing is going to arrive behind it, so there is
                    # nothing to build a cushion against.
                    break
                now = time.time()
                if deadline is None:
                    # Scaled with the cushion, so that growing the cushion on
                    # a slow machine is not immediately undone by the wait
                    # running out before it is reached.
                    deadline = now + max(PRIME_WAIT, 3.0 * self._need)
                elif now >= deadline:
                    break
                self._outCond.wait(0.004)
            item = self._out.popleft()
            if item[0] == "audio":
                self._queued -= len(item[2]) / 2.0 / SAMPLE_RATE
            self._outCond.notify_all()
            return item

    def _feed(self, data, indexes, gen):
        with self._playerLock:
            player = self._player
        if player is None:
            return
        fire = self._indexFirer(gen, indexes) if indexes else None
        if not data:
            if fire is not None:
                fire()
            return
        end = len(data) - FEED_BYTES
        for i in range(0, len(data), FEED_BYTES):
            player.feed(data[i:i + FEED_BYTES],
                        onDone=fire if i >= end else None)

    def _indexFirer(self, gen, indexes):
        values = list(indexes)

        def fire():
            if self._stale(gen):
                return
            for index in values:
                self._notifyIndex(index)
        return fire

    def _notifyIndex(self, index):
        try:
            synthIndexReached.notify(synth=self, index=index)
        except Exception:
            log.error("DECtalk PC: an index handler raised", exc_info=True)

    def _notifyDone(self, stale=False):
        try:
            with self._playerLock:
                player = self._player
            # Nothing to wait for after a cancel: the player was stopped when
            # the cancel arrived, and what it was playing is gone.
            if player is not None and not stale:
                player.idle()
        except Exception:
            pass
        try:
            synthDoneSpeaking.notify(synth=self)
        except Exception:
            log.error("DECtalk PC: a done-speaking handler raised",
                      exc_info=True)

    # -------------------------------------------------------------- settings
    def _get_supportedSettings(self):
        # availableInSettingsRing has to be passed explicitly on every one of
        # these.  It does not default to True and it is not inherited, and
        # leaving it off still shows the setting in the Voice Settings dialog
        # and still round-trips it through the configuration -- it is only
        # missing from NVDA+control+arrow, which is how anyone actually
        # changes rate and pitch while working.
        settings = [
            SynthDriver.VoiceSetting(),
            DriverSetting("firmware", _("&Firmware"),
                          availableInSettingsRing=True,
                          defaultVal=self._firmware,
                          displayName=_("Firmware")),
            NumericDriverSetting("rate", _("&Rate"),
                                 availableInSettingsRing=True, minStep=1,
                                 normalStep=5, largeStep=10),
            BooleanDriverSetting("rateBoost", _("Rate boos&t"),
                                 availableInSettingsRing=True,
                                 displayName=_("Rate boost")),
            NumericDriverSetting("pitch", _("&Pitch"),
                                 availableInSettingsRing=True, minStep=1,
                                 normalStep=5, largeStep=10),
            NumericDriverSetting("inflection", _("&Inflection"),
                                 availableInSettingsRing=True, minStep=1,
                                 normalStep=5, largeStep=10),
            NumericDriverSetting("volume", _("V&olume"),
                                 availableInSettingsRing=True, minStep=1,
                                 normalStep=5, largeStep=10),
            DriverSetting("punct", _("P&unctuation"),
                          availableInSettingsRing=True,
                          defaultVal=VO.DEFAULT_PUNCT,
                          displayName=_("Punctuation")),
            DriverSetting("saymode", _("&Say mode"),
                          availableInSettingsRing=True,
                          defaultVal=VO.DEFAULT_SAY,
                          displayName=_("Say mode")),
        ]
        for sid, label, lo, hi, default, template in VO.NUMERIC:
            span = hi - lo
            settings.append(NumericDriverSetting(
                sid, _(label), availableInSettingsRing=False,
                defaultVal=default, minVal=lo, maxVal=hi, minStep=1,
                normalStep=max(1, span // 40), largeStep=max(1, span // 10),
                displayName=_(label)))
        for bid, label, default, on, off in VO.BOOLEAN:
            settings.append(BooleanDriverSetting(
                bid, _(label), availableInSettingsRing=False,
                defaultVal=default, displayName=_(label)))
        for sid, code, label, lo, hi in VO.DV_PARAMS:
            span = hi - lo
            settings.append(NumericDriverSetting(
                sid, _(label),
                # Kept out of the settings ring on purpose.  Thirty-one more
                # stops on NVDA+control+arrow would put rate and pitch, the
                # two anyone changes while working, most of a minute apart.
                # They are all in the Voice Settings dialog.
                availableInSettingsRing=False,
                defaultVal=VO.DV_DEFAULTS[VO.DEFAULT_VOICE][code],
                minVal=lo, maxVal=hi, minStep=1,
                normalStep=max(1, span // 40), largeStep=max(1, span // 10),
                displayName=_(label)))
        return tuple(settings)

    def _getAvailableVoices(self):
        voices = OrderedDict()
        for name, label, code in VO.SPEAKERS:
            voices[name] = VoiceInfo(name, label, "en")
        return voices

    def _get_availableFirmwares(self):
        out = OrderedDict()
        for key, label in VO.FIRMWARE:
            if key in self._firmwareFiles:
                out[key] = StringParameterInfo(key, _(label))
        return out

    def _get_availablePuncts(self):
        return OrderedDict(
            (key, StringParameterInfo(key, _(label))) for key, label in VO.PUNCT)

    def _get_availableSaymodes(self):
        return OrderedDict(
            (key, StringParameterInfo(key, _(label))) for key, label in VO.SAY)

    def _get_voice(self):
        return self._voice

    def _set_voice(self, value):
        if value not in VO.SPEAKER_CODE:
            value = VO.DEFAULT_VOICE
        self._voice = value
        # Move every parameter to where this speaker actually has it, so the
        # dialog describes the voice being heard.  Anything the user saved is
        # applied over the top afterwards: NVDA assigns the settings in the
        # order supportedSettings lists them, and the voice comes first.
        self._dv = VO.defaults_for(value)
        # Nothing to forget here.  A speaker change makes the board rest on a
        # different frozen image, and the thread that owns the emulator
        # notices that and re-reads what that image already has.

    def _get_firmware(self):
        return self._firmware

    def _set_firmware(self, value):
        if value not in self._firmwareFiles:
            return
        self._firmware = value
        self._wantFirmware = value

    def _get_punct(self):
        return self._punct

    def _set_punct(self, value):
        if value in VO.PUNCT_LABEL:
            self._punct = value

    def _get_saymode(self):
        return self._saymode

    def _set_saymode(self, value):
        if value in VO.SAY_LABEL:
            self._saymode = value

    def _get_rate(self):
        return self._rate

    def _set_rate(self, value):
        self._rate = _clamp(value)

    def _get_rateBoost(self):
        return self._rateBoost

    def _set_rateBoost(self, value):
        self._rateBoost = bool(value)

    def _get_pitch(self):
        return self._pitch

    def _set_pitch(self, value):
        self._pitch = _clamp(value)

    def _get_inflection(self):
        return self._inflection

    def _set_inflection(self, value):
        self._inflection = _clamp(value)

    def _get_volume(self):
        return self._volume

    def _set_volume(self, value):
        self._volume = _clamp(value)

    # The [:dv] parameters and the other numeric and boolean commands get one
    # accessor pair each.  They are made here rather than written out because
    # NVDA builds its properties from a metaclass when the class is created,
    # so they have to exist in the class body -- and fifty identical pairs of
    # four lines would hide the driver in its own boilerplate.
    def _dvGetter(sid):
        def getter(self):
            return self._dv.get(sid, VO.DV_DEFAULTS[VO.DEFAULT_VOICE][
                VO.DV_CODE[sid]])
        return getter

    def _dvSetter(sid):
        def setter(self, value):
            self._dv[sid] = VO.clamp(sid, value)
        return setter

    def _numGetter(sid):
        def getter(self):
            return self._numeric[sid]
        return getter

    def _numSetter(sid):
        def setter(self, value):
            _i, _l, lo, hi, _d, _t = VO.NUMERIC_BY_ID[sid]
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = lo
            self._numeric[sid] = max(lo, min(hi, value))
        return setter

    def _flagGetter(bid):
        def getter(self):
            return self._flags[bid]
        return getter

    def _flagSetter(bid):
        def setter(self, value):
            self._flags[bid] = bool(value)
        return setter

    for _sid in VO.DV_IDS:
        vars()["_get_" + _sid] = _dvGetter(_sid)
        vars()["_set_" + _sid] = _dvSetter(_sid)
    for _n in VO.NUMERIC:
        vars()["_get_" + _n[0]] = _numGetter(_n[0])
        vars()["_set_" + _n[0]] = _numSetter(_n[0])
    for _bl in VO.BOOLEAN:
        vars()["_get_" + _bl[0]] = _flagGetter(_bl[0])
        vars()["_set_" + _bl[0]] = _flagSetter(_bl[0])
    del _sid, _n, _bl, _dvGetter, _dvSetter, _numGetter, _numSetter
    del _flagGetter, _flagSetter


def _scale(data, factor):
    """Apply the volume slider.

    The module's own [:volume] command drives a gain after the converter, so it
    does not appear in the samples the speech processor produces; the slider
    has to be applied here or it would do nothing at all.
    """
    if factor >= 0.999:
        return data
    import array
    a = array.array("h")
    a.frombytes(data)
    for i in range(len(a)):
        a[i] = int(a[i] * factor)
    return a.tobytes()
