# -*- coding: utf-8 -*-
"""The host side of the DECtalk PC slot, as DT_DRIV.EXE does it.

Building the firmware image needs the vendor's DOS tools -- there is no sane
way to re-derive a nine-release download protocol -- but talking to a board
that is already loaded needs almost nothing, and emulating a PC to do it would
cost more than the board itself.  Every packet below was read out of
DT_DRIV.EXE:

  base+0/1   status in, command out (one word, low byte first)
  base+2/3   one data word each way
  base+4     DT_DMA: the bulk byte channel, both directions
  base+6     DT_INT: writing interrupts the card

Status bits the driver tests: bit 2 = will take a character, bit 3 = will take
a command word, bit 8 = toggles once per DMA transaction, bit 10 = DMA busy.
A character is the two bytes (1, ch) pushed at DT_DMA; a command is a word at
base+2/3 followed by a word at base+0/1 and a poke at base+6.
"""

ST_CHAR = 0x0004        # the module will accept a character
ST_CMD = 0x0008         # the module will accept a command word
ST_DMA_TOGGLE = 0x0100
ST_DMA_BUSY = 0x0400

CMD_FLUSH_SPEECH = 0x1600
CMD_FLUSH_CHAR = 0x1601
CMD_PAUSE = 0x1400
CMD_RESUME = 0x1500
CMD_VOL_UP = 0x1100
CMD_VOL_DOWN = 0x1200
CMD_VOL_SET = 0x1300
CMD_IMMD_VOICE = 0x1A01
CMD_IMMD_RATE = 0x1A02
CMD_IMMD_COMMA = 0x1A03
CMD_IMMD_PERIOD = 0x1A04
CMD_IMMD_RATE_DELTA = 0x1A05


class Host(object):
    def __init__(self, card):
        self.card = card
        self.dma_count = 0
        self.sync()

    def sync(self):
        """Take the toggle bit as already consumed, so the next send goes.

        The board always leaves a two-byte request armed when it is idle, so
        whatever bit 8 reads now is a request the driver has not answered.
        """
        self.dma_count = (~self.card.to_host) & ST_DMA_TOGGLE

    def status(self):
        return self.card.to_host

    def send_char(self, ch):
        """One character.  False means "not now" -- run the card and retry."""
        st = self.card.to_host
        if not (st & ST_CHAR):
            return False
        if (st & ST_DMA_TOGGLE) == self.dma_count:
            return False
        self.dma_count = st & ST_DMA_TOGGLE
        self.card.push_bulk(bytes((1, ch & 0xFF)))
        return True

    def command(self, cmd, data=0):
        """One command word with its data word.  False means "not now"."""
        if not (self.card.to_host & ST_CMD):
            return False
        self.card.data_to_card = data & 0xFFFF
        self.card.to_card = cmd & 0xFFFF
        self.card.raise_irq("int1")
        return True
