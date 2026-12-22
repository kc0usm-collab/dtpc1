# -*- coding: utf-8 -*-
"""The speakers, the firmware releases, and every knob DECtalk PC exposes.

Everything here is driven through the module's own square-bracket commands, so
the board is doing the work and nothing is being second-guessed on this side.
The command set is the one in DIGITAL's COMMAND.TXT for V4.2; the parameter
mnemonics and their ranges are DECtalk's published [:dv] set.
"""

# ------------------------------------------------------------------ speakers
SPEAKERS = (
    ("paul", "Paul", "p"),
    ("betty", "Betty", "b"),
    ("harry", "Harry", "h"),
    ("frank", "Frank", "f"),
    ("dennis", "Dennis", "d"),
    ("kit", "Kit", "k"),
    ("ursula", "Ursula", "u"),
    ("rita", "Rita", "r"),
    ("wendy", "Wendy", "w"),
)
SPEAKER_CODE = {name: code for name, label, code in SPEAKERS}
DEFAULT_VOICE = "paul"

# ----------------------------------------------------------------- firmware
# Every release in the DECtalk PC software kit, oldest first.
FIRMWARE = (
    ("40", "4.0 (November 1992)"),
    ("41", "4.1 (January 1993)"),
    ("41c", "4.1C (March 1993)"),
    ("42b", "4.2B (January 1995)"),
    ("42bb", "4.2BB (October 1995)"),
    ("42c", "4.2C (September 1996)"),
    ("42cd", "4.2CD (November 1996)"),
    ("45_US", "4.5 US English"),
    ("45_NWS_US", "4.5 US English, news dictionary"),
    ("46_us", "4.6 US English"),
    ("46_nws_us", "4.6 US English, news dictionary"),
    ("46_uk", "4.6 British English"),
    ("46_sp", "4.6 Spanish"),
    ("46_la", "4.6 Latin American Spanish"),
    ("46_nws_la", "4.6 Latin American Spanish, news dictionary"),
    ("46_gr", "4.6 German"),
)
FIRMWARE_LABEL = dict(FIRMWARE)
DEFAULT_FIRMWARE = "42c"

# --------------------------------------------------------------------- rate
# [:rate] takes 75 to 650 words per minute and starts at 180.  The slider
# stops at 450 unless the boost is on, so that an ordinary step is a small one.
RATE_MIN, RATE_MAX, RATE_BOOST_MAX, RATE_DEFAULT = 75, 450, 650, 180

# ------------------------------------------------------- [:dv] voice params
# id, DECtalk mnemonic, label, low, high.
DV_PARAMS = (
    ("dvSex", "sx", "Sex", 0, 1),
    ("dvHeadSize", "hs", "Head size", 65, 145),
    ("dvAveragePitch", "ap", "Average pitch", 50, 350),
    ("dvPitchRange", "pr", "Pitch range", 0, 250),
    ("dvAssertiveness", "as", "Assertiveness", 0, 100),
    ("dvQuickness", "qu", "Quickness", 0, 100),
    ("dvSmoothness", "sm", "Smoothness", 0, 100),
    ("dvRichness", "ri", "Richness", 0, 100),
    ("dvBreathiness", "br", "Breathiness", 0, 72),
    ("dvLaxBreathiness", "lx", "Lax breathiness", 0, 100),
    ("dvLaryngealization", "la", "Laryngealization", 0, 100),
    ("dvBaselineFall", "bf", "Baseline fall", 0, 40),
    ("dvHatRise", "hr", "Hat rise", 0, 100),
    ("dvStressRise", "sr", "Stress rise", 0, 100),
    ("dvFourthFormant", "f4", "Fourth formant", 1000, 6000),
    ("dvFourthBandwidth", "b4", "Fourth formant bandwidth", 50, 6000),
    ("dvFifthFormant", "f5", "Fifth formant", 1000, 6000),
    ("dvFifthBandwidth", "b5", "Fifth formant bandwidth", 50, 6000),
    ("dvGainVoicing", "gv", "Gain of voicing", 0, 86),
    ("dvGainAspiration", "gh", "Gain of aspiration", 0, 86),
    ("dvGainFrication", "gf", "Gain of frication", 0, 86),
    ("dvGainNasal", "gn", "Gain of nasalization", 0, 86),
    ("dvGain1", "g1", "Gain of first formant", 0, 86),
    ("dvGain2", "g2", "Gain of second formant", 0, 86),
    ("dvGain3", "g3", "Gain of third formant", 0, 86),
    ("dvGain4", "g4", "Gain of fourth formant", 0, 86),
    ("dvGain5", "g5", "Gain of fifth formant", 0, 86),
    ("dvF7", "f7", "Voice parameter f7", 1000, 6000),
    ("dvF8", "f8", "Voice parameter f8", 1000, 6000),
    ("dvFt", "ft", "Voice parameter ft", 0, 100),
    ("dvNf", "nf", "Voice parameter nf", 0, 100),
)
DV_BY_ID = {p[0]: p for p in DV_PARAMS}
DV_IDS = tuple(p[0] for p in DV_PARAMS)
DV_CODE = {p[0]: p[1] for p in DV_PARAMS}

# Where each speaker starts, so the sliders describe the voice being heard.
# Only a value the user has moved is ever sent to the board; the rest are left
# to the module's own definition of the speaker, which is the authority.
DV_DEFAULTS = {
    "paul": {"sx": 1, "sm": 3, "as": 100, "ap": 122, "pr": 100, "br": 0, "ri": 70, "nf": 0, "la": 0, "hs": 100, "f4": 3300, "b4": 260, "f5": 3650, "b5": 330, "f7": 3350, "f8": 3850, "gf": 70, "gh": 70, "gv": 65, "gn": 74, "g1": 68, "g2": 60, "g3": 48, "g4": 64, "g5": 86, "ft": 75, "bf": 18, "lx": 0, "qu": 40, "hr": 18, "sr": 32},
    "betty": {"sx": 0, "sm": 4, "as": 35, "ap": 208, "pr": 240, "br": 0, "ri": 40, "nf": 0, "la": 0, "hs": 100, "f4": 4450, "b4": 260, "f5": 6000, "b5": 6000, "f7": 4100, "f8": 6000, "gf": 72, "gh": 70, "gv": 65, "gn": 72, "g1": 69, "g2": 65, "g3": 50, "g4": 56, "g5": 81, "ft": 75, "bf": 0, "lx": 80, "qu": 55, "hr": 14, "sr": 20},
    "harry": {"sx": 1, "sm": 12, "as": 100, "ap": 89, "pr": 80, "br": 0, "ri": 86, "nf": 10, "la": 0, "hs": 115, "f4": 3300, "b4": 200, "f5": 3850, "b5": 240, "f7": 3200, "f8": 4000, "gf": 70, "gh": 70, "gv": 65, "gn": 73, "g1": 71, "g2": 60, "g3": 52, "g4": 62, "g5": 81, "ft": 60, "bf": 9, "lx": 0, "qu": 10, "hr": 20, "sr": 30},
    "frank": {"sx": 1, "sm": 46, "as": 65, "ap": 155, "pr": 90, "br": 50, "ri": 40, "nf": 0, "la": 5, "hs": 90, "f4": 3650, "b4": 280, "f5": 4200, "b5": 300, "f7": 3500, "f8": 4050, "gf": 68, "gh": 68, "gv": 63, "gn": 75, "g1": 63, "g2": 58, "g3": 56, "g4": 66, "g5": 86, "ft": 100, "bf": 9, "lx": 50, "qu": 0, "hr": 20, "sr": 22},
    "dennis": {"sx": 1, "sm": 100, "as": 100, "ap": 110, "pr": 135, "br": 38, "ri": 0, "nf": 10, "la": 0, "hs": 105, "f4": 3200, "b4": 240, "f5": 3600, "b5": 280, "f7": 4100, "f8": 6000, "gf": 68, "gh": 68, "gv": 63, "gn": 76, "g1": 75, "g2": 60, "g3": 52, "g4": 61, "g5": 84, "ft": 100, "bf": 9, "lx": 70, "qu": 50, "hr": 20, "sr": 22},
    "kit": {"sx": 0, "sm": 5, "as": 65, "ap": 306, "pr": 210, "br": 47, "ri": 40, "nf": 0, "la": 0, "hs": 80, "f4": 6000, "b4": 6000, "f5": 6000, "b5": 6000, "f7": 4450, "f8": 6000, "gf": 72, "gh": 70, "gv": 65, "gn": 71, "g1": 69, "g2": 69, "g3": 52, "g4": 50, "g5": 73, "ft": 75, "bf": 0, "lx": 75, "qu": 50, "hr": 20, "sr": 22},
    "ursula": {"sx": 0, "sm": 60, "as": 100, "ap": 240, "pr": 135, "br": 0, "ri": 100, "nf": 10, "la": 0, "hs": 95, "f4": 4450, "b4": 260, "f5": 6000, "b5": 6000, "f7": 4300, "f8": 6000, "gf": 70, "gh": 70, "gv": 65, "gn": 74, "g1": 67, "g2": 65, "g3": 51, "g4": 58, "g5": 80, "ft": 100, "bf": 8, "lx": 50, "qu": 30, "hr": 20, "sr": 32},
    "rita": {"sx": 0, "sm": 24, "as": 65, "ap": 106, "pr": 80, "br": 46, "ri": 20, "nf": 0, "la": 4, "hs": 95, "f4": 4000, "b4": 250, "f5": 6000, "b5": 6000, "f7": 4100, "f8": 6000, "gf": 72, "gh": 70, "gv": 65, "gn": 73, "g1": 69, "g2": 72, "g3": 48, "g4": 54, "g5": 83, "ft": 0, "bf": 0, "lx": 0, "qu": 30, "hr": 20, "sr": 32},
    "wendy": {"sx": 0, "sm": 100, "as": 50, "ap": 200, "pr": 175, "br": 55, "ri": 0, "nf": 10, "la": 0, "hs": 100, "f4": 4500, "b4": 400, "f5": 6000, "b5": 6000, "f7": 4100, "f8": 6000, "gf": 70, "gh": 68, "gv": 51, "gn": 75, "g1": 69, "g2": 62, "g3": 53, "g4": 55, "g5": 83, "ft": 100, "bf": 0, "lx": 80, "qu": 10, "hr": 20, "sr": 22},
}


def defaults_for(voice):
    """{setting id: value} for a speaker."""
    table = DV_DEFAULTS.get(voice) or DV_DEFAULTS[DEFAULT_VOICE]
    return {sid: table[DV_CODE[sid]] for sid in DV_IDS if DV_CODE[sid] in table}


def clamp(sid, value):
    _id, _code, _label, lo, hi = DV_BY_ID[sid]
    try:
        value = int(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, value))


# ------------------------------------------------- other speech-control knobs
# id, label, low, high, default, command template.  These are the rest of
# COMMAND.TXT's numeric commands; each is sent only when it differs from the
# module's own default.
NUMERIC = (
    # [:comma] and [:period] are increments on the module's own pause, not
    # absolute lengths: COMMAND.TXT gives their range as -40 to 30000 and says
    # that zero puts the pause back where it started.
    ("commaPause", "Extra pause after a comma (ms)", -40, 3000, 0,
     "[:comma %d]"),
    ("periodPause", "Extra pause after a full stop (ms)", -40, 3000, 0,
     "[:period %d]"),
    ("capPitch", "Capital letter pitch rise (Hz)", 0, 100, 35, "[:pitch %d]"),
)
NUMERIC_BY_ID = {n[0]: n for n in NUMERIC}

# id, label, default, command when on, command when off.
BOOLEAN = (
    ("modeMath", "Math mode", False, "[:mode math on]", "[:mode math off]"),
    ("modeEurope", "European number format", False,
     "[:mode europe on]", "[:mode europe off]"),
    ("modeName", "Pronounce proper names", False,
     "[:mode name on]", "[:mode name off]"),
    ("modeCitation", "Citation form for function words", True,
     "[:mode citation on]", "[:mode citation off]"),
    ("phonemeInput", "Accept phonemic spelling in brackets", False,
     "[:phoneme arpabet on]", "[:phoneme arpabet off]"),
)
BOOLEAN_BY_ID = {b[0]: b for b in BOOLEAN}

# Punctuation, as [:punct XX].
PUNCT = (
    ("none", "None"),
    ("some", "Some"),
    ("all", "All"),
    ("pass", "Pass through"),
)
PUNCT_LABEL = dict(PUNCT)
DEFAULT_PUNCT = "none"

# Say mode, as [:say XX]: when the module decides an utterance is complete.
SAY = (
    ("word", "Each word"),
    ("letter", "Each letter"),
    ("line", "Each line"),
    ("clause", "Each clause"),
)
SAY_LABEL = dict(SAY)
DEFAULT_SAY = "clause"
