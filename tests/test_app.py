"""The parts of the app that work without a screen."""
import asyncio
import socket
import time
from types import SimpleNamespace

import pytest
from Foundation import NSPoint
from PyObjCTools import AppHelper

from parda import app, mic, proxy
from parda.install import certificate_password, make_certificate
from parda.proxy import Parda
from parda.vault import Vault

KEY = bytes(range(32))


@pytest.mark.parametrize("situation, colour", [
    (dict(), "green"), (dict(on=False), "grey"), (dict(waiting=[1]), "amber"), (dict(problems=["x"]), "red"),
    (dict(running=False), "red"), (dict(running=False, starting=True), "grey"),
    (dict(on=False, running=False), "red"), (dict(waiting=[1], problems=["x"]), "amber")])
def test_colours(situation, colour):
    assert app.current_state(**{"running": True, "starting": False, "waiting": [], "on": True, "problems": [], **situation}).colour == colour


@pytest.mark.parametrize("address, covered", [
    ("https://claude.ai/epitaxy/local_2f1c", True), ("https://claude.ai/code/local_2f1c", True), ("https://claude.ai/epitaxy", None),
    ("https://claude.ai/epitaxy/session_01Ab", False), ("https://claude.ai/chat/2f1c", False), ("https://claude.ai/new", False),
    ("https://claude.ai/", False), ("None", False)])
def test_only_local_code_sessions_look_safe(address, covered):
    on = app.current_state(True, False, [], True, [])
    assert mic.is_covered(address) is covered
    shown = app.for_tab(on, covered)
    assert (shown.colour, shown.word) == {True: ("green", "On"), None: ("green", "Code: on"), False: ("red", "Not here")}[covered]


def test_the_pill_goes_left_of_the_model_name(monkeypatch):
    """Places from a real Claude window: the mic, then the menus of the row below it and of the page."""
    monkeypatch.setattr(mic, "_place", lambda menu: menu)
    model, effort, files, other_page = (1119, 924, 110, 24), (1233, 924, 24, 24), (509, 924, 73, 24), (1130, 200, 90, 24)
    assert mic._model_menu((1195, 880, 28, 28), [files, other_page, effort, model]) == model
    assert mic._model_menu((1195, 880, 28, 28), [files, other_page]) is None and mic._model_menu(None, [model]) is None


def test_recent_values_are_shortened():
    assert app.shorten("priya.canary@realmail.in") == "pri…in" and app.shorten("Tiger1") == "T…"


def wait_for(condition, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_the_proxy_starts_again_after_a_crash(tmp_path, monkeypatch):
    make_certificate(tmp_path, certificate_password(KEY))
    ports = []
    for _ in range(2):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            ports.append(free.getsockname()[1])
    monkeypatch.setattr(proxy, "CLAUDE_PORT", ports[0]), monkeypatch.setattr(proxy, "CODEX_PORT", ports[1])
    monkeypatch.setattr(app, "RESTART_AFTER", 0)
    engine = app.Engine(Parda(Vault(KEY)), tmp_path, certificate_password(KEY))
    engine.start()
    assert wait_for(lambda: engine.running)
    engine.do(engine.parda.set_level, False, "strict")
    assert wait_for(lambda: (engine.parda.on, engine.parda.level) == (False, "strict"))
    for task in asyncio.all_tasks(engine.loop):
        engine.loop.call_soon_threadsafe(task.cancel)
    assert wait_for(lambda: not engine.running)
    for port in (ports[0], ports[0], ports[1]):  # another program takes one of the ports, and still has it at the next try
        with socket.create_server(("127.0.0.1", port)):
            engine.keep_running()
            assert wait_for(lambda: not engine.thread.is_alive()) and not engine.parda.ready.is_set() and engine.port_taken
    assert str(ports[0]) in app.current_state(engine.running, False, [], True, [], engine.port_taken).sentence
    engine.keep_running()
    assert wait_for(lambda: engine.running)


def test_no_answer_means_no(monkeypatch):
    calls = []
    monkeypatch.setattr(AppHelper, "callAfter", lambda work, entry: calls.append((work, entry)))
    monkeypatch.setattr(app, "WAIT_FOR_ANSWER", 0.1)
    window = app.App.alloc().init()
    window.questions = []
    assert asyncio.run(window.ask("Send this?")) is False
    assert len(calls) == 2 and calls[0][1] is calls[1][1]  # shown, then taken away

    async def answered():
        asking = asyncio.ensure_future(window.ask("Send this?"))
        await asyncio.sleep(0.02)
        calls[-1][1][3](True), calls[-1][1][3](False)  # only the first click counts
        return await asking
    assert asyncio.run(answered()) is True


class Mouse:
    def __init__(self, x, y):
        self.at = NSPoint(x, y)

    def locationInWindow(self):
        return self.at


def test_the_pill_tells_a_click_from_a_drag():
    pill, calls = app.Pill.alloc().initWithFrame_(((0, 0), app.PILL)), []
    window = app.floating_window(app.PILL, app.NSWindowStyleMaskBorderless)
    window.setContentView_(pill)
    window.setFrameOrigin_((100, 100))
    pill.on_switch, pill.on_menu, pill.on_move = (lambda: calls.append("switch")), (lambda: calls.append("menu")), (lambda: calls.append("move"))

    def use(*points):
        pill.mouseDown_(Mouse(*points[0]))
        for point in points[1:]:
            pill.mouseDragged_(Mouse(*point))
        pill.mouseUp_(Mouse(*points[-1]))
    use((15, 12))
    use((60, 12))
    use((15, 12), (16, 13))  # a shaky hand is still a click
    assert calls == ["switch", "menu", "switch"] and window.frame().origin == (100, 100)
    use((15, 12), (45, 32))
    assert calls[3:] == ["move"] and window.frame().origin == (130, 120) and not pill.moved


@pytest.fixture
def menu_app(tmp_path, monkeypatch):
    """The app without its windows. Alerts are answered with yes and kept in shown."""
    made = app.App.alloc().init()
    made.parda, made.ai_folder, made.ai_progress = Parda(Vault(KEY)), tmp_path / "ai", None
    made.choices, made.choices_file, made.shown = {}, tmp_path / "choices.json", []
    made.engine = SimpleNamespace(do=lambda work, *values: work(*values))
    made.alert = lambda title, *rest: made.shown.append(title) or True
    monkeypatch.setattr(AppHelper, "callAfter", lambda work, *values: work(*values))
    monkeypatch.setattr(app.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    return made


def test_ai_that_is_not_installed(menu_app, monkeypatch):
    monkeypatch.setattr(app, "find_spec", lambda name: None)
    assert menu_app.ai_item("personal").title().endswith("…")
    menu_app.switch_ai()
    assert menu_app.shown == ["The AI part is not installed"] and menu_app.parda.ai is None


def test_the_ai_is_downloaded_once_and_then_switched(menu_app, monkeypatch):
    names = pytest.importorskip("parda.names")
    monkeypatch.setattr(names, "FILES", [("one", "", 4, "")])

    def download(folder, progress):
        progress(0.5)
        assert menu_app.ai_item("personal").title().endswith("50%")
        folder.mkdir()
        (folder / "one").write_bytes(b"good")
    monkeypatch.setattr(names, "download", download)
    menu_app.switch_ai()
    assert menu_app.parda.ai and menu_app.choices == {"ai": True} and menu_app.ai_item("personal").state()
    menu_app.switch_ai()
    assert menu_app.parda.ai is None and menu_app.choices == {"ai": False}
    menu_app.switch_ai()
    assert menu_app.parda.ai and len(menu_app.shown) == 1  # asked only before the download


def test_a_failed_download_changes_nothing(menu_app, monkeypatch):
    names = pytest.importorskip("parda.names")
    monkeypatch.setattr(names, "download", lambda folder, progress: 1 / 0)
    menu_app.switch_ai()
    assert menu_app.shown[-1] == "The download did not finish" and menu_app.parda.ai is None and menu_app.ai_progress is None
