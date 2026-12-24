"""Names and addresses. Most of this runs with a pretend AI, so no models are needed. All people are made up."""
import hashlib
import http.server
import json
import random
import threading

import pytest

from parda import detect
from parda.vault import Vault
from parda.words import CITIES, FAKE_NAMES
from tests.test_proxy import KEY, fresh, proxy  # noqa: F401  (pytest looks these up by name)

try:
    from parda import names
except ImportError:
    names = None
needs_ai_part = pytest.mark.skipif(names is None, reason="the AI part is not installed")

ADDRESS = "Flat 402, Shanti Residency, 5th Cross, Indiranagar, Bengaluru 560038"


class PretendAI:
    """Finds the words it was told about."""

    def __init__(self, **kinds):
        self.kinds, self.read = kinds, []

    def find(self, text):
        self.read.append(text)
        return [(i, i + len(value), kind) for kind, values in self.kinds.items() for value in values for i in detect.positions(text, value)]

    def rest(self):
        pass


def learn(vault, text, **kinds):
    vault.learn(text, PretendAI(**kinds).find(text))
    return vault.mask(text)[0]


@pytest.fixture
def vault():
    return Vault(KEY)


# ---- The vault ----

def test_names_and_addresses_are_hidden_and_come_back(vault):
    text = f"I'm Priya Sharma, I live at {ADDRESS}. Priya's cousin is Rose Miller."
    masked = learn(vault, text, name=["Priya Sharma", "Rose Miller"], address=[ADDRESS])
    for word in ("Priya", "Sharma", "Rose", "Miller", "Shanti", "Indiranagar"):
        assert word not in masked
    assert "Flat 402" in masked and "Bengaluru 560038" in masked  # says little without the rest, and stays right in the reply
    assert vault.restore(masked) == text and vault.mask(masked) == (masked, [])


def test_a_known_name_is_hidden_in_later_texts_without_the_ai(vault):
    learn(vault, "I'm Priya Sharma", name=["Priya Sharma"])
    for text in ("ask priya about it", "PRIYA SHARMA", "Priya's laptop", "cc Mr.Sharma", '{"text": "hi\\nPriya"}', "author = 'Priya Sharma'"):
        masked = vault.mask(text)[0]
        assert "priya" not in masked.lower() and "sharma" not in masked.lower() and vault.restore(masked) == text


@pytest.mark.parametrize("text", ["cd /Users/priya/code", "priya_id = 4", "import priya.models", "npm i priya-utils", "@priya", "Priyanka"])
def test_names_inside_code_are_left_alone(vault, text):
    learn(vault, "ask Priya", name=["Priya"])
    assert vault.mask(text)[0] == text


def test_a_first_name_alone_comes_back(vault):
    first, last = learn(vault, "Priya Sharma", name=["Priya Sharma"]).split()
    assert vault.restore(f"Dear {first},\n{first.upper()} {last}, {first.lower()}'s") == "Dear Priya,\nPRIYA Sharma, priya's"


def test_a_reply_that_writes_the_address_in_its_own_way_is_right(vault):
    masked = learn(vault, ADDRESS, address=[ADDRESS])
    assert vault.restore(masked.replace(", ", "\n").upper()) == ADDRESS.replace(", ", "\n").upper()


def test_normal_words_are_only_hidden_where_the_ai_saw_a_person(vault):
    learn(vault, "Will Young met Claude Shannon and Paris Joshi", name=["Will Young", "Claude Shannon", "Paris Joshi"])
    text = "Will you ask Claude about young startups in Paris?"
    assert vault.mask(text)[0] == text
    assert "Will Young" not in vault.mask("From Will Young")[0]


def test_a_word_mistaken_for_a_name_does_little_harm(vault):
    learn(vault, "Truncate the table", name=["Truncate"])
    assert vault.mask("please truncate it")[0] == "please truncate it"


def test_a_phone_number_inside_an_address_is_hidden_too(vault):
    text = "17 Church Road, Leeds LS6 2AB, call +91 98123 45670 or priya@realmail.in"
    masked = learn(vault, text, address=[text])
    for private in ("Church", "2AB", "98123", "45670", "priya"):
        assert private not in masked
    assert vault.restore(masked) == text


def test_hindi_names(vault):
    text = "नमस्ते लक्ष्मी जोशी, लक्ष्मी कैसी हो"
    masked = learn(vault, text, name=["लक्ष्मी जोशी", "लक्ष्मी"])
    assert "लक्ष्मी" not in masked and "जोशी" not in masked and vault.restore(masked) == text
    learn(vault, "कृपया बताओ", name=["कृपया"])  # "please", mistaken for a name
    assert vault.mask("हाँ, कृपया")[0] == "हाँ, कृपया"


def test_an_address_that_says_nothing_is_left_alone(vault):
    assert learn(vault, "Flat 402, Second Floor", address=["Flat 402, Second Floor"]) == "Flat 402, Second Floor"


def test_never_hide_works_for_names(vault):
    vault.never.append("Priya Sharma")
    assert learn(vault, "Priya Sharma met Rohan Mehta", name=["Priya Sharma", "Rohan Mehta"]).startswith("Priya Sharma met ")


def test_names_are_still_known_after_a_restart(tmp_path):
    text = f"Will Young, {ADDRESS}, and Priya"
    before = Vault(KEY, tmp_path / "vault")
    masked = learn(before, text, name=["Will Young", "Priya"], address=[ADDRESS])
    before.save_new_pairs()
    after = Vault(KEY, tmp_path / "vault")
    assert after.mask(text)[0] == masked and after.restore(masked) == text and after.mask("hi priya")[0] == before.mask("hi priya")[0]
    assert b"Priya" not in (tmp_path / "vault").read_bytes()


def test_many_random_people(vault):
    rng = random.Random(7)
    parts = [["".join(rng.choices("aeioukrstnmldpg", k=rng.randint(3, 9))).capitalize() for _ in range(300)] for _ in range(2)]
    fakes = set()
    for _ in range(400):
        name = " ".join(rng.choice(part) for part in parts)
        text = f"{name} wrote: ask {name.split()[0]}, {rng.randint(1, 99)} {name.split()[1]} Street, {rng.choice(sorted(CITIES)).title()}. Then ship it."
        masked = learn(vault, text, name=[name])
        assert vault.mask(text)[0] == masked and vault.restore(masked) == text
        fakes.add(vault.mask(name)[0])
    assert not any(any(real.lower() == word for real in (*parts[0], *parts[1])) for fake in fakes for word in fake.lower().split())


def test_fake_names_are_never_real_words():
    words = {word.lower() for word in open("/usr/share/dict/words").read().split()}
    assert not {a + b + c for a in FAKE_NAMES[0] for b in FAKE_NAMES[1] for c in FAKE_NAMES[2]} & words


# ---- The proxy ----

def names_received(proxy):
    return [name for name in ("Priya", "Rohan", "Indiranagar") if name.encode() in proxy.received]


@pytest.fixture
def ai(proxy):
    proxy.parda.ai = PretendAI(name=["Priya Sharma", "Priya", "Rohan"], address=[ADDRESS])
    return proxy.parda.ai


def test_names_do_not_leave_and_come_back(proxy, ai):
    proxy.server.reply = lambda path, body: ("application/json", json.dumps({"content": [{"type": "text", "text": "Hi " + json.loads(body)["messages"][0]["content"]}]}).encode())
    _, reply = proxy.post({"messages": [{"role": "user", "content": f"Priya Sharma, {ADDRESS}"}]})
    assert not names_received(proxy) and json.loads(reply)["content"][0]["text"] == f"Hi Priya Sharma, {ADDRESS}"


def test_codex_and_tool_results_are_read_too(proxy, ai):
    proxy.post({"input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "I am Rohan"}]}]}, "/backend-api/codex/responses")
    assert not names_received(proxy)
    proxy.post({"input": [{"type": "function_call", "call_id": "c", "name": "shell", "arguments": "{}"},
                          {"type": "function_call_output", "call_id": "c", "output": "from Priya"}]}, "/backend-api/codex/responses")
    assert not names_received(proxy)
    proxy.post({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [{"type": "text", "text": "to Rohan"}]}]}]})
    assert not names_received(proxy) and len(ai.read) == 3


def test_only_new_messages_are_read_and_old_ones_stay_the_same(proxy, ai):
    chat = [{"role": "system", "content": "You are helpful"}, {"role": "user", "content": "old news"}, {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "I am Priya"}]
    proxy.post({"system": "Be nice", "messages": chat})
    first = json.loads(proxy.received)["messages"]
    chat += [{"role": "assistant", "content": "Hello Priya"}, {"role": "user", "content": "now ask Rohan"}]
    proxy.post({"system": "Be nice", "messages": chat})
    assert ai.read == ["I am Priya", "now ask Rohan"]
    assert json.loads(proxy.received)["messages"][:4] == first and not names_received(proxy)
    proxy.parda.set_level(False, "personal")  # switched off: what was hidden stays hidden, and nothing new is read
    proxy.post({"messages": [*chat, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "hello Priya"}]})
    assert json.loads(proxy.received)["messages"][:4] == first and not names_received(proxy) and len(ai.read) == 2


def test_nothing_is_sent_when_the_ai_fails(proxy, monkeypatch):
    proxy.parda.ai = PretendAI(name=["Priya"])
    monkeypatch.setattr(proxy.parda.ai, "find", lambda text: 1 / 0)
    status, reply = proxy.post({"messages": [{"role": "user", "content": "I am Priya"}]})
    assert status == 400 and b"AI check failed" in reply and not proxy.server.seen


def test_the_ai_rests_at_the_lowest_level(proxy, ai):
    proxy.parda.set_level(True, "secrets")
    proxy.post({"messages": [{"role": "user", "content": "I am Priya"}]})
    assert names_received(proxy) == ["Priya"] and not ai.read


# ---- names.py, without its models ----

@needs_ai_part
def test_code_and_logs_are_not_read():
    text = ("Hi, please fix this for Priya:\n\n     1\tdef total(items):\n     2\t    return sum(items)\nconst a = {\n"
            "2026-12-24 10:22:31 INFO user logged in\n-rw-r--r--  1 priya staff 20 Dec 24 a.py\nsrc/app/main.py\nFrom: Priya Sharma <p@realmail.in>\nThanks")
    assert [text[a:b] for a, b in names.prose_lines(text)] == ["Hi, please fix this for Priya:", "From: Priya Sharma <p@realmail.in>", "Thanks"]


@needs_ai_part
@pytest.mark.parametrize("text, guess, kind, kept", [
    ("yaar Rohan ko bolo", "yaar Rohan ko", "name", "Rohan"), ("ask Claude", "Claude", "name", None), ("the angry_turing box", "angry", "name", None),
    ("in Pune,", "Pune,", "name", None), ("Meet Al-Sayed", "Al-Say", "name", "Al-Sayed"), ("I live at 17 Harrow Lane", "I live at", "address", None),
    ("at 17 Harrow Lane, Leeds.", "17 Harrow Lane, Leeds.", "address", "17 Harrow Lane, Leeds"), ("a DataFrame here", "DataFrame", "name", None),
    ("1,Priya Sharma,Pune,4", ",Priya Sharma,Pune,4", "name", "Priya Sharma"), ("His address: 8 Tollgate Lane.", "His address: 8 Tollgate Lane.", "address", "8 Tollgate Lane"),
    ("Ann McDonald", "Ann McDonald", "name", "Ann McDonald"), ("मेरा नाम लक्ष्मी है", "लक्ष्मी है", "name", "लक्ष्मी")])
def test_guesses_are_cleaned(text, guess, kind, kept):
    at = text.index(guess)
    assert [text[a:b] for a, b, _ in names.clean(text, [names.Guess(at, at + len(guess), kind, 0.9)])] == ([kept] if kept else [])


@needs_ai_part
def test_guesses_point_to_the_right_place_when_lines_are_skipped():
    class Model:
        def find(self, text):
            return [names.Guess(i, i + 5, "name", 0.9) for i in detect.positions(text, "Priya")]
    text = "Dear Priya\nx = call(1)\nand Priya too\n"
    assert [text[g.start:g.end] for g in names.Finder("nowhere")._guess(Model(), text, names.prose_lines(text))] == ["Priya", "Priya"]


@needs_ai_part
def test_download_checks_every_file(tmp_path, monkeypatch):
    class Files(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"good" if self.path == "/good" else b"evil")

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    good, url = hashlib.sha256(b"good").hexdigest(), f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(names, "FILES", [("a/one", url + "/good", 4, good)])
    shares = []
    assert not names.is_downloaded(tmp_path)
    names.download(tmp_path, shares.append)
    assert names.is_downloaded(tmp_path) and shares[-1] == 1
    monkeypatch.setattr(names, "FILES", [("a/one", url + "/good", 4, good), ("a/two", url + "/evil", 4, good)])
    with pytest.raises(ValueError):
        names.download(tmp_path)
    assert [file.name for file in (tmp_path / "a").iterdir()] == ["one"]


def test_a_name_on_its_own_line_is_not_taken_for_code(vault):
    text = "The keys are with me.\n\nCheers\nSenthil Saxena\n+91 75404 19007"
    masked = learn(vault, text, name=["Senthil Saxena"])
    assert "Senthil" not in masked and "Saxena" not in masked and vault.restore(masked) == text
    assert not detect.in_identifier("Cheers\nPriya\nthanks", 7, 12)
    assert detect.in_identifier("/Users/priya/x", 7, 12) and detect.in_identifier("priya_id", 0, 5)


@pytest.mark.parametrize("address, hidden, stays", [
    ("House 221, Sector 15-A, Chandigarh 160015", ["15-A", "15"], ["House 221", "Sector", "Chandigarh 160015"]),
    ("No. 27, 3rd Cross, 5th Main, Bengaluru 560003", ["3rd", "5th"], ["No. 27", "Cross", "Bengaluru 560003"]),
    ("Flat 9, Block 4, Phase 2, Gurugram", ["Block 4", "Phase 2"], ["Flat 9", "Gurugram"]),
    ("H-1/88, Sector 52, Gurugram 122003", ["52"], ["H-1/88, Sector", "Gurugram 122003"]),
    ("House 1190, Phase 3B2, Mohali", ["3B2"], ["House 1190, Phase", "Mohali"]),
])
def test_an_address_of_only_numbers_is_hidden(vault, address, hidden, stays):
    text = f"I live at {address}. Is there a gym?"
    masked = learn(vault, text, address=[address])
    sent = masked.replace("160015", "").replace("560003", "")
    assert not any(part in sent for part in hidden) and all(part in masked for part in stays)
    assert vault.restore(masked) == text and vault.mask(text)[0] == masked
    for part in masked.removeprefix("I live at ").split(". Is")[0].split(", "):  # the reply may use only a part of it
        assert vault.restore(part) in address
    assert vault.restore("a sector, a 2 and a cross") == "a sector, a 2 and a cross"


def test_which_lines_of_code_are_read():
    pytest.importorskip("numpy")
    from parda.names import prose_lines
    code = "def pay(user):\n    log(\"Parda could not read This File\")\n    return user.total()\n"
    assert prose_lines(code) == []
    for line in ("INSERT INTO people VALUES ('Priya Sharma', 4);", "send(to=\"17 Harrow Lane, Leeds\");",
                 "street = \"Willow Barn, Station Road, Whitby YO21 1YN\"", "street = \"4 Rua das Flores, 2nd floor, 4050-262 Porto\""):
        text = code + line
        assert [text[a:b] for a, b in prose_lines(text)] == [line]
