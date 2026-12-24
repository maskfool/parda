"""Every value here is made up. Keys are joined from two parts so that secret scanners ignore this file."""
import base64
import json
import random

import pytest

from parda import detect

BODY = "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
HEX = "4f9a1c7be2d05836a9417cbe20f5d3816e7a"


def values(text, **options):
    return [text[f.start:f.end] for f in detect.find(text, **options)]


def kinds(text, **options):
    return [f.kind for f in detect.find(text, **options)]


def with_check_digit(body, check):
    return next(body + str(d) for d in range(10) if check(body + str(d)))


AADHAAR = with_check_digit("49381726054", detect.verhoeff_ok)
CARD = with_check_digit("453214880934127", detect.luhn_ok)


@pytest.mark.parametrize("key", [
    "sk-" + "proj-" + BODY, "sk-" + "ant-api03-" + BODY, "sk-" + BODY, "sk_" + "live_" + BODY, "rzp_" + "live_" + BODY[:14],
    "ghp_" + BODY, "ghp_" + "nXgNKuQuypiqDcuJbFcRWbafXhwdtXZkPPfz", "github_" + "pat_" + BODY, "glpat-" + BODY[:20], "AKIA" + "Q3EGR7WMX2KT5ZLP", "AIza" + BODY[:35],
    "xoxb-" + "2847561930-" + BODY[:24], "hf_" + BODY, "npm_" + BODY, "SG." + BODY[:22] + "." + BODY, "gsk_" + BODY,
    "7281934650:AA" + BODY[:33], "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiI0NzExIn0." + BODY,
])
def test_known_key_formats(key):
    assert values(f"use {key}, please") == [key]
    assert kinds(f"use {key}, please") == ["api key"]


@pytest.mark.parametrize("text, secret", [
    ("DB_PASSWORD=Tr0ub4dor&3", "Tr0ub4dor&3"),
    ("export JWT_SECRET=supersecretjwt", "supersecretjwt"),
    ("     5\tSMTP_PASS=abcd efgh ijkl mnop", "abcd efgh ijkl mnop"),
    ("config/.env:3:REDIS_PASSWORD=x9!kk # cache", "x9!kk"),
    ("+API_KEY=" + BODY, BODY),
    ('{"password": "hunter2"}', "hunter2"),
    ('{\\"password\\": \\"hunter2\\"}', "hunter2"),
    ("password: hunter2", "hunter2"),
    ("'clientSecret' => 'q8-Zebra-41',", "q8-Zebra-41"),
    ('const dbPassword: string = "hunter2";', "hunter2"),
    ('password: str = "hunter2"', "hunter2"),
    ("connect(password='hunter2', port=5432)", "hunter2"),
    ("aws_secret_access_key = " + BODY, BODY),
    ('auth_token: "' + HEX + '"', HEX),
    ("https://x.in/cb?token=" + HEX + "&page=2", HEX),
    ("postgres://app:s3cr#t@db.host:5432/main", "s3cr#t"),
    ("Authorization: Bearer " + HEX, HEX),
    ("curl -u priya:hunter2 https://x.in", "hunter2"),
    ("mysql -u root -phunter2 shop", "hunter2"),
    ("deploy --password tiger-moon", "tiger-moon"),
    ("-H 'cookie: sid=" + HEX + "; theme=dark'", "sid=" + HEX + "; theme=dark"),
    ("my password is hunter2.", "hunter2"),
    ("password for the admin panel is Tiger@55", "Tiger@55"),
    ("mera password hunter2 hai, please yaad rakhna", "hunter2"),
    ("mera password hai hunter2", "hunter2"),
    ("OTP is 482913", "482913"),
    ("Use 482913 to verify your account", "482913"),
    ('<add key="SmtpPassword" value="sunflower" />', "sunflower"),
    ('let passwd = String::from("sunflower");', "sunflower"),
    ("vault token: hvs." + BODY, "hvs." + BODY),
    ("jenkins api token " + HEX, HEX),
    ("spring.datasource.password=sunflower", "sunflower"),
    ("[db]\npassword = sunflower\nhost = x", "sunflower"),
    ("DATABASE_PASSWORD: sunflower", "sunflower"),
    ("db_pass: 'sunflower'", "sunflower"),
    ("pw: chai4life", "chai4life"),
    ("password ye hai: chai4life", "chai4life"),
    ("wifi: GuestNet / chai@123", "chai@123"),
    ("ENV DB_PASSWORD sunflower", "sunflower"),
    ("const s = process.env.JWT_SECRET || 'sunflower'", "sunflower"),
    ("P = os.getenv('DB_PASS', 'sunflower')", "sunflower"),
    ("jwt.sign(payload, 'sunflower')", "sunflower"),
    ("openssl enc -aes-256-cbc -k sunflower -in a", "sunflower"),
    ("482913 is your login OTP", "482913"),
    ("root password changed to Kite!Fly22", "Kite!Fly22"),
    ("use Kite!Fly22 as the admin password", "Kite!Fly22"),
    ("login id priya77 aur pass chai4life", "chai4life"),
    ("creds: admin / chai4life", "chai4life"),
    ("user=priya password=chai", "chai"),
    ("sshpass -p 'chai' ssh x.in", "chai"),
    ("CREATE USER priya IDENTIFIED BY 'chai'", "chai"),
    ("echo " + BODY + " | docker login --password-stdin", BODY),
    ("recovery phrase: apple river stone cloud tiger maple ocean lamp rose brick fence moon",
     "apple river stone cloud tiger maple ocean lamp rose brick fence moon"),
    ('"line one\\nsk-' + "proj-" + BODY + '\\nline two"', "sk-" + "proj-" + BODY),
    ('"a\\\\npassword: hunter2\\\\nb"', "hunter2"),
    ("- name: DB_PASSWORD\n  value: hunter2", "hunter2"),
    ('{"key": "DB_PASSWORD", "value": "hunter2"}', "hunter2"),
    ("<password>hunter2</password>", "hunter2"),
    ("| Password | hunter2 |", "hunter2"),
    ("Password:\nhunter2\n", "hunter2"),
    ("Server=db;User Id=sa;Password=hunter2;", "hunter2"),
    ('{"auths": {"x.in": {"auth": "cHJpeWE6aHVudGVyMg=="}}}', "cHJpeWE6aHVudGVyMg=="),
    ("Secret access key: " + BODY, BODY),
])
def test_passwords_and_labelled_keys(text, secret):
    assert values(text) == [secret]


@pytest.mark.parametrize("text", [
    "password = get_password()", "password=password", "api_key=settings.api_key", "password: str = None",
    "const token = req.headers.authorization", "API_KEY=${API_KEY}", "API_KEY=your-api-key-here", "TOKEN=<token>",
    'password = os.environ["DB_PASSWORD"]', "api_key: ${{ secrets.API_KEY }}", '"max_tokens": 4096', "TOKEN_LIMIT=40960000",
    'tokenizer = "cl100k_base"', 'token: "color-gray-500"', 'password: "Enter your password"', "bypass: check42x",
    "the password is required", "password is not working", "password sha256 hash", "tests pass user123 to login",
    "'password' => 'required|string|min:8'", 'autocomplete="current-password"', "secretary: priya2x",
    "postgres://user:${DB_PASS}@host/db", "sk-xxxxxxxxxxxxxxxxxxxx", "sk-loading-spinner-dots-large", "AKIAIOSFODNN7EXAMPLE",
    "git@github.com:me/repo.git", "noreply@anthropic.com", "priya@example.com", "logo@2x.png", "react@18.2.0", "@app.route",
    "commit 9f2c41e07ab35d86f1c2b3a4958677089abcdef1", "id 6b1e9d42-7c05-4f8a-9e31-2d84c0a7f516", "at 1766543210",
    "pi 3.9876543210", "v1.20.3", "2026-12-24 10:15:30", "#define PIN 13",
    "PASSWORD=\nNEXT_VAR1=abc", "password:\n  secretKeyRef:", "socks5://<user>:<password>@proxy-host",
    "from a import driver, token\nfrom b import first, second", '<input type="password"> 4 fields', "class InvalidBase64CharactersDefect2",
    "prompt = ask()\npassword = prompt\n", "connect(password=hashed, user=me)",
    "User(\n  email=email,\n  password=hashed_password\n)", "password: hashedPassword", "first_pass: 'done'",
    '"integrity": "sha512-' + BODY + BODY + '=="', "read(sizeEndCentDir64Locator)", "__wbg_isSafeInteger_d216eda7911dde36",
    "account locked 2026-12-24 10:15:22", "SIGNATURE = 0x08074b50", "credentials=None, secure2=None",
    "fetch(url, {credentials: 'include'})", "test card 4242 4242 4242 4242", 'f"password={password!r}"',
])
def test_leaves_normal_text_alone(text):
    assert values(text) == []


@pytest.mark.parametrize("text, value, kind", [
    ("mail priya.canary@realmail.in now", "priya.canary@realmail.in", "email"),
    ("?user=priya%40realmail.in&x=1", "priya%40realmail.in", "email"),
    ("pay priya@okhdfcbank", "priya@okhdfcbank", "upi"),
    ("call +91 98123 45670", "+91 98123 45670", "phone"),
    ("wa.me/919812345670", "919812345670", "phone"),
    ("ring +91 (98123) 45670", "+91 (98123) 45670", "phone"),
    ("landline 022-27561234", "022-27561234", "phone"),
    ("UAN: 101394857261", "101394857261", "id number"),
    ("ph +91.98123.45670", "+91.98123.45670", "phone"),
    ("a\\n9812345670\\npriya@realmail.in"[:15], "9812345670", "phone"),
    ("Account Number\n50100482913377", "50100482913377", "bank account"),
    ("Bank: 50100482913377", "50100482913377", "bank account"),
    ("Bank account: 5010 0482 9133 77", "5010 0482 9133 77", "bank account"),
    ("Priya,9812345670,Pune", "9812345670", "phone"),
    ("ring +44 20 7183 8750", "+44 20 7183 8750", "phone"),
    ("ring (415) 734-2671", "(415) 734-2671", "phone"),
    ("uid " + AADHAAR, AADHAAR, "aadhaar"),
    ("Aadhaar no: 4938 1726 0540", "4938 1726 0540", "aadhaar"),
    ("card " + CARD, CARD, "card"),
    ("cvv: 419", "419", "card"),
    ("PAN QWEPK4821M", "QWEPK4821M", "pan"),
    ("pan card qwepk4821m", "qwepk4821m", "pan"),
    ("GSTIN 27QWEPK4821M1Z5", "27QWEPK4821M1Z5", "gstin"),
    ("IFSC HDFC0004821", "HDFC0004821", "ifsc"),
    ('"accountNumber": "50100482913377"', "50100482913377", "bank account"),
    ("passport K4829137", "K4829137", "id number"),
])
def test_personal_details(text, value, kind):
    assert (values(text), kinds(text)) == ([value], [kind])
    assert values(text, level="secrets") == []


@pytest.mark.parametrize("text", ["Bank: HDFC0001234 / 50100482913377", "NEFT 50100482913377 (HDFC0001234)", "HDFC0001234\n50100482913377"])
def test_an_account_number_next_to_an_ifsc_code(text):
    assert set(kinds(text)) == {"ifsc", "bank account"} and "50100482913377" in values(text)


def test_checksums():
    assert detect.verhoeff_ok("2363") and detect.luhn_ok("4111111111111111")
    wrong = AADHAAR[:-1] + str((int(AADHAAR[-1]) + 1) % 10)
    assert values(wrong) == [] and values(CARD[:-1] + str((int(CARD[-1]) + 1) % 10)) == []


@pytest.mark.parametrize("newline", ["\n", "\\n", "\n     7\t"])
def test_private_key_lines(newline):
    lines = [BODY + BODY[:28], BODY[::-1] + BODY[:28], BODY[:22] + "=="]
    text = newline.join(["-----BEGIN RSA PRIVATE KEY-----", *lines, "-----END RSA PRIVATE KEY-----"])
    assert values(text) == lines
    assert values(text[:text.index("-----END")])[:2] == lines[:2]  # cut off before the end


@pytest.mark.parametrize("table, private", [
    ("user      password\narun      Tiger#9921x\nneha      Moon@221b", ["Tiger#9921x", "Moon@221b"]),
    ("NAME   PASSWORD     STATUS\narun   letmein2     on\nneha   abcdefgh     off\n\nit   is   done", ["letmein2", "abcdefgh"]),
    ("  id | password \n----+----------\n  1 | Tiger#9921x\n  2 | plainword\n(2 rows)", ["Tiger#9921x", "plainword"]),
    ("+----+-----------+\n| id | password  |\n+----+-----------+\n|  1 | plainword |\n+----+-----------+", ["plainword"]),
    ("ACCOUNT NO       NAME\n123456789012     Arun", ["123456789012"]), ("my wifi password\nTiger#9921x\nthanks", ["Tiger#9921x"]),
    ("Token        Meaning\nidentifier   a name", []), ("TOKENS   COST\n12,400   $0.31", []), ("Forgot password\nClick the link below", []),
    ("## Password\n\nUse at least 8 letters.", []), ("password\nsha256", []), ("key    value\ncolour red\nsize   1024", [])])
def test_tables_lined_up_with_spaces(table, private):
    assert values(table) == private


def test_table_columns():
    table = 'name,url,username,password\nshop,x.in,priya,sunflower\nbank,y.in,priya,"tiger,moon"\n\nsunny,day,for,everyone'
    assert values(table) == ["sunflower", "tiger,moon"]
    assert values("     1\tname,Account No\n     2\tPriya,50100482913377") == ["50100482913377"]
    assert values("| user | password |\n|---|---|\n| priya | sunflower |") == ["sunflower"]
    assert values("Access key ID,Secret access key\n" + "AKIA" + "Q3EGR7WMX2KT5ZLP," + BODY) == ["AKIA" + "Q3EGR7WMX2KT5ZLP", BODY]
    assert values("INSERT INTO users (id, name, password) VALUES (1, 'Priya, K', 'sunflower'),\n(2, 'Neha', 'tiger');") == ["sunflower", "tiger"]
    assert values("priya@realmail.in:chai4life") == ["priya@realmail.in", "chai4life"]
    assert values("def login(username, password):\n    return check, password") == []


def test_strict_level():
    text = f"host 49.36.81.7 local 192.168.1.4 id {HEX}"
    assert values(text) == []
    assert values(text, level="strict") == ["49.36.81.7", HEX]


def test_own_lists():
    text = "Acme-prod and acmeClient, mail a@corp.in b@acme.in"
    assert values(text, always=["acme"], never=["@corp.in"]) == ["Acme", "acme", "b@acme.in"]


def test_odd_letters_do_not_shift_positions():
    assert values("İİİ password: hunter2") == ["hunter2"]


def test_random_input_never_crashes():
    rng = random.Random(7)
    pieces = ["password", "=", ":", " ", "\n", '"', "\\", "@", ".", "sk-", "+91", "9812345670", "İ", "eyJ", "-----BEGIN PRIVATE KEY-----", "a", "7"]
    for _ in range(3000):
        text = "".join(rng.choices(pieces, k=rng.randrange(1, 25)))
        found = detect.find(text, "strict")
        assert all(a.end <= b.start for a, b in zip(found, found[1:]))


def test_numbers_in_folder_names():
    for path in (f"/private/tmp/claude-501/s/{AADHAAR}/scratchpad", f"-private-tmp-claude-501-s-{AADHAAR}-x", f"cd /var/tmp/s/{AADHAAR}"):
        assert kinds(path) == []
    for text in (f"id {AADHAAR}", f"uid-{AADHAAR}", f"/a/b/c/d aadhaar={AADHAAR}", f"/a/b/aadhaar/{AADHAAR}"):
        assert kinds(text) == ["aadhaar"], text


def test_readable_base64_is_not_a_key():
    harmless = base64.b64encode(json.dumps({"plan": "write the report", "Day": 12, "Room": "B7"}).encode()).decode()
    assert kinds(harmless) == []
    short = base64.b64encode(b"admin:Tiger@Moon2291kite!7").decode()
    assert kinds(short) == ["random key"]


def test_request_ids_are_not_keys():
    for name in ("req_011", "msg_01", "toolu_01", "srvtoolu_01", "call_", "mcpsrv_01"):
        assert kinds(f"id {name}{BODY[:22]}") == []
    assert kinds(f"id session_{BODY[:22]}") == ["random key"]
