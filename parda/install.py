"""Connects Claude Code and Codex to Parda, and disconnects them again.

    parda install     make Parda.app, start it at login, and point both tools at it
    parda uninstall   put your old settings back and remove the app
    parda status      is everything in place?
    parda run         start the app by hand
"""
import argparse
import base64
import collections
import datetime
import hashlib
import hmac
import ipaddress
import json
import logging
import logging.handlers
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import time
import tomllib
from importlib.metadata import version
from pathlib import Path

import certifi
from AppKit import NSRunningApplication
from cryptography import x509
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from Foundation import NSBundle

from parda.proxy import CLAUDE_PORT, CODEX_PORT
from parda.vault import FOLDER, VaultError, load_key

MARK = "  # added by Parda"
APP_ID = "dev.parda"
# The full address, because anybody could register the bare name "parda" on PyPI.
INSTALL_COMMAND = 'uv tool install --managed-python "parda[ai] @ git+https://github.com/maskfool/parda"'
KEPT = {"vault", "choices.json"}  # what stays after uninstalling


class CannotInstall(Exception):
    """Something the user has to fix first. Nothing was changed."""


# ---- The certificate ---------------------------------------------------------------------

def certificate_password(key):
    return hmac.digest(key, b"certificate", "sha256").hex()


def make_certificate(folder, password):
    """A certificate that lets Parda read what Claude Code and Codex send to their own servers, and nothing else.

    It is only valid for anthropic.com and chatgpt.com, only these two tools are told to trust it, and its key is stored encrypted.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Parda on this Mac")])
    today = datetime.datetime.now(datetime.UTC)
    usage = dict.fromkeys(["digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                           "key_agreement", "encipher_only", "decipher_only"], False)
    limits = x509.NameConstraints(
        permitted_subtrees=[x509.DNSName("anthropic.com"), x509.DNSName("chatgpt.com")],
        excluded_subtrees=[x509.IPAddress(ipaddress.ip_network(net)) for net in ("0.0.0.0/0", "::/0")])
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(today - datetime.timedelta(days=2)).not_valid_after(today + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(key_cert_sign=True, crl_sign=True, **usage), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(limits, critical=True)
        .sign(key, hashes.SHA256()))
    public = certificate.public_bytes(serialization.Encoding.PEM)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.BestAvailableEncryption(password.encode()))
    _write(folder / "mitmproxy-ca.pem", private + public)  # the name mitmproxy looks for
    _write(folder / "parda-ca.pem", public)
    _write(folder / "all-certificates.pem", _known_certificates() + public)


def _known_certificates():
    """For Codex and for scripts that both tools run: the usual certificates, plus any that a company added to this Mac."""
    company = subprocess.run(["security", "find-certificate", "-a", "-p", "/Library/Keychains/System.keychain"], capture_output=True)
    return Path(certifi.where()).read_bytes() + b"\n" + company.stdout


# ---- Settings files ----------------------------------------------------------------------

def tool_env(folder):
    proxy, local = f"http://127.0.0.1:{CLAUDE_PORT}", "localhost,127.0.0.1,::1"
    return {"HTTPS_PROXY": proxy, "https_proxy": proxy,
            "NO_PROXY": local, "no_proxy": local,  # one set in your shell could send the tools around Parda
            "NODE_EXTRA_CA_CERTS": str(folder / "parda-ca.pem"),
            "SSL_CERT_FILE": str(folder / "all-certificates.pem"),
            "REQUESTS_CA_BUNDLE": str(folder / "all-certificates.pem")}


OTHER_ROUTES = ["ANTHROPIC_BASE_URL", "ANTHROPIC_UNIX_SOCKET", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"]
# Messages to the model go straight to Parda's own port. Everything else that Codex sends goes there through its .env file,
# because since version 0.179 it refuses to start with a chatgpt_base_url that is not https.
CODEX_LINES = [f'openai_base_url = "http://127.0.0.1:{CODEX_PORT}/backend-api/codex"',
               "analytics.enabled = false", "feedback.enabled = false",
               "features.apps = false",  # ChatGPT connectors refuse to work through a proxy
               "features.system_proxy_fallback = false"]  # or it goes around Parda when Parda does not run


def connect_claude(text, folder):
    """The new contents of Claude Code's settings.json."""
    try:
        settings = json.loads(text or "{}")
    except ValueError:
        raise CannotInstall("Claude Code's settings.json is not valid JSON. Please fix it first.") from None
    ours, env = tool_env(folder), settings.get("env", {})
    taken = [name for name in ours if env.get(name, ours[name]) != ours[name]] + [name for name in OTHER_ROUTES if name in env]
    if taken:
        raise CannotInstall(f"Claude Code's settings.json already sets {', '.join(taken)}. Remove it first.")
    settings["env"] = {**env, **ours}
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def disconnect_claude(text, folder):
    """Take out only Parda's own entries, for when the file changed after installing."""
    settings = json.loads(text)
    env = {k: v for k, v in settings.get("env", {}).items() if tool_env(folder).get(k) != v}
    settings.pop("env", None)
    return json.dumps({**settings, **({"env": env} if env else {})}, indent=2, ensure_ascii=False) + "\n"


def claude_is_connected(text, folder):
    return tool_env(folder).items() <= json.loads(text).get("env", {}).items()


def codex_is_connected(text, folder):
    return f'openai_base_url = "{tomllib.loads(text).get("openai_base_url")}"' == CODEX_LINES[0]


def connect_codex(text, folder):
    """The new contents of Codex's config.toml. All your comments and tables stay as they are."""
    try:
        config = tomllib.loads(text)
    except ValueError:
        raise CannotInstall("Codex's config.toml is not valid. Please fix it first.") from None
    taken = [name for name in ("openai_base_url", "chatgpt_base_url", "model_provider") if name in config]
    if taken:
        raise CannotInstall(f"Codex's config.toml already sets {', '.join(taken)}. Remove it first.")
    top, new = "", text
    for line in CODEX_LINES:
        table, _, key = line.split(" = ")[0].rpartition(".")
        header = re.search(rf"^\[{table}\][^\n]*\n", new, re.M) if table else None
        if table and key in config.get(table, {}):
            continue  # your own choice
        if header:  # a table that is already in the file cannot be continued from outside
            new = f"{new[:header.end()]}{line.removeprefix(table + '.')}{MARK}\n{new[header.end():]}"
        elif not table or not re.search(rf"^{table}\s*=", new, re.M):
            top += line + MARK + "\n"
    try:
        tomllib.loads(top + new)
    except ValueError:
        raise CannotInstall("Parda cannot add its lines to Codex's config.toml. Please look at its [features] table.") from None
    return top + new


def codex_env_lines(folder):
    return [f"{name}='{value}'{MARK}\n" for name, value in tool_env(folder).items()]


def connect_codex_env(text, folder):
    """The new contents of the .env file from which Codex takes environment variables when it starts."""
    names = set(re.findall(r"^\s*(?:export\s+)?(\w+)\s*=", text, re.M))
    if taken := [name for name in tool_env(folder) if name in names]:
        raise CannotInstall(f"Codex's .env already sets {', '.join(taken)}. Remove it first.")
    return "".join(codex_env_lines(folder)) + text


def codex_env_is_connected(text, folder):
    return all(line in text for line in codex_env_lines(folder))


def disconnect_codex(text, folder):
    ours = (MARK.strip(), CODEX_LINES[0])  # Codex drops comments from lines that it writes again itself
    return "".join(line for line in text.splitlines(keepends=True) if not line.rstrip().endswith(ours))


TOOLS = [("Claude Code", ".claude/settings.json", connect_claude, disconnect_claude, claude_is_connected),
         ("Codex", ".codex/config.toml", connect_codex, disconnect_codex, codex_is_connected),
         ("Codex network", ".codex/.env", connect_codex_env, disconnect_codex, codex_env_is_connected)]


def plan_connections(home, folder):
    """Every new settings file, prepared before anything is written, so that a problem with one tool leaves both untouched."""
    plans = []
    for tool, file, connect, disconnect, is_connected in TOOLS:
        path = home / file
        if not path.parent.exists():
            print(f"{tool}: not found on this Mac, skipped")
            continue
        old = path.read_text() if path.exists() else None
        if _backup(folder, tool).exists() and old:
            if is_connected(old, folder):
                print(f"{tool}: already connected")
                continue
            old = disconnect(old, folder)  # something took part of our entries out, so start afresh
        plans.append((tool, path, old, connect(old or "", folder)))
    return plans


def connect_tools(plans, folder, key):
    for tool, path, old, new in plans:
        # Settings files can hold keys of their own, so the backup is encrypted.
        backup = {"new": _hash(new), "old": _box(key).encrypt(json.dumps(old).encode()).decode()}
        _write(_backup(folder, tool), json.dumps(backup).encode())
        _write(path, new.encode())
        print(f"{tool}: connected")


def disconnect_tools(home, folder, key):
    for tool, file, _, disconnect, _ in TOOLS:
        path, backup = home / file, _backup(folder, tool)
        if not backup.exists():
            continue
        saved = json.loads(backup.read_text())
        now = path.read_text() if path.exists() else ""
        try:
            old = json.loads(_box(key).decrypt(saved["old"].encode())) if key else ""
        except InvalidToken:
            old = ""
        if old == "" or _hash(now) != saved["new"]:  # changed since, or no backup: only take our entries out
            old = disconnect(now, folder) if now else None
        if old is not None:
            _write(path, old.encode())
        elif path.exists():
            path.unlink()  # it did not exist before Parda
        backup.unlink()
        print(f"{tool}: disconnected, your earlier settings are back")


def find_problems(home, folder):
    """Reasons why something may leave this Mac unchecked, in plain words."""
    problems, connected = [], [tool for tool, *_ in TOOLS if _backup(folder, tool).exists()]
    if not connected:
        return ["Parda is not connected to Claude Code or Codex. Run: parda install"]
    if not Path(__file__).exists():  # removed with "uv tool uninstall" alone, which leaves the settings pointing here
        return ["Parda's own files are gone, so it cannot start again. Install it again, then run: parda uninstall"]
    for tool, file, _, _, is_connected in TOOLS:
        path = home / file
        if tool in connected and not (path.exists() and is_connected(path.read_text(), folder)):
            problems.append(f"{tool} does not use Parda any more, so it is not protected. Run: parda install")
    old = old_sessions({tool: _backup(folder, tool).stat().st_mtime for tool in connected})
    if old:
        problems.append(f"Opened before Parda and not protected: {', '.join(old)}. Close and reopen them.")
    return problems


def old_sessions(connected_at):
    """Programs read their settings when they start, so sessions from before the installation still go around Parda."""
    programs = {"claude": "Claude Code", "codex": "Codex"}
    listing = subprocess.run(["ps", "-axo", "lstart=,comm="], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    old = collections.Counter()
    for line in listing.stdout.splitlines():
        started, program = " ".join(line.split()[:5]), line.split(maxsplit=5)[5]
        tool = programs.get(program.rpartition("/")[2])
        if tool in connected_at and time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")) < connected_at[tool]:
            old[tool] += 1
    return [f"{count} {tool} session{'s' if count > 1 else ''}" for tool, count in old.items()]


def open_ports():
    def is_open(port):
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", port)) == 0
    return [port for port in (CLAUDE_PORT, CODEX_PORT) if is_open(port)]


def status(home, folder):
    running = len(open_ports()) == 2 and bool(other_copies())  # not when another program uses one of the ports
    print("Parda:", "running" if running else "not running")
    for tool, *_ in TOOLS:
        print(f"{tool}:", "connected" if _backup(folder, tool).exists() else "not connected")
    if any(_backup(folder, tool).exists() for tool, *_ in TOOLS):
        if not running:
            print("Connected tools cannot send anything until you open Parda.app again.")
        for problem in find_problems(home, folder):
            print("Problem:", problem)


def _box(key):
    return Fernet(base64.urlsafe_b64encode(hmac.digest(key, b"backup", "sha256")))


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _backup(folder, tool):
    return folder / f"before-{tool.replace(' ', '-').lower()}.json"


def _write(path, content):
    """Replace a file in one step and keep who may read it. A link to a dotfiles folder stays a link."""
    path = path.resolve()
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    draft = path.with_name(path.name + ".parda-new")
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as file:
        file.write(content)
    os.replace(draft, path)


# ---- Parda.app ---------------------------------------------------------------------------

def app_program(home):
    return home / "Applications/Parda.app/Contents/MacOS/Parda"


OPENED = '''"""Opening Parda.app starts its Python with nothing to do. This gives it something to do."""
import sys

if len(sys.orig_argv) == 1:
    from parda.install import main
    main(["run"])
'''


def python_paths(home):
    """Tells the copy of Python inside Parda.app where the rest of Python and Parda are."""
    here = [str(app_program(home).parents[1] / "Resources"), str(Path(__file__).parents[1]), str(Path(certifi.__file__).parents[1])]
    return {"PYTHONHOME": sys.base_prefix, "PYTHONPATH": ":".join(dict.fromkeys(here)), "PYTHONDONTWRITEBYTECODE": "1"}


def make_app(home):
    """A real app around its own copy of Python, so that macOS permissions and the Keychain belong to Parda alone."""
    contents = app_program(home).parents[1]
    info = {"CFBundleIdentifier": APP_ID, "CFBundleName": "Parda", "CFBundleExecutable": "Parda", "CFBundleIconFile": "icon",
            "CFBundlePackageType": "APPL", "LSUIElement": True, "LSEnvironment": python_paths(home)}
    if (contents / "Info.plist").exists() and plistlib.loads((contents / "Info.plist").read_bytes()) == info:
        return  # keeping the same app keeps its permissions
    draft = contents.parent.with_name("Parda-new.app")
    shutil.rmtree(draft, ignore_errors=True)
    for part in ("MacOS", "Resources"):
        (draft / "Contents" / part).mkdir(parents=True)
    shutil.copyfile(Path(sys.executable).resolve(), draft / "Contents/MacOS/Parda")
    (draft / "Contents/MacOS/Parda").chmod(0o755)
    shutil.copyfile(Path(__file__).with_name("icon.icns"), draft / "Contents/Resources/icon.icns")
    (draft / "Contents/Resources/sitecustomize.py").write_text(OPENED)  # Python runs a file of this name by itself
    (draft / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    signed = subprocess.run(["codesign", "--force", "--sign", "-", draft], capture_output=True)
    question = "from Foundation import NSBundle; print(NSBundle.mainBundle().bundleIdentifier())"
    test = subprocess.run([draft / "Contents/MacOS/Parda", "-c", question], capture_output=True, text=True, env={**os.environ, **python_paths(home)})
    if signed.returncode or test.stdout.strip() != APP_ID:
        shutil.rmtree(draft)
        raise CannotInstall(f"this Python cannot be made into an app. Install Parda with:\n{INSTALL_COMMAND} --force")
    shutil.rmtree(contents.parent, ignore_errors=True)
    draft.rename(contents.parent)


def inside_app():
    return NSBundle.mainBundle().bundleIdentifier() == APP_ID


def agent_file(home):
    return home / f"Library/LaunchAgents/{APP_ID}.plist"


def start_at_login(home):
    """macOS starts Parda now and at every login, and again if it ever crashes."""
    agent = {"Label": APP_ID, "ProgramArguments": [str(app_program(home)), "-m", "parda", "run"],
             "EnvironmentVariables": python_paths(home),
             "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 2, "ProcessType": "Interactive",
             "AssociatedBundleIdentifiers": APP_ID}
    agent_file(home).parent.mkdir(parents=True, exist_ok=True)
    stop_app(home)  # an older version may still be running
    if taken := open_ports():
        raise CannotInstall(f"another program uses port {taken[0]}. Please close it first.")
    agent_file(home).write_bytes(plistlib.dumps(agent))
    started = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", agent_file(home)], capture_output=True)
    for _ in range(75 if started.returncode == 0 else 0):
        if len(open_ports()) == 2:
            return
        time.sleep(0.2)
    stop_app(home)
    raise CannotInstall("Parda.app did not start. Your settings were not changed. See ~/Library/Logs/Parda/parda.log")


def other_copies():
    return [app for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(APP_ID) if app.processIdentifier() != os.getpid()]


def stop_app(home):
    """Also when it was opened by hand."""
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{APP_ID}"], capture_output=True)
    agent_file(home).unlink(missing_ok=True)
    for app in other_copies():
        app.terminate()
    for _ in range(25):
        if not open_ports():
            return
        time.sleep(0.2)


# ---- Commands ----------------------------------------------------------------------------

def install(home, folder, key):
    plans = plan_connections(home, folder)
    if not (folder / "mitmproxy-ca.pem").exists():
        make_certificate(folder, certificate_password(key))
    start_at_login(home)
    connect_tools(plans, folder, key)  # last, so that neither tool ever points at a Parda that does not run
    print("Parda is running. Close and reopen Claude, Codex and their terminal sessions: only new ones are protected.")


def uninstall(home, folder, key):
    disconnect_tools(home, folder, key)  # first, for the same reason
    stop_app(home)
    shutil.rmtree(app_program(home).parents[2], ignore_errors=True)
    shutil.rmtree(home / "Library/Logs/Parda", ignore_errors=True)
    for path in folder.iterdir() if folder.exists() else []:  # the certificate and the AI models
        if path.name not in KEPT:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    print("Parda.app is removed. Close and reopen Claude, Codex and their terminal sessions.\n"
          f"Your saved values stay encrypted in {folder}. To remove them too, delete that folder and the entry \"Parda\" in Keychain Access.\n"
          "Last step: uv tool uninstall parda")


def run(home, folder, key):
    if other_copies():
        return print("Parda is already running.")  # a normal end, or macOS would start it again and again
    if not (folder / "mitmproxy-ca.pem").exists():
        make_certificate(folder, certificate_password(key))
    logs = home / "Library/Logs/Parda"
    logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(logs / "parda.log", maxBytes=1_000_000, backupCount=1)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logging.getLogger("parda").addHandler(handler)
    logging.getLogger("parda").setLevel(logging.INFO)
    logging.getLogger().addHandler(logging.NullHandler())  # mitmproxy's own messages could quote a request
    from parda import app  # only here, because the other commands need no window
    app.main(home, folder, key)


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="parda", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"Parda {version('parda')}")
    parser.add_argument("command", choices=["install", "uninstall", "status", "run"])
    command, home = parser.parse_args(arguments).command, Path.home()
    try:
        if command == "status":
            status(home, FOLDER)
            return
        if not inside_app():  # the Keychain entry belongs to the app, so the app has to do the work
            if command != "uninstall" or app_program(home).exists():
                make_app(home)
                os.execve(app_program(home), [str(app_program(home)), "-m", "parda", command], {**os.environ, **python_paths(home)})
        try:
            key = load_key()
        except VaultError:
            if command != "uninstall":
                raise
            key = None  # uninstalling must work even if the Keychain entry is gone
        {"install": install, "uninstall": uninstall, "run": run}[command](home, FOLDER, key)
    except (CannotInstall, VaultError) as problem:
        raise SystemExit(f"Parda: {problem}") from None
