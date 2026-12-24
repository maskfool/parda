"""The Mac app: a pill near the mic, a menu bar icon, and the questions Parda asks.

The proxy runs in a second thread, so drawing never delays a chat and a long chat never freezes the pill.
"""
import asyncio
import json
import logging
import threading
import time
from importlib.util import find_spec
from typing import NamedTuple

import objc
from AppKit import (
    NSAlert, NSAlertFirstButtonReturn, NSApplication, NSApplicationActivationPolicyAccessory, NSBackingStoreBuffered,
    NSBezierPath, NSButton, NSColor, NSDragOperationCopy, NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSImage, NSImageView,
    NSLayoutAttributeLeading, NSMenu, NSMenuItem, NSOpenPanel, NSPanel, NSPasteboard, NSScreen, NSStackView, NSStatusBar,
    NSStatusWindowLevel, NSTextField, NSUserInterfaceLayoutOrientationHorizontal, NSUserInterfaceLayoutOrientationVertical,
    NSVariableStatusItemLength, NSView, NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
    NSWindowStyleMaskTitled,
)
from Foundation import NSAttributedString, NSData, NSMakeRect, NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer
from PyObjCTools import AppHelper

from parda import clipboard, mic, proxy
from parda.install import INSTALL_COMMAND, certificate_password, find_problems
from parda.proxy import Parda, serve
from parda.pictures import Unreadable, warm_up
from parda.vault import Vault

WAIT_FOR_ANSWER = 120  # seconds; after that the answer is no
RESTART_AFTER = 5
LEVELS = [("secrets", "Only keys and passwords"), ("personal", "Personal info too, such as emails and Aadhaar"),
          ("strict", "IP addresses and long random strings too")]
IN_PICTURES = [(False, "A black box"), (True, "A fake value in the same place")]
PILL = (88, 26)
SHOW_RESULT = 5  # seconds that the pill says "Paste now"
QUESTION_WIDTH = 340

log = logging.getLogger("parda")


class State(NamedTuple):
    colour: str
    word: str  # on the pill
    sentence: str  # in the menu


def current_state(running, starting, waiting, on, problems, port_taken=False):
    if waiting:
        return State("amber", "Asking", "Parda is waiting for your answer.")
    if not running:
        if starting:
            return State("grey", "Starting", "Parda is starting.")
        why = f"Another program uses port {proxy.CLAUDE_PORT} or {proxy.CODEX_PORT}, so Parda cannot start." if port_taken else "Parda has stopped."
        return State("red", "Stopped", f"{why} Claude Code and Codex cannot send anything until it runs again.")
    if not on:
        return State("grey", "Off", "Parda is off. New private info is sent as it is.")
    if problems:
        return State("red", "Exposed", problems[0])
    return State("green", "On", "Parda is on. Private info is swapped for fakes.")


def for_tab(state, covered):
    """The pill must never look safe in the Chat tab, because Parda does not see its messages."""
    if covered is False:
        return State("red", "Not here", "What you type in this tab is sent as it is. Drop a file here, or copy your text and press "
                     "Control-Option-C. Then paste the clean copy.")
    if covered is None and state.word in ("On", "Off"):
        return state._replace(word=f"Code: {state.word.lower()}", sentence=f"{state.sentence} Ordinary chats and cloud sessions are not covered.")
    return state


def ai_ready(folder):
    """The AI is optional: its Python packages may be missing, or its models not downloaded yet."""
    if not find_spec("mlx"):
        return False
    from parda.names import is_downloaded
    return is_downloaded(folder)


class Engine:
    """The proxy in its own thread."""

    def __init__(self, parda, folder, password):
        self.parda, self.folder, self.password = parda, folder, password
        self.thread, self.loop, self.started, self.port_taken = None, None, 0, False

    def start(self):
        self.parda.ready.clear()
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        async def main():
            self.loop = asyncio.get_running_loop()
            await serve(self.parda, self.folder, self.password)
        try:
            asyncio.run(main())
        except BaseException as error:
            self.port_taken = isinstance(error, SystemExit)  # how mitmproxy reports it
            log.error("proxy stopped: %s", type(error).__name__)

    @property
    def running(self):
        return self.thread.is_alive() and self.parda.ready.is_set()

    @property
    def starting(self):
        return self.thread.is_alive() and time.monotonic() - self.started < 10

    def keep_running(self):
        if not self.thread.is_alive() and time.monotonic() - self.started > RESTART_AFTER:
            self.start()

    def start_job(self, job, done):
        """Run a coroutine there, and give its result or its error to done() in the app's thread."""
        waiting = asyncio.run_coroutine_threadsafe(job, self.loop)
        waiting.add_done_callback(lambda job: AppHelper.callAfter(done, None if job.exception() else job.result(), job.exception()))

    def do(self, work, *values):
        """Change something in the proxy's own thread, never in the middle of a request."""
        if self.running:
            self.loop.call_soon_threadsafe(work, *values)


# ---- Small helpers for buttons and menus -------------------------------------------------

class Target(NSObject):
    """Lets a button or menu item call a plain Python function."""

    def run_(self, sender):
        self.work()


def target(work):
    made = Target.alloc().init()
    made.work = work
    return made


def menu_item(title, work=None, ticked=False, submenu=None):
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "run:" if work else None, "")
    if work:
        does = target(work)
        item.setTarget_(does)
        item.setRepresentedObject_(does)  # a menu item does not keep its target alive by itself
    if submenu:
        item.setSubmenu_(submenu)
    item.setState_(ticked)
    return item


def menu(items):
    made = NSMenu.alloc().init()
    for item in items:
        made.addItem_(item or NSMenuItem.separatorItem())
    return made


def floating_window(size, style):
    """A window that stays on top, also over full-screen apps, and never takes the keyboard away."""
    window = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, *size), style | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
    window.setLevel_(NSStatusWindowLevel)
    window.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary)
    window.setHidesOnDeactivate_(False)
    window.setReleasedWhenClosed_(False)
    return window


def colour(name):
    return {"green": NSColor.systemGreenColor, "grey": NSColor.systemGrayColor,
            "amber": NSColor.systemOrangeColor, "red": NSColor.systemRedColor}[name]()


def shorten(value):
    """Enough to recognise your own value, not enough for someone looking over your shoulder."""
    value = " ".join(value.split())
    return f"{value[:3]}…{value[-2:]}" if len(value) > 8 else f"{value[:1]}…"


# ---- The question ------------------------------------------------------------------------

class Question:
    """A small window at the top right. It cannot be answered by a key press meant for another app."""

    def __init__(self, text, picture, values, answer):
        self.answer = answer
        shown = [*values[:6], f"and {len(values) - 6} more"] if len(values) > 6 else values
        parts = [_text(text, 13, bold=True), *(_text(line, 12) for line in shown)]
        image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(picture, len(picture))) if picture else None
        if image:
            smaller = min(1, 308 / image.size().width, 160 / image.size().height)
            image.setSize_((image.size().width * smaller, image.size().height * smaller))
            view = NSImageView.imageViewWithImage_(image)
            parts.insert(1, view)
        self.targets = [target(lambda: answer(False)), target(lambda: answer(True))]
        no, yes = (NSButton.buttonWithTitle_target_action_(title, t, "run:")
                   for title, t in zip(("Don't send", "Send anyway"), self.targets))
        yes.setEnabled_(False)  # for a moment, in case you were about to click something underneath
        AppHelper.callLater(0.8, yes.setEnabled_, True)
        buttons = NSStackView.stackViewWithViews_([no, yes])
        buttons.setOrientation_(NSUserInterfaceLayoutOrientationHorizontal)
        stack = NSStackView.stackViewWithViews_([*parts, buttons])
        stack.setOrientation_(NSUserInterfaceLayoutOrientationVertical)
        stack.setAlignment_(NSLayoutAttributeLeading)
        stack.setEdgeInsets_((14, 16, 14, 16))
        self.window = floating_window((QUESTION_WIDTH, 100), NSWindowStyleMaskTitled)
        self.window.setTitle_("Parda")
        self.window.setContentView_(stack)
        self.window.setContentSize_((QUESTION_WIDTH, stack.fittingSize().height))
        screen = NSScreen.mainScreen().visibleFrame()
        corner = (screen.origin.x + screen.size.width - QUESTION_WIDTH - 12, screen.origin.y + screen.size.height - 8)
        self.window.setFrameTopLeftPoint_(corner)
        self.window.orderFrontRegardless()

    def close(self):
        self.window.orderOut_(None)


def _text(text, size, bold=False):
    label = NSTextField.wrappingLabelWithString_(text)
    label.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    label.setPreferredMaxLayoutWidth_(308)
    label.setSelectable_(False)
    return label


# ---- The pill ----------------------------------------------------------------------------

class Pill(NSView):
    """A switch and a word. Click the switch to turn Parda on or off, click the word for the menu, or drag it."""

    state = State("grey", "Starting", "Parda is starting.")
    on_switch, on_menu, on_move, on_drop, moved = None, None, None, None, False

    def drawRect_(self, _):
        bounds = self.bounds()
        shape = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((0.5, 0.5), (bounds.size.width - 1, bounds.size.height - 1)), 12.5, 12.5)
        NSColor.windowBackgroundColor().setFill()
        shape.fill()
        NSColor.separatorColor().setStroke()
        shape.stroke()
        colour(self.state.colour).setFill()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((6, 6), (24, 14)), 7, 7).fill()
        NSColor.whiteColor().setFill()
        right = self.state.colour in ("green", "amber")
        NSBezierPath.bezierPathWithOvalInRect_(((18 if right else 8, 8), (10, 10))).fill()
        look = {NSFontAttributeName: NSFont.systemFontOfSize_weight_(10.5, 0.23), NSForegroundColorAttributeName: NSColor.labelColor()}
        word = NSAttributedString.alloc().initWithString_attributes_(self.state.word, look)
        word.drawAtPoint_((34, (bounds.size.height - word.size().height) / 2))

    def show_(self, state):
        if state != self.state:
            self.state = state
            self.setToolTip_(state.sentence)
            self.setAccessibilityLabel_(f"Parda: {state.word}. {state.sentence}")
            self.setNeedsDisplay_(True)

    def isAccessibilityElement(self):
        return True

    def accessibilityRole(self):
        return "AXButton"

    def accessibilityPerformPress(self):
        self.on_menu()
        return True

    def acceptsFirstMouse_(self, _):
        return True

    def mouseDown_(self, event):
        self.grabbed, self.moved = event.locationInWindow(), False

    def mouseDragged_(self, event):
        at, origin = event.locationInWindow(), self.window().frame().origin
        dx, dy = at.x - self.grabbed.x, at.y - self.grabbed.y
        if self.moved or abs(dx) + abs(dy) > 4:
            self.moved = True
            self.window().setFrameOrigin_((origin.x + dx, origin.y + dy))

    def mouseUp_(self, event):
        if self.moved:
            self.moved = False
            self.on_move()
        elif self.grabbed.x < 32:
            self.on_switch()
        else:
            self.on_menu()

    def rightMouseDown_(self, _):
        self.on_menu()

    def draggingEntered_(self, _):
        return NSDragOperationCopy

    def performDragOperation_(self, dragged):
        return self.on_drop(dragged.draggingPasteboard())


# ---- The app -----------------------------------------------------------------------------

class App(NSObject):
    @objc.python_method
    def set_up(self, home, folder, key):
        self.home, self.folder, self.choices_file = home, folder, folder / "choices.json"
        self.choices = {"level": "personal", "places": {}}
        try:
            self.choices.update(json.loads(self.choices_file.read_text()))
        except (OSError, ValueError):
            pass  # the first start, or a damaged file: the usual choices do
        self.vault = Vault(key, folder / "vault")
        self.parda = Parda(self.vault, self.ask)
        self.parda.level = self.choices["level"]
        self.parda.fakes_in_files = bool(self.choices.get("fakes in pictures"))
        self.ai_folder, self.ai_progress = folder / "ai", None
        if self.choices.get("ai") and ai_ready(self.ai_folder):
            from parda.names import Finder
            self.parda.ai = Finder(self.ai_folder)
        self.engine = Engine(self.parda, folder, certificate_password(key))
        self.engine.start()
        self.questions, self.open_question = [], None
        self.problems, self.spot, self.shown, self.finder = [], None, None, mic.Finder()

        self.icon = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self.icon.button().setTarget_(self)
        self.icon.button().setAction_("openMenu:")
        self.pill = Pill.alloc().initWithFrame_(((0, 0), PILL))
        self.pill.on_switch, self.pill.on_menu, self.pill.on_move = self.pill_switch, self.open_pill_menu, self.remember_place
        self.pill.on_drop = self.clean
        self.pill.registerForDraggedTypes_(clipboard.TYPES)
        self.clean_folder, self.result, self.cleaning = folder / "clean", None, False
        self.shortcuts = clipboard.add_shortcuts({"C": self.clean_clipboard, "V": self.restore_clipboard})
        self.window = floating_window(PILL, NSWindowStyleMaskBorderless)
        self.window.setOpaque_(False)
        self.window.setBackgroundColor_(NSColor.clearColor())
        self.window.setContentView_(self.pill)
        threading.Thread(target=self.look_for_problems, daemon=True).start()
        threading.Thread(target=warm_up, daemon=True).start()
        self.timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.15, self, "tick:", None, True)
        NSRunLoop.mainRunLoop().addTimer_forMode_(self.timer, NSRunLoopCommonModes)  # also while a menu or question is open
        return self

    # ---- Keeping everything up to date ----

    def tick_(self, _):
        try:
            self.refresh()
        except Exception as error:  # a drawing problem must not stop the proxy
            log.error("could not refresh: %s", type(error).__name__)

    @objc.python_method
    def refresh(self):
        self.engine.keep_running()
        state = current_state(self.engine.running, self.engine.starting, self.questions, self.parda.on, self.problems, self.engine.port_taken)
        if state != self.shown:
            self.shown = state
            name = {"green": "checkmark.shield", "grey": "shield.slash", "amber": "questionmark.circle", "red": "exclamationmark.shield"}[state.colour]
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, state.sentence)
            image.setTemplate_(True)
            self.icon.button().setImage_(image)
            self.icon.button().setContentTintColor_(None if state.colour == "green" else colour(state.colour))
            self.icon.button().setToolTip_(state.sentence)
        self.spot = self.finder.find()
        if self.spot is None:
            self.window.orderOut_(None)
        elif not self.pill.moved:
            self.pill.show_(self.clean_state() or for_tab(state, self.spot.covered))
            dx, dy = self.choices["places"].get(self.spot.anchor, mic.USUAL_PLACE[self.spot.anchor])
            self.window.setFrameOrigin_((self.spot.x + dx, self.spot.y + dy))
            if not self.window.isVisible():
                self.window.orderFrontRegardless()

    @objc.python_method
    def look_for_problems(self):
        while True:
            try:
                self.problems = find_problems(self.home, self.folder)
            except Exception as error:
                log.warning("could not look for problems: %s", type(error).__name__)
                self.problems = ["Parda could not check whether Claude Code and Codex are connected."]
            self.parda.rest_ai()
            clipboard.remove_old(self.clean_folder)
            time.sleep(10)

    def applicationWillTerminate_(self, _):
        self.finder.let_go()

    # ---- Questions from the proxy's thread ----

    @objc.python_method
    async def ask(self, text, picture=None, values=()):
        loop = asyncio.get_running_loop()
        answered = loop.create_future()

        def answer(yes):
            loop.call_soon_threadsafe(lambda: answered.done() or answered.set_result(yes))
        entry = (text, picture, list(values), answer)
        AppHelper.callAfter(self.add_question, entry)
        try:
            return await asyncio.wait_for(answered, WAIT_FOR_ANSWER)
        except TimeoutError:
            return False
        finally:
            AppHelper.callAfter(self.remove_question, entry)

    @objc.python_method
    def add_question(self, entry):
        self.questions.append(entry)
        self.show_first_question()

    @objc.python_method
    def remove_question(self, entry):
        self.questions.remove(entry)
        self.show_first_question()

    @objc.python_method
    def show_first_question(self):
        """One at a time. The next one opens when this one is answered."""
        first = self.questions[0] if self.questions else None
        now = self.open_question
        if now and now.entry is not first:
            now.close()
            now = None
        if first and not now:
            now = Question(*first)
            now.entry = first
        self.open_question = now

    # ---- What the user can do ----

    @objc.python_method
    def switch(self):
        self.engine.do(self.parda.set_level, not self.parda.on, self.parda.level)

    @objc.python_method
    def pill_switch(self):
        """In a tab that Parda does not cover there is nothing to switch, so explain that instead."""
        if self.spot and self.spot.covered is False:
            self.open_pill_menu()
        else:
            self.switch()

    @objc.python_method
    def choose_level(self, level):
        self.engine.do(self.parda.set_level, self.parda.on, level)
        self.choices["level"] = level
        self.save_choices()

    @objc.python_method
    def switch_ai(self):
        if self.parda.ai:
            self.use_ai(False)
        elif not find_spec("mlx"):
            self.alert("The AI part is not installed", "It needs a Mac with an Apple chip. Run these two commands in Terminal:\n\n"
                       f"{INSTALL_COMMAND}\nparda install", "OK")
        elif ai_ready(self.ai_folder):
            self.use_ai(True)
        elif self.alert("Find names and addresses with AI?", "Parda will download two models once (855 MB, from huggingface.co). After that they "
                        "run on this Mac without the internet. They need about 1.5 GB of memory while you chat.\n\n"
                        "PII-Tracer by Perplexity (MIT) and MeridianPII by plingampally (CC BY 4.0).", "Download", "Cancel"):
            self.ai_progress = 0
            threading.Thread(target=self.download_ai, daemon=True).start()

    @objc.python_method
    def use_ai(self, on):
        from parda.names import Finder
        self.engine.do(self.parda.use_ai, Finder(self.ai_folder) if on else None)
        self.choices["ai"] = on
        self.save_choices()

    @objc.python_method
    def download_ai(self):
        from parda import names

        def progress(share):
            self.ai_progress = share
        try:
            names.download(self.ai_folder, progress)
            AppHelper.callAfter(self.use_ai, True)
        except Exception as error:
            log.error("AI download failed: %s", type(error).__name__)
            AppHelper.callAfter(self.alert, "The download did not finish", "Parda works as before, without the AI. Please try again later.", "OK")
        finally:
            self.ai_progress = None

    @objc.python_method
    def remember_place(self):
        if self.spot:
            origin = self.window.frame().origin
            self.choices["places"][self.spot.anchor] = [origin.x - self.spot.x, origin.y - self.spot.y]
            self.save_choices()

    @objc.python_method
    def save_choices(self):
        self.choices_file.write_text(json.dumps(self.choices))

    @objc.python_method
    def choose_look(self, fakes):
        self.engine.do(self.parda.use_fakes_in_files, fakes)
        self.choices["fakes in pictures"] = fakes
        self.save_choices()

    # ---- Clean copies for chats that the proxy does not see ----

    @objc.python_method
    def clean_state(self):
        if self.cleaning:
            return State("amber", "Cleaning", "Parda is making a clean copy.")
        if self.result and time.monotonic() - self.result[0] < SHOW_RESULT:
            return self.result[1]
        return None

    @objc.python_method
    def clean_clipboard(self):
        self.clean(NSPasteboard.generalPasteboard())

    @objc.python_method
    def clean(self, source):
        """Puts a clean copy of what is on this clipboard, or was dropped, on the usual clipboard."""
        copied, board = clipboard.read(source), NSPasteboard.generalPasteboard()
        if self.cleaning or not source.types():
            return False
        if not any(copied):
            self.alert("Parda could not clean this", "It is not a text, a picture or a file. The clipboard still holds the original.", "OK")
            return False
        if not self.engine.running:
            self.alert("Nothing was cleaned", "Parda has stopped. The clipboard still holds the original.", "OK")
            return False
        self.cleaning, before = True, board.changeCount()

        def done(cleaned, error):
            self.cleaning = False
            if error:
                log.warning("could not make a clean copy: %s", type(error).__name__)
                why = str(error) if isinstance(error, (Unreadable, proxy.Blocked)) else "something went wrong"
                self.alert("Parda could not clean this", f"{why[0].upper()}{why[1:].rstrip('.')}.\n\n"
                           "Do not paste it: the clipboard still holds what was there before.", "OK")
            elif board.changeCount() != before:
                self.alert("Nothing was cleaned", "You copied something else in the meantime. The clipboard holds that, and it was not checked.", "OK")
            else:
                clipboard.write(board, cleaned[0])
                self.show_result("Paste now", f"The clean copy is ready to paste. Private values hidden: {sum(cleaned[1].values())}.")
        self.engine.start_job(clipboard.clean(self.parda, copied, self.clean_folder), done)
        return True

    @objc.python_method
    def restore_clipboard(self):
        board = NSPasteboard.generalPasteboard()
        text, before = clipboard.read(board).text, board.changeCount()

        async def restore():
            return self.vault.restore(text)

        def done(real, error):
            if error or board.changeCount() != before:
                return
            if real == text:
                self.show_result("No fakes", "There were no fakes in the copied text.")
            else:
                clipboard.write(board, clipboard.Copied(text=real))
                self.show_result("Real again", "The copied text has its real values again. Do not paste it into a chat.")
        if text and self.engine.running:
            self.engine.start_job(restore(), done)

    @objc.python_method
    def show_result(self, word, sentence):
        self.result = time.monotonic(), State("green", word, sentence)
        self.icon.button().setTitle_(f" {word}")  # the pill is only there in Claude and ChatGPT
        AppHelper.callLater(SHOW_RESULT, self.icon.button().setTitle_, "")

    @objc.python_method
    def add_word(self):
        field = NSTextField.alloc().initWithFrame_(((0, 0), (260, 24)))
        if self.alert("Always hide a word", "For example a project or client name. Capital letters do not matter.", "Hide it", "Cancel", field):
            word = field.stringValue().strip()
            if len(word) < 3:
                self.alert("That is too short", "Please use at least 3 letters.", "OK")
            else:
                self.engine.do(self.parda.always_hide, word)

    @objc.python_method
    def import_env(self):
        chooser = NSOpenPanel.openPanel()
        chooser.setShowsHiddenFiles_(True)
        chooser.setMessage_("Choose a .env file. Its private values will be hidden wherever they appear.")
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if chooser.runModal():
            path = chooser.URL().path()

            def work():
                result = self.vault.import_env(path)
                self.parda.start_over()
                text = "\n".join(f"{name}: {what}" for name, what in result.items()) or "There were no values in this file."
                AppHelper.callAfter(self.alert, "What Parda will do with each value", text, "OK")
            self.engine.do(work)

    @objc.python_method
    def quit(self):
        if self.alert("Quit Parda?", "Claude Code and Codex cannot send anything until you open Parda again. "
                      "To use them without Parda, run: parda uninstall", "Quit", "Cancel"):
            NSApplication.sharedApplication().terminate_(None)

    @objc.python_method
    def alert(self, title, text, yes, no=None, field=None):
        box = NSAlert.alloc().init()
        box.setMessageText_(title)
        box.setInformativeText_(text)
        box.addButtonWithTitle_(yes)
        if no:
            box.addButtonWithTitle_(no)
        if field:
            box.setAccessoryView_(field)
            box.window().setInitialFirstResponder_(field)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        return box.runModal() == NSAlertFirstButtonReturn

    # ---- The menu ----

    @objc.python_method
    def build_menu(self, headline):
        level = self.parda.level
        recent = list({fake: kind for kind, fake in list(self.parda.hidden) if fake}.items())[-8:]
        rows = []
        for fake, kind in reversed(recent):
            real = self.vault.restore(fake)
            rows.append(menu_item(f"{kind}: {shorten(real)}", submenu=menu([
                menu_item(f"The model sees: {fake[:60]}"),
                menu_item("Never hide this value", lambda real=real: self.engine.do(self.parda.never_hide, real))])))
        items = [menu_item(headline), None,
                 menu_item("Hide private info", self.switch, self.parda.on), None,
                 menu_item("What to hide"),
                 *(menu_item(text, lambda name=name: self.choose_level(name), name == level) for name, text in LEVELS),
                 self.ai_item(level),
                 menu_item("In pictures and PDFs, show", submenu=menu([
                     menu_item(text, lambda fakes=fakes: self.choose_look(fakes), fakes == self.parda.fakes_in_files) for fakes, text in IN_PICTURES])), None,
                 menu_item("For the Chat tab and websites"),
                 menu_item("Clean what I copied  ⌃⌥C", self.clean_clipboard),
                 menu_item("Put real values back into copied text  ⌃⌥V", self.restore_clipboard), None,
                 menu_item("Hidden recently" if rows else "Nothing hidden yet"), *rows, None,
                 menu_item("Always hide a word…", self.add_word), menu_item("Hide the values of a .env file…", self.import_env)]
        if any(self.parda.refused_files()):
            items.append(menu_item("Ask again about removed files", lambda: self.engine.do(self.parda.ask_again)))
        if not mic.is_allowed():
            items += [None, menu_item("Let the pill find the mic…", mic.ask_permission)]
        return menu([*items, None, menu_item("Quit Parda", self.quit)])

    @objc.python_method
    def ai_item(self, level):
        if self.ai_progress is not None:
            return menu_item(f"Downloading the AI models: {self.ai_progress:.0%}")
        if level == "secrets":
            return menu_item("Names and addresses are not hidden at this level")
        return menu_item("Names and addresses too, found by AI" + ("" if ai_ready(self.ai_folder) else "…"), self.switch_ai, bool(self.parda.ai))

    def openMenu_(self, _):
        self.icon.popUpStatusItemMenu_(self.build_menu(self.shown.sentence))

    @objc.python_method
    def open_pill_menu(self):
        self.build_menu(self.pill.state.sentence).popUpMenuPositioningItem_atLocation_inView_(None, (0, PILL[1] + 4), self.pill)


def main(home, folder, key):
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = App.alloc().init().set_up(home, folder, key)
    app.setDelegate_(delegate)
    AppHelper.runEventLoop(installInterrupt=True)
