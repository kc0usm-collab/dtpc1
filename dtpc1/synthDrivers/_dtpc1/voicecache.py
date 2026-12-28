# -*- coding: utf-8 -*-
"""Built voices, kept on disk from one session to the next.

A speaker other than Paul, or Paul at another pitch, is a board the kernel has
spent two thirds of a second rebuilding its voice block on.  Engine.bake keeps
the result in memory, which makes the second time cheap; this keeps it on disk,
which makes the first time cheap too -- the first capital letter after Linda
starts, the first sentence after changing speaker, the first message from a
speech-dispatcher client that likes a different pitch.  Reading one back is a
few milliseconds.

A board is a dictionary of bytes, integers and lists, so it is written with
`marshal`, which can only ever give back data, and not with `pickle`, which can
be made to run code.  The name of the file is a hash of everything the board
depends on: the firmware image, the commands that were baked into it, and the
format of a saved board, so an image or a format that changes is simply never
found again.  Anything unreadable is ignored and built afresh.

Kept in $XDG_CACHE_HOME/dtpc1/voices, at most MAX_FILES of them, the ones used
least recently going first.  About a quarter of a megabyte each.
"""

import hashlib
import marshal
import os
import tempfile
import zlib

# Bump when what Card.save or TMS.save returns changes shape, and when
# Engine.image changes the program it loads: a kept board carries the program
# it was built with.  (2: the voicing level in the German and Spanish releases.)
FORMAT = 2
MAX_FILES = 64
SUFFIX = ".voice"

_image_ids = {}


def directory():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache")
    return os.path.join(base, "dtpc1", "voices")


def _image_id(path):
    """A hash of the firmware image itself, worked out once per file."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = (path, st.st_size, st.st_mtime_ns)
    known = _image_ids.get(path)
    if known and known[0] == stamp:
        return known[1]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    _image_ids[path] = (stamp, h.hexdigest())
    return _image_ids[path][1]


def _file(image_path, commands):
    image = _image_id(image_path)
    if image is None:
        return None
    key = hashlib.sha256(("%d\0%s\0%s" % (FORMAT, image, commands))
                         .encode("utf-8", "surrogatepass")).hexdigest()
    return os.path.join(directory(), key[:40] + SUFFIX)


def _valid(state):
    try:
        card, spc = state["card"], state["spc"]
        return (isinstance(card["ram"], bytes) and isinstance(spc["ram"], list)
                and "regs" in card and "pc" in spc)
    except (TypeError, KeyError):
        return False


def load(image_path, commands):
    """The board saved for these commands on this image, or None."""
    try:
        path = _file(image_path, commands)
        if path is None:
            return None
        with open(path, "rb") as f:
            state = marshal.loads(zlib.decompress(f.read()))
        if not _valid(state):
            return None
        try:
            os.utime(path)          # recently used, so kept longest
        except OSError:
            pass
        return state
    except (OSError, ValueError, EOFError, TypeError, zlib.error):
        return None


def save(image_path, commands, state):
    """Keep a board for next time.  Never raises: this is only a cache."""
    try:
        path = _file(image_path, commands)
        if path is None:
            return
        folder = os.path.dirname(path)
        os.makedirs(folder, exist_ok=True)
        data = zlib.compress(marshal.dumps(state), 6)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _prune(folder)
    except Exception:
        pass


def _prune(folder):
    try:
        names = [n for n in os.listdir(folder) if n.endswith(SUFFIX)]
        if len(names) <= MAX_FILES:
            return
        paths = sorted((os.path.join(folder, n) for n in names),
                       key=lambda p: os.stat(p).st_mtime)
        for p in paths[:len(paths) - MAX_FILES]:
            try:
                os.unlink(p)
            except OSError:
                pass
    except OSError:
        pass
