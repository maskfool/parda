"""Clean copies for chats. The tests use a clipboard of their own, never the one of the person at this Mac."""
import asyncio
import base64
import ctypes
import io
import os
import re
import time
from collections import Counter
from types import SimpleNamespace

import pytest
from AppKit import NSPasteboard
from docx import Document

from parda import app, clipboard
from parda.clipboard import Copied
from parda.files import from_base64, inside
from parda.pictures import Unreadable
from parda.proxy import AI_FAILED, Blocked, Parda
from parda.vault import Vault
from tests.test_files import AADHAAR, MAIL, PASSWORD, picture, read
from tests.test_office import saved, word
from tests.test_pdfs import pdf


@pytest.fixture
def board():
    made = NSPasteboard.pasteboardWithUniqueName()
    yield made
    made.releaseGlobally()


@pytest.fixture
def parda():
    return Parda(Vault(bytes(32)))


def clean(parda, copied, folder=None):
    return asyncio.run(clipboard.clean(parda, copied, folder))


def there_and_back(board, copied):
    clipboard.write(board, copied)
    return clipboard.read(board)


def test_text(board, parda):
    text = f"mail {MAIL}, the password is {PASSWORD}\nनमस्ते, see you at 10:30"
    cleaned, hidden = clean(parda, there_and_back(board, Copied(text=text)))
    got = there_and_back(board, cleaned).text
    assert MAIL not in got and PASSWORD not in got and "नमस्ते, see you at 10:30" in got and hidden == {"email": 1, "password": 1}
    assert parda.vault.restore(got) == text
    assert clean(parda, Copied(text="nothing private")) == (Copied(text="nothing private"), Counter())


def test_picture(board, parda):
    shot = picture(("Aadhaar card", 60, 60, 40), (AADHAAR, 60, 300, 50))
    cleaned, _ = clean(parda, there_and_back(board, Copied(picture=shot)))
    got = there_and_back(board, cleaned)
    assert AADHAAR not in read(got.picture) and "Aadhaar card" in read(got.picture) and not got.text
    plain = picture(("weekly plan", 60, 60, 40))
    assert clean(parda, Copied(picture=plain))[0].picture == plain


def test_clean_also_when_switched_off(parda):
    parda.set_level(False, "personal")
    assert MAIL not in clean(parda, Copied(text=f"mail {MAIL}"))[0].text
    shot = clean(parda, Copied(picture=picture((MAIL, 60, 60, 40))))[0].picture
    assert MAIL not in read(shot) and parda.on is False


def test_files(board, parda, tmp_path):
    contents = {f"{MAIL}.txt": f"mail {MAIL}".encode(), ".env": f"DB_PASSWORD={PASSWORD}".encode(), "a.csv": f"\ufeffname,mail\nA,{MAIL}\n".encode(),
                "win.txt": f"caf\u00e9 {MAIL}".encode("cp1252"), "wide.txt": f"mail {MAIL}".encode("utf-16"), "letter.docx": saved(word(f"mail {MAIL}")),
                "scan.pdf": pdf([(f"mail {MAIL}", 60, 60, 20)]), "photo.webp.png": picture((MAIL, 60, 60, 40)), "plain.png": picture(("plan", 60, 60, 40)), "none": b"no ending"}
    paths = []
    for n, (name, data) in enumerate(contents.items()):
        (tmp_path / str(n)).mkdir()
        (tmp_path / str(n) / name).write_bytes(data)
        paths.append(str(tmp_path / str(n) / name))
    cleaned, _ = clean(parda, there_and_back(board, Copied(files=tuple(paths))), tmp_path / "clean")
    got = there_and_back(board, cleaned).files
    names = [os.path.basename(path) for path in got]
    assert len(got) == len(contents) and names[1:] == list(contents)[1:] and names[0].endswith(".txt") and MAIL not in names[0]
    new = {name: open(path, "rb").read() for name, path in zip(contents, got)}
    assert not [name for name, data in new.items() if MAIL.encode() in data or PASSWORD.encode() in data]
    assert new[".env"].startswith(b"DB_PASSWORD=") and "caf\u00e9 " in new["win.txt"].decode() and new["plain.png"] == contents["plain.png"] and new["none"] == b"no ending"
    assert MAIL not in Document(io.BytesIO(new["letter.docx"])).paragraphs[0].text and MAIL not in read(new["scan.pdf"]) + read(new["photo.webp.png"])
    assert all(open(path, "rb").read() == data for path, data in zip(paths, contents.values()))  # the originals stay
    assert os.stat(tmp_path / "clean" / os.path.basename(os.path.dirname(got[0]))).st_mode & 0o077 == 0


@pytest.mark.parametrize("name, text", [("page.html", '<img src="data:image/png;base64,{}">'), ("mail.eml", "To: a\r\n\r\n{}\r\n--x--\r\n"), ("book.ipynb", '{{"image/png": "{}"}}')])
def test_files_with_a_picture_inside(parda, tmp_path, name, text):
    for shot, private in ((picture((MAIL, 60, 60, 40)), True), (picture(("plan", 60, 60, 40)), False)):
        data = base64.encodebytes(shot).decode().replace("\n", "\r\n").strip() if name == "mail.eml" else base64.b64encode(shot).decode()
        path = tmp_path / name
        path.write_bytes(text.format(data).encode())
        cleaned, hidden = clean(parda, Copied(files=(str(path),)), tmp_path / "clean")
        new = open(cleaned.files[0], newline="").read()
        start, end = inside(new)[0]
        assert bool(hidden) is private and (new == text.format(data)) is not private and new[:start] + new[end:] == text.format("")
        assert MAIL not in read(from_base64(new[start:end])) and max(map(len, new.split("\r\n"))) <= (76 if name == "mail.eml" else 10 ** 7)


@pytest.mark.parametrize("name, data", [
    ("page.html", b"src=data:application/zip;base64," + base64.b64encode(b"PK\x03\x04\x14\0" + bytes(90))), ("folder", None), ("gone.txt", None), ("a.zip", b"PK\x03\x04 broken"), ("a.doc", b"\xd0\xcf\x11\xe0" + bytes(99)), ("a.rtf", b"{\\rtf1 rit\\b ika}"),
    ("a.mp4", bytes(range(256)) * 9), ("a.pdf", b"%PDF-1.7 broken"), ("card.png", picture(("Government of India", 60, 40, 40), ("2### 5###", 60, 300, 40)))])
def test_files_that_cannot_be_cleaned(parda, tmp_path, name, data):
    path = tmp_path / name
    path.mkdir() if name == "folder" else path.write_bytes(data) if data else None
    good = tmp_path / "good.txt"
    good.write_text("plan")
    with pytest.raises(Unreadable, match=re.escape(name)):
        clean(parda, Copied(files=(str(good), str(path))), tmp_path / "clean")


def test_old_copies_are_removed(tmp_path):
    for name, age in (("old", 90_000), ("new", 60)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.txt").write_text("x")
        os.utime(tmp_path / name, (time.time() - age,) * 2)
    clipboard.remove_old(tmp_path)
    clipboard.remove_old(tmp_path / "not there")
    assert [p.name for p in tmp_path.iterdir()] == ["new"]


def test_shortcuts():
    """Sends the two shortcuts straight to this program, so nothing is typed on this Mac."""
    pressed = []
    kept = clipboard.add_shortcuts({"C": lambda: pressed.append("C"), "V": lambda: pressed.append("V")})
    assert len(kept) == 3, "another program has these shortcuts"
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.SetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_ulong, ctypes.c_void_p]
    carbon.SendEventToEventTarget.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    carbon.CreateEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_double, ctypes.c_uint32, ctypes.c_void_p]
    for number in (1, 0):
        event, which = ctypes.c_void_p(), clipboard._ShortcutId(clipboard._code("prda"), number)
        assert carbon.CreateEvent(None, clipboard._code("keyb"), 5, 0, 0, ctypes.byref(event)) == 0
        carbon.SetEventParameter(event, clipboard._code("----"), clipboard._code("hkid"), ctypes.sizeof(which), ctypes.byref(which))
        carbon.SendEventToEventTarget(event, carbon.GetApplicationEventTarget())
    for place in kept[1:]:
        carbon.UnregisterEventHotKey(place)
    assert pressed == ["V", "C"]


# ---- What the app does with it ----

@pytest.fixture
def running(board, parda, tmp_path, monkeypatch):
    """The parts of the app that matter here, without its window and menu bar icon."""
    monkeypatch.setattr(app, "NSPasteboard", SimpleNamespace(generalPasteboard=lambda: board))
    made = SimpleNamespace(parda=parda, vault=parda.vault, cleaning=False, clean_folder=tmp_path / "clean", alerts=[], results=[], during=lambda: None)
    made.alert = lambda title, text, *_: made.alerts.append((title, text))
    made.show_result = lambda word, sentence: made.results.append(word)

    def start_job(job, done):
        made.during()
        try:
            result, error = asyncio.run(job), None
        except Exception as problem:
            result, error = None, problem
        done(result, error)
    made.engine = SimpleNamespace(running=True, start_job=start_job)
    made.clean = lambda: app.App.clean(made, board)
    return made


def test_clean_and_put_back(running, board):
    clipboard.write(board, Copied(text=f"mail {MAIL}"))
    assert running.clean() and running.results == ["Paste now"] and not running.cleaning
    assert MAIL not in clipboard.read(board).text
    app.App.restore_clipboard(running)
    assert clipboard.read(board).text == f"mail {MAIL}" and running.results[-1] == "Real again"
    app.App.restore_clipboard(running)
    assert running.results[-1] == "No fakes"


def test_clipboard_stays_when_cleaning_fails(running, board, monkeypatch):
    async def fail(_):
        raise Blocked(AI_FAILED)
    for problem in (lambda: monkeypatch.setattr(running.parda, "clean_text", fail), lambda: monkeypatch.setattr(running.parda.vault, "mask", lambda *_: 1 / 0),
                    lambda: setattr(running.engine, "running", False)):
        with monkeypatch.context():
            problem()
            clipboard.write(board, Copied(text=f"mail {MAIL}"))
            running.clean()
            title, text = running.alerts[-1]
            assert clipboard.read(board).text == f"mail {MAIL}" and "clipboard still holds" in text and MAIL not in title + text and not running.results


def test_something_else_was_copied_in_the_meantime(running, board):
    clipboard.write(board, Copied(text=f"mail {MAIL}"))
    running.during = lambda: clipboard.write(board, Copied(text="other"))
    running.clean()
    assert clipboard.read(board).text == "other" and not running.results and "something else" in running.alerts[0][1]


def test_something_that_parda_does_not_know(running, board):
    board.clearContents()
    board.setString_forType_(MAIL, "com.example.drawing")
    assert running.clean() is False and "still holds the original" in running.alerts[0][1]


def test_empty_clipboard_does_nothing(running, board):
    board.clearContents()
    assert running.clean() is False and not running.alerts and not running.results
