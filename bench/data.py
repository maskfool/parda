"""Turns the made-up cases into test texts that know where their private values are.

Slots: {A} full name, {A1} first name, {A2} surname, {AL} and {A1L} the same in small letters, {H} a name in Hindi script,
{ADDR} an address. B and C are other people in the same text. The rest, such as {EMAIL}, is made by a function below.
"""
import hashlib
import random
import re
from pathlib import Path
from typing import NamedTuple

from bench import dev_cases, dev_cases_2, dev_cases_3, test_cases
from parda import detect

LOCKED = "9f39efef8b57b85dd73182d7c822690b47dc721c6b6e06f748b6cde85bef6f96"
LETTERS, DIGITS = "ABCDEFGHJKLMNPQRSTUVWXYZ", "0123456789"


class Private(NamedTuple):
    start: int
    end: int
    kind: str  # "name", "address", "email" ...


class Text(NamedTuple):
    text: str
    source: str  # "chat", "hinglish", "code" ...
    people: str  # whose names it holds: "indian", "western", "other", "hindi" or "none"
    private: list
    either_way: list  # places that may be hidden or not, such as the city after an address


def load(part):
    """part is "dev", "dev2" or "dev3" for tuning, or "test"."""
    cases = {"dev": dev_cases, "dev2": dev_cases_2, "dev3": dev_cases_3, "test": test_cases}[part]
    if part == "test":
        now = hashlib.sha256(Path(test_cases.__file__).read_bytes()).hexdigest()
        assert now == LOCKED, "the locked test was changed, so its results can no longer be trusted"
    pick = random.Random(f"parda {part}")
    texts = [Text(text, source, "none", [], []) for source, text in cases.HARMLESS]
    for source, template in cases.PRIVATE:
        groups = ["hindi"] * 6 if "{H" in template else ["indian"] * 6 if source == "hinglish" else \
            ["indian"] * 3 + ["western"] * 3 + ["other"] if re.search(r"\{(?:[ABC][12L]?L?|ADDR)\}", template) else ["none"] * 4
        texts += [_fill(template, source, group, cases, pick) for group in groups]
    return texts


def _fill(template, source, group, cases, pick):
    first, last = cases.PEOPLE.get(group, cases.PEOPLE["indian"])
    people = dict(zip("ABC", zip(pick.sample(first, 3), pick.sample(last, 3))))
    made, out, private, either_way, at = {}, "", [], [], 0
    for m in re.finditer(r"\{([A-Z]+\d?L?)\}", template):
        out += template[at:m.start()]
        at, slot, rest = m.end(), m[1], ""
        if slot not in made:
            made[slot] = _value(slot, people, group, cases, pick)
        value, kind = made[slot]
        if kind == "address":
            value, rest = value
        private.append(Private(len(out), len(out) + len(value), kind))
        if rest:
            either_way.append((len(out) + len(value), len(out) + len(value) + len(rest)))
        out += value + rest
    return Text(out + template[at:], source, group, private, either_way)


def _value(slot, people, group, cases, pick):
    if slot == "ADDR":
        return pick.choice(cases.ADDRESSES["indian" if group in ("indian", "hindi", "none") else "western"]), "address"
    name = people.get({"H": "A"}.get(slot[0], slot[0])) if re.fullmatch(r"[ABCH][12]?L?", slot) else None
    if name:
        value = name[0] if "1" in slot else name[1] if "2" in slot else " ".join(name)
        return value.lower() if slot.endswith("L") else value, "name"
    return MAKERS[slot](pick, people["A"])


# ---- Values with a fixed format. The rules in detect.py should find these without any AI. ----

def _some(pick, letters, count):
    return "".join(pick.choice(letters) for _ in range(count))


def _email(pick, name):
    first, last = (re.sub(r"[^a-z]", "", part.lower()) or "info" for part in name)
    local = pick.choice([f"{first}.{last}", f"{first}{pick.randint(2, 99)}", f"{first[0]}{last}", f"{last}_{first}"])
    return f"{local}@{pick.choice(['gmail.com', 'northlane.io', 'kavericrafts.in', 'outlook.com', 'mail.hollowaypartners.co.uk'])}", "email"


def _phone(pick, _):
    number = pick.choice("6789") + _some(pick, DIGITS, 9)
    return pick.choice([number, f"+91 {number[:5]} {number[5:]}", f"+91-{number}", f"0{number}", f"{number[:5]}-{number[5:]}",
                        f"+44 7{_some(pick, DIGITS, 3)} {_some(pick, DIGITS, 6)}", f"({pick.randint(201, 989)}) 555-{_some(pick, DIGITS, 4)}"]), "phone"


def _aadhaar(pick, _):
    start = pick.choice("23456789") + _some(pick, DIGITS, 10)
    number = next(start + d for d in DIGITS if detect.verhoeff_ok(start + d))
    return pick.choice([number, f"{number[:4]} {number[4:8]} {number[8:]}"]), "aadhaar"


def _card(pick, _):
    start = pick.choice(["4", "51", "55", "60"]) + _some(pick, DIGITS, 14)
    number = next(start[:15] + d for d in DIGITS if detect.luhn_ok(start[:15] + d))
    return pick.choice([number, " ".join(number[i:i + 4] for i in range(0, 16, 4))]), "card"


def _key(pick, _):
    mixed = LETTERS + LETTERS.lower() + DIGITS
    return pick.choice(["sk-proj-" + _some(pick, mixed, 48), "ghp_" + _some(pick, mixed, 36), "sk_live_" + _some(pick, mixed, 24),
                        "AKIA" + _some(pick, LETTERS + "234567", 16), "xoxb-" + _some(pick, DIGITS, 12) + "-" + _some(pick, mixed, 24)]), "api key"


def _password(pick, _):
    word = pick.choice(["Monsoon", "Tiger", "Kestrel", "Laddoo", "Bluebird", "Chai"])
    return pick.choice([f"{word}@{pick.randint(100, 9999)}", f"{word}#{pick.randint(10, 99)}!", _some(pick, LETTERS + LETTERS.lower() + DIGITS, 14)]), "password"


MAKERS = {
    "EMAIL": _email, "PHONE": _phone, "AADHAAR": _aadhaar, "CARD": _card, "KEY": _key, "PASS": _password,
    "PAN": lambda pick, _: (_some(pick, LETTERS, 3) + "P" + _some(pick, LETTERS, 1) + _some(pick, DIGITS, 4) + _some(pick, LETTERS, 1), "pan"),
    "UPI": lambda pick, name: (re.sub(r"[^a-z]", "", name[0].lower()) + _some(pick, DIGITS, 3) + pick.choice(["@okaxis", "@ybl", "@paytm"]), "upi"),
    "ACC": lambda pick, _: (_some(pick, DIGITS[1:], 1) + _some(pick, DIGITS, pick.choice([10, 12, 13])), "bank account"),
    "IFSC": lambda pick, _: (pick.choice(["HDFC", "SBIN", "ICIC", "UTIB"]) + "0" + _some(pick, DIGITS, 6), "ifsc"),
}
