"""Finds where the pill belongs: next to the mic of the app in front."""
import re
import threading
import time
from typing import NamedTuple
from urllib.parse import urlsplit

import ApplicationServices as AX
import Quartz
from AppKit import NSScreen, NSWorkspace

CLAUDE, CODEX = "com.anthropic.claudefordesktop", "com.openai.codex"
MIC = re.compile(r"\b(dictat\w*|voice|mic|microphone)\b", re.I)
USUAL_PLACE = {"model": (-96, -1), "mic": (-24, 40), "corner": (-447, 7)}  # from the anchor to the pill, until the user drags it
SEARCH_PAUSE = 3  # seconds between two searches when there is no mic, as on a settings page


class Spot(NamedTuple):
    x: float  # the anchor: the bottom left of a button, or the bottom right corner of the window
    y: float
    anchor: str
    covered: bool | None  # False in the Chat tab, whose messages do not pass through Parda. None if unknown.


class Finder:
    """Holds on to the buttons once found, because asking a button for its place costs almost nothing."""

    def __init__(self):
        self.pid, self.window, self.mic, self.model, self.page = None, None, None, None, None
        self.searching, self.next_search = False, 0
        AX.AXUIElementSetMessagingTimeout(AX.AXUIElementCreateSystemWide(), 1)  # seconds, so that a frozen Claude does not freeze Parda

    def find(self):
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None or app.bundleIdentifier() not in (CLAUDE, CODEX):
            return None
        pid = app.processIdentifier()
        frame = _window_frame(pid)
        if frame is None:
            return None
        covered = None  # the ChatGPT app holds Codex, which is covered, and ordinary chats, which are not
        if is_allowed():
            window = _get(AX.AXUIElementCreateApplication(pid), "AXFocusedWindow")
            if window != self.window:
                self.pid, self.window, self.mic, self.model, self.page, self.next_search = pid, window, None, None, None, 0
            mic, model, address = _place(self.mic), _place(self.model), _get(self.page, "AXURL")
            if mic is None or self.model and model is None:
                self._search_soon()
            if address and app.bundleIdentifier() == CLAUDE:
                covered = is_covered(str(address))
            if mic:
                anchor, (x, y, _, height) = ("model", model) if model else ("mic", mic)
                return Spot(x, _from_bottom(y + height), anchor, covered)
        return Spot(frame[0] + frame[2], _from_bottom(frame[1] + frame[3]), "corner", covered)

    def let_go(self):
        """Before Parda ends, so that Claude does not keep doing extra work for it."""
        if self.pid and is_allowed():
            _show_page(self.pid, False)

    def _search_soon(self):
        if not self.searching and time.monotonic() > self.next_search:
            self.searching = True
            threading.Thread(target=self._search, args=(self.pid, self.window), daemon=True).start()

    def _search(self, pid, window):
        try:
            _show_page(pid, True)
            page, mic, menus = None, None, []
            for element in _everything_in(window):
                role = _get(element, "AXRole")
                if role == "AXWebArea" and page is None:
                    page = element
                elif role in ("AXButton", "AXCheckBox") and MIC.search(str(_get(element, "AXDescription"))):
                    mic = element
                elif role == "AXPopUpButton":
                    menus.append(element)
            if window == self.window:  # the user may have changed windows during the search
                self.page, self.mic, self.model = page, mic, _model_menu(_place(mic), menus)
        finally:
            self.next_search = time.monotonic() + SEARCH_PAUSE
            self.searching = False


def _model_menu(mic, menus):
    """The row under the mic starts, on its right side, with the model's name. Left of that is free space for the pill."""
    if mic is None:
        return None
    under_mic = [(place[0], menu) for menu in menus if (place := _place(menu))
                 and mic[1] + mic[3] <= place[1] < mic[1] + mic[3] + 50 and abs(place[0] - mic[0]) < 200]
    return min(under_mic, key=lambda found: found[0])[1] if under_mic else None


def _show_page(pid, on):
    """To other apps, the page inside Claude's window is a blank until one of them asks for it."""
    AX.AXUIElementSetAttributeValue(AX.AXUIElementCreateApplication(pid), "AXManualAccessibility", on)


def is_covered(address):
    """Only local sessions of the Code tab go through Parda. The Chat tab and cloud sessions do not."""
    path = urlsplit(address).path
    if re.match(r"/(epitaxy|code)/local_", path):
        return True
    return None if re.fullmatch(r"/(epitaxy|code)/?", path) else False  # None: a new session, local or cloud


def is_allowed():
    return AX.AXIsProcessTrusted()


def ask_permission():
    AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: True})


def _get(element, name):
    if element is None:
        return None
    error, value = AX.AXUIElementCopyAttributeValue(element, name, None)
    return value if error == 0 else None


def _everything_in(element):
    if element is not None:
        yield element
        for child in _get(element, "AXChildren") or []:
            yield from _everything_in(child)


def _place(element):
    at, size = _get(element, "AXPosition"), _get(element, "AXSize")
    if at is None or size is None:
        return None
    at, size = AX.AXValueGetValue(at, AX.kAXValueCGPointType, None)[1], AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)[1]
    return (at.x, at.y, size.width, size.height) if size.width > 1 else None


def _window_frame(pid):
    """The front window's place. macOS tells every app this much without any permission."""
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for window in Quartz.CGWindowListCopyWindowInfo(options, 0):
        place = window["kCGWindowBounds"]
        if window["kCGWindowOwnerPID"] == pid and window["kCGWindowLayer"] == 0 and place["Height"] > 300:
            return place["X"], place["Y"], place["Width"], place["Height"]
    return None


def _from_bottom(y):
    """Window lists count from the top of the main screen, drawing counts from its bottom."""
    return NSScreen.screens()[0].frame().size.height - y
