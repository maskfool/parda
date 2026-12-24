"""Every value here is made up."""
import base64
import json
import random
import re
import subprocess

import pytest

from parda import detect
from parda.vault import ENCODED_NOTICE, Vault, VaultError
from tests.test_detect import AADHAAR, BODY, CARD

KEY = bytes(range(32))
CHAT = f"""DB_PASSWORD=Tr0ub4dor&3
OPENAI_API_KEY=sk-{"proj-" + BODY}
url postgres://app:s3cr#t!x@db.host:5432/main
Priya <priya.canary@realmail.co.in>, priya92@gmail.com, pay priya@okhdfcbank
call +91 98123 45670, aadhaar {AADHAAR}, card {CARD}, PAN QWEPK4821M, IFSC HDFC0004821
account no 50100482913377, GSTIN 27QWEPK4821M1Z5, cvv 419
-----BEGIN PRIVATE KEY-----
{BODY}{BODY[:28]}
{BODY[:22]}==
-----END PRIVATE KEY-----
"""


@pytest.fixture
def vault():
    return Vault(KEY)


def private_values(text):
    return [text[f.start:f.end] for f in detect.find(text)]


def test_nothing_private_is_left_and_everything_comes_back(vault):
    masked, used = vault.mask(CHAT)
    assert len(used) == len(private_values(CHAT)) == 16
    for value in private_values(CHAT):
        assert value not in masked
    assert vault.restore(masked) == CHAT


def test_same_fakes_every_time(vault):
    masked, _ = vault.mask(CHAT)
    assert vault.mask(CHAT)[0] == masked
    assert Vault(KEY).mask(CHAT)[0] == masked  # even if the saved pairs are lost
    assert Vault(bytes(32)).mask(CHAT)[0] != masked  # but another Mac gets other fakes


def test_fakes_are_never_masked_again(vault):
    masked, _ = vault.mask(CHAT)
    assert vault.mask(masked) == (masked, [])
    assert vault.restore(vault.mask(masked + "\npassword: n3w-one")[0]) == CHAT + "\npassword: n3w-one"


def test_shapes(vault):
    def fake(text):
        return vault.mask(text)[0]

    assert re.fullmatch(r"sk-proj-\w{36}", fake("sk-" + "proj-" + BODY))
    assert re.fullmatch(r"user\w{10}@[a-z]{10}\.co\.in", fake("priya.canary@realmail.co.in"))
    assert re.fullmatch(r"user\w{10}@gmail\.com", fake("priya92@gmail.com"))
    assert re.fullmatch(r"\+91 9\d{4} \d{5}", fake("+91 98123 45670"))
    assert re.fullmatch(r"[A-Z]{3}P[A-Z]\d{4}[A-Z]", fake("QWEPK4821M"))
    assert re.fullmatch(r"HDFC0\d{6}", fake("HDFC0004821"))
    assert re.fullmatch(r"password: [A-Z][a-z]\d[a-z]{2}\d[a-z]{3}&\d\w*", fake("password: Tr0ub4dor&3"))
    assert not detect.luhn_ok(fake(CARD)) and not detect.verhoeff_ok(fake(AADHAAR))
    assert fake(CARD)[0] == CARD[0] and len(fake(CARD)) == 16


def test_one_number_written_many_ways(vault):
    masked = vault.mask("+91 98123 45670 / 9812345670 / 98123-45670 / 981-234-5670")[0]
    assert len({detect.digits(n)[-10:] for n in masked.split(" / ")}) == 1
    core = detect.digits(masked)[-10:]
    assert vault.restore(f"{core[:3]} {core[3:6]} {core[6:]}") == "981 234 5670"  # the model changed the spacing


def test_password_is_hidden_later_without_its_label(vault):
    vault.mask("DB_PASSWORD=CanaryPass!2026\nPIN: 4821\nDB_USER_PASSWORD=postgres")
    masked, _ = vault.mask("echo CanaryPass!2026; port 4821; postgres is running")
    assert "CanaryPass" not in masked
    assert "port 4821; postgres is running" in masked  # short or everyday words only next to their label


def test_parts_of_a_fake_email_come_back(vault):
    fake = vault.mask("priya.canary@realmail.co.in")[0]
    name, domain = fake.split("@")
    assert vault.restore(f"{name} at {domain}") == "priya.canary at realmail.co.in"


def test_value_that_already_contains_a_fake(vault):
    fake = vault.mask("password: hunter2xyz")[0].split(": ")[1]
    masked = vault.mask(f"password: {fake}#9")[0]
    assert fake not in masked
    assert vault.restore(masked) == "password: hunter2xyz#9"


def test_switched_off_only_hides_old_values(vault):
    vault.mask("mail priya.canary@realmail.in, pass: ab12cd")
    masked, used = vault.mask("priya.canary@realmail.in new@realmail.in pass: ab12cd", new=False)
    assert len(used) == 2 and "new@realmail.in" in masked and "priya" not in masked


def test_lower_level_keeps_old_values_hidden(vault):
    vault.mask("priya.canary@realmail.in")
    masked, _ = vault.mask("priya.canary@realmail.in new@realmail.in pass: ab12cd", level="secrets")
    assert "priya" not in masked and "new@realmail.in" in masked and "ab12cd" not in masked


def test_own_lists(vault):
    vault.always, vault.never = ["Acme Labs"], ["me@corp.in"]
    masked, _ = vault.mask("Acme Labs, ACME LABS, me@corp.in")
    first, second, mail = masked.split(", ")
    assert mail == "me@corp.in" and first.upper() == second and "ACME" not in second


def test_env_import(vault, tmp_path):
    env = tmp_path / ".env"
    env.write_text("NODE_ENV=production\nPORT=3000\nDB_PASSWORD=postgres\n"
                   f"export APP_SECRET='tiger-moon-river'\nDATABASE_URL=postgres://app:Riv3r!moon@db/main\nBLOB={BODY}\n")
    assert vault.import_env(env) == {
        "NODE_ENV": "not private", "PORT": "not private", "DB_PASSWORD": "hidden next to its name",
        "APP_SECRET": "hidden everywhere", "DATABASE_URL": "hidden everywhere", "BLOB": "hidden everywhere"}
    masked, _ = vault.mask(f"production logs: tiger-moon-river {BODY} Riv3r!moon")
    assert masked.startswith("production logs: ")
    assert not any(v in masked for v in ("tiger", BODY, "moon"))


def test_saved_file(tmp_path):
    path = tmp_path / "Parda" / "vault"
    vault = Vault(KEY, path)
    masked, _ = vault.mask(CHAT)
    vault.save_new_pairs()
    stored = path.read_bytes()
    assert not any(v.encode() in stored for v in private_values(CHAT))
    assert path.stat().st_mode & 0o777 == 0o600
    assert Vault(KEY, path).restore(masked) == CHAT

    with pytest.raises(VaultError):
        Vault(bytes(32), path)
    path.write_bytes(stored[:-1] + bytes([stored[-1] ^ 1]))
    with pytest.raises(VaultError):
        Vault(KEY, path)


def test_old_pairs_are_forgotten(tmp_path):
    vault = Vault(KEY, tmp_path / "vault")
    masked, _ = vault.mask("password: hunter2xyz")
    for pair in vault._pairs.values():
        pair[2] -= 31
    vault.save()
    assert Vault(KEY, tmp_path / "vault").restore(masked) == masked


def test_many_random_values_in_many_places(vault):
    rng = random.Random(11)

    def some(letters, n):
        return "".join(rng.choices(letters, k=n))

    letters, digits = "abcdefghijkmnpqrstuvwxyz", "123456789"
    makers = [  # (made-up value, places it could appear)
        (lambda: f"{some(letters, 6)}.{some(letters, 5)}@{some(letters, 7)}.{rng.choice(['in', 'com', 'co.in', 'org'])}",
         ["{}", "<{}>", "to={}&x=1", '"email":"{}"', "{},x", "mailto:{}", "{}."]),
        (lambda: rng.choice("6789") + some(digits, 9), ["{}", "+91{}", "+91-{}", "0{}", "tel:{}", "'{}'", "{}, "]),
        (lambda: some(letters, 4) + rng.choice("@#!%&") + some(digits, 3) + some(letters.upper(), 2),
         ["PASSWORD={}", "password: {}", '"dbPassword": "{}"', "password is {}", "password {} hai", "ftp://me:{}@h.in/x",
          "<password>{}</password>", "--password {}", "| password | {} |"]),
        (lambda: "ghp_" + some(letters + letters.upper() + digits, 36), ["{}", "https://{}@github.com/a/b", "'{}'", "x={}"]),
        (lambda: some(letters.upper(), 3) + "P" + some(letters.upper(), 1) + some(digits, 4) + some(letters.upper(), 1),
         ["{}", "PAN:{}", "({})"]),
    ]
    for _ in range(2000):
        make, places = rng.choice(makers)
        value, place = make(), rng.choice(places)
        text = f"{some(letters, 5)}\n{place.format(value)}\n{some(letters, 5)}"
        masked, _ = vault.mask(text)
        assert value not in masked, place
        assert vault.restore(masked) == text
        assert vault.mask(masked)[0] == masked


SECRET = "Tiger@Moon2291"


def test_json_fields(vault):
    assert vault.mask("sunflower", label="db_password")[0] != "sunflower"
    assert vault.mask("50100482913377", label="accountNumber")[1][0][0] == "bank account"
    assert vault.mask("sunflower", label="colour") == ("sunflower", [])
    odd = 'ti"ger\\moon7'
    masked, _ = vault.mask(odd, label="password")
    assert vault.restore(masked) == odd and "ger" not in masked


def test_quotes_inside_a_password(vault):
    text = json.dumps({"password": 'ab"cd9!efgh'})
    masked, _ = vault.mask(text)
    fake = json.loads(masked)["password"]
    assert "cd9" not in masked and vault.restore(masked) == text
    assert vault.restore(f"login {fake}") == 'login ab"cd9!efgh'  # the model uses the plain form
    assert json.loads(vault.restore(json.dumps({"command": f"login {fake}"}), in_json=True))["command"] == 'login ab"cd9!efgh'


@pytest.mark.parametrize("width", [0, 76])
def test_base64_and_hex(vault, width):
    plain = "# settings\n" + "x=1\n" * 20 + f"DB_PASSWORD={SECRET}\n"
    for encoded, decode in ((base64.b64encode(plain.encode()).decode(), base64.b64decode), (plain.encode().hex(), bytes.fromhex)):
        text = "\n".join(encoded[i:i + width] for i in range(0, len(encoded), width)) if width else encoded
        masked, used = vault.mask(f"out:\n{text}\ndone")
        inner = decode("".join(masked.split("\n")[1:-1])).decode()
        assert used and SECRET not in inner
        assert vault.restore(inner) == plain and vault.restore(masked) == f"out:\n{text}\ndone"


@pytest.mark.parametrize("command", ["xxd", "hexdump", "hexdump -C", "od", "od -c", "od -An -tx1", "od -tx1", "xxd -p"])
def test_dumps(vault, command):
    dump = subprocess.run(command.split(), input=f"PORT=1\nDB_PASSWORD={SECRET}\nA=b\n".encode(), capture_output=True).stdout.decode()
    masked, used = vault.mask(f"output:\n{dump}")
    assert used and (masked == ENCODED_NOTICE or command == "xxd -p"), dump
    harmless = subprocess.run(command.split(), input=b"PORT=1\nCOLOUR=blue and green\nA=b\n", capture_output=True).stdout.decode()
    assert vault.mask(harmless) == (harmless, [])


def test_spaced_out_and_web_address_copies(vault):
    vault.mask(f"password: {SECRET}")
    assert vault.mask("letters: " + " ".join(SECRET))[0] == ENCODED_NOTICE
    assert "Tiger" not in vault.mask("https://x.in/?q=Tiger%40Moon2291&a=1")[0]


def test_unfinished(vault):
    fake = vault.mask("priya.canary@realmail.in")[0]
    for i in range(1, len(fake)):
        assert vault.unfinished("hello " + fake[:i]) >= i or fake[:i] == fake.split("@")[0]
    assert vault.unfinished("hello " + fake) == 0 and vault.unfinished("hello there") == 0


def test_look_remembers_nothing(vault):
    assert vault.look(f"DB_PASSWORD={SECRET}") == [("password", SECRET)]
    assert vault.mask(SECRET, new=False) == (SECRET, [])
