# DECtalk PC1 for Linda and speech-dispatcher

An emulated DECtalk PC card: an 80C186 running the card's 1991 boot ROM, a
megabyte of card memory, and the TMS320C15 speech processor. Sixteen releases
of DIGITAL's DECtalk PC software, 4.0 (1992) through 4.6, in US and British
English, Spanish, Latin American Spanish and German.

There are two ways to use it.

## dtpc1: the Linda add-on

The `dtpc1` folder is a synthesizer add-on for Linda (and NVDA-style add-on
loaders) on Linux x86_64. It carries its own Linux build of the Unicorn
emulator. The firmware is chosen in Voice Settings or the settings ring.
See `dtpc1/doc/en/readme.html` for everything it does.

To make an installable package, zip the contents of the `dtpc1` folder:

    cd dtpc1 && zip -r ../dtpc1-0.8.3.nvda-addon . -x '*__pycache__*'

A ready-made package is attached to each GitHub release.

## dtpc1-speechd: speech-dispatcher modules

The `dtpc1-speechd` folder holds `sd_dtpc1`, a speech-dispatcher output
module, and one configuration file per firmware, so each release is its own
module (dtpc1-40, dtpc1-46-us and so on). One process stays up for the whole
session, audio is streamed as it is made, and stopping takes under a
millisecond. It uses the same `_dtpc1` card package as the add-on, through a
link.

Build a self-contained folder, then build it with Nix:

    dtpc1-speechd/build.sh
    cd dist/dtpc1-speechd
    nix build --impure --expr 'with import <nixpkgs> {}; callPackage ./package.nix {}'

Add the lines in `speechd-addmodule.txt` to your speechd.conf, and point
speech-dispatcher at the package's module and configuration folders.

A message is spoken as one utterance, also with the mark that Orca puts in
front of every word. A pause goes on to the end of the sentence, so that
speaking can be resumed at the next one.

## Changes

0.8.3, the add-on and the modules:

- No more squealing or broken voices in the 4.6 releases. Loud sounds were
  more than the speech processor's sixteen-bit numbers hold, and wrapped.
- Betty, Kit, Ursula, Rita and Wendy are no longer harsh in the 4.6 Spanish,
  Latin American Spanish and German releases.

0.8.3, the speech-dispatcher modules:

- Orca no longer gets one word at a time. Every word was an utterance of its
  own, with a pause of about half a second behind it.
- Messages that follow each other, as Cthulhu sends them, no longer have half
  a second of silence between them, in German a whole second.
- After a pause, speech goes on with the next sentence. Before, the rest of
  the text could be lost.
- A stop while a voice is set up for the very first time no longer changes the
  speed of what is said next.

## Author

Brandon Hennis.

## License

The code in this repository is by Brandon Hennis, and is released under the
GNU General Public License, version 3 (see LICENSE).

These parts in it are other people's, under their own terms:

- The Unicorn emulator, version 2.1.4: its library (libunicorn.so.2) and its
  Python bindings, in dtpc1/synthDrivers/_dtpc1/lib/x64/unicorn. By the
  Unicorn Engine team, under the GNU General Public License, version 2 (see
  COPYING beside them). Its source: https://github.com/unicorn-engine/unicorn,
  tag 2.1.4.
- libatomic.so.1, beside the Unicorn library: part of GCC, under the GNU
  General Public License, version 3, with the GCC Runtime Library Exception.
  Its source: https://gcc.gnu.org.
- The DECtalk PC card's ROMs and the DECtalk PC software releases (the rom
  and fw folders in _dtpc1) are DIGITAL's. DIGITAL gave permission to use
  them free of charge, as long as they are not sold and nothing is done with
  them for money. They are included here on those terms, and are not
  covered by the licenses above: whoever passes them on must keep to the
  same terms.
