"""Clean copies for chats that the proxy does not see: copy something, press a shortcut, paste.

What was copied is replaced only when all of it is clean. If something goes wrong, the clipboard stays as it was.
"""
import ctypes
import secrets
import shutil
import time
from pathlib import Path
from typing import NamedTuple

from AppKit import (
    NSURL, NSPasteboardTypeFileURL, NSPasteboardTypePNG, NSPasteboardTypeString, NSPasteboardTypeTIFF,
    NSPasteboardURLReadingFileURLsOnlyKey,
)
from Foundation import NSData

from parda.pictures import Unreadable

TYPES = [NSPasteboardTypeFileURL, NSPasteboardTypePNG, NSPasteboardTypeTIFF, NSPasteboardTypeString]
LARGEST = 100_000_000  # bytes
KEEP_FOR = 24 * 3600  # seconds; long enough to paste or upload the clean file


class Copied(NamedTuple):
    files: tuple = ()  # paths
    picture: bytes = b""
    text: str = ""


def read(board):
    """What is on a clipboard, or what is being dropped. A copied file also has its name as text, so files come first."""
    urls = board.readObjectsForClasses_options_([NSURL], {NSPasteboardURLReadingFileURLsOnlyKey: True}) or []
    if urls:
        return Copied(files=tuple(str(url.path()) for url in urls))
    text = board.stringForType_(NSPasteboardTypeString)
    if text:
        return Copied(text=str(text))  # Excel and browsers add a picture of the text
    data = board.dataForType_(NSPasteboardTypePNG) or board.dataForType_(NSPasteboardTypeTIFF)
    return Copied(picture=bytes(data)) if data else Copied()


async def clean(parda, copied, folder):
    """(the clean version, what was hidden)"""
    if copied.text:
        text, hidden = await parda.clean_text(copied.text)
        return Copied(text=text), hidden
    if copied.picture:
        result, hidden = await parda.clean_file(copied.picture, on=True)
        return Copied(picture=result[0] if result else copied.picture), hidden
    paths, hidden = [], None
    for path in map(Path, copied.files):
        if not path.is_file():
            raise Unreadable(f"{path.name} is a folder. Parda can clean files" if path.is_dir() else f"{path.name} is not there any more")
        if path.stat().st_size > LARGEST:
            raise Unreadable(f"{path.name} is too big")
        try:
            name, data, found = await parda.clean_copy(path.name, path.read_bytes())
        except Unreadable as error:
            raise Unreadable(f"{path.name}: {error}") from error
        place = folder / secrets.token_hex(4)  # so that two files can have the same name
        place.mkdir(parents=True, mode=0o700)
        (place / name.replace("/", "_")).write_bytes(data)
        paths.append(str(place / name.replace("/", "_")))
        hidden = found if hidden is None else hidden + found
    return Copied(files=tuple(paths)), hidden or {}


def write(board, cleaned):
    board.clearContents()
    if cleaned.files:
        return board.writeObjects_([NSURL.fileURLWithPath_(path) for path in cleaned.files])
    if cleaned.picture:
        kind = NSPasteboardTypePNG if cleaned.picture.startswith(b"\x89PNG") else NSPasteboardTypeTIFF
        if cleaned.picture.startswith(b"\xff\xd8"):
            kind = "public.jpeg"
        return board.setData_forType_(NSData.dataWithBytes_length_(cleaned.picture, len(cleaned.picture)), kind)
    return board.setString_forType_(cleaned.text, NSPasteboardTypeString)


def remove_old(folder, older_than=KEEP_FOR):
    for place in folder.iterdir() if folder.is_dir() else ():
        if time.time() - place.stat().st_mtime > older_than:
            shutil.rmtree(place, ignore_errors=True)


# ---- Shortcuts that work in every app -----------------------------------------------------
# macOS offers this only in an old library without a Python version. Unlike watching the keyboard, it needs no permission.

CONTROL_OPTION = 0x1000 | 0x0800
KEYS = {"C": 8, "V": 9}  # their place on the keyboard


class _EventType(ctypes.Structure):
    _fields_ = [("group", ctypes.c_uint32), ("kind", ctypes.c_uint32)]


class _ShortcutId(ctypes.Structure):
    _fields_ = [("owner", ctypes.c_uint32), ("number", ctypes.c_uint32)]


def _code(four_letters):
    return int.from_bytes(four_letters.encode(), "big")


def add_shortcuts(works):
    """works: {"C": function, ...}. Returns what must be kept, or the shortcuts stop working."""
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _ShortcutId, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    carbon.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
    letters, target = list(works), carbon.GetApplicationEventTarget()

    @ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    def pressed(_, event, __):
        which = _ShortcutId()
        if not carbon.GetEventParameter(event, _code("----"), _code("hkid"), None, ctypes.sizeof(which), None, ctypes.byref(which)):
            works[letters[which.number]]()
        return 0
    carbon.InstallEventHandler(target, pressed, 1, ctypes.byref(_EventType(_code("keyb"), 5)), None, None)
    kept = [pressed]
    for number, letter in enumerate(letters):
        place = ctypes.c_void_p()
        if carbon.RegisterEventHotKey(KEYS[letter], CONTROL_OPTION, _ShortcutId(_code("prda"), number), target, 0, ctypes.byref(place)) == 0:
            kept.append(place)
    return kept
