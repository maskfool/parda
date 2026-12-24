"""Works on a made-up home folder only, never on the real settings."""
import json
import socket
import ssl
import threading
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from mitmproxy.certs import CertStore

from parda import install as setup
from parda.install import CannotInstall, certificate_password, disconnect_tools, find_problems, make_certificate

KEY = bytes(range(32))
CLAUDE = '{\n    "model": "opus",\n  "env": {"FOO": "bar"},\n  "hooks": {}\n}'
CODEX = '# my notes\nmodel = "gpt-5.5"\n\n[mcp_servers.x]\ncommand = "node" # keep\n'


def install(home, folder, key):
    """Everything except the app itself."""
    plans = setup.plan_connections(home, folder)
    make_certificate(folder, certificate_password(key))
    setup.connect_tools(plans, folder, key)


@pytest.fixture
def home(tmp_path):
    for file, text in ((".claude/settings.json", CLAUDE), (".codex/config.toml", CODEX)):
        (tmp_path / file).parent.mkdir()
        (tmp_path / file).write_text(text)
    return tmp_path


def test_install_and_uninstall_leave_no_trace(home):
    folder = home / "Parda"
    install(home, folder, KEY)
    claude, codex = json.loads((home / ".claude/settings.json").read_text()), tomllib.loads((home / ".codex/config.toml").read_text())
    assert claude["env"]["FOO"] == "bar" and claude["env"]["HTTPS_PROXY"].startswith("http://127.0.0.1:") and claude["model"] == "opus"
    assert codex["openai_base_url"].endswith("/backend-api/codex") and codex["analytics"] == {"enabled": False}
    assert codex["mcp_servers"] == {"x": {"command": "node"}}
    assert all(CODEX not in f.read_text() and '"FOO"' not in f.read_text() for f in folder.iterdir())  # backups are encrypted
    install(home, folder, KEY)  # a second time changes nothing
    disconnect_tools(home, folder, KEY)
    assert (home / ".claude/settings.json").read_text() == CLAUDE and (home / ".codex/config.toml").read_text() == CODEX


@pytest.mark.parametrize("key", [KEY, None])
def test_uninstall_after_the_user_changed_settings(home, key):
    install(home, home / "Parda", KEY)
    path = home / ".claude/settings.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "model": "sonnet"}))
    disconnect_tools(home, home / "Parda", key)
    assert json.loads(path.read_text()) == {"model": "sonnet", "hooks": {}, "env": {"FOO": "bar"}}
    assert (home / ".codex/config.toml").read_text() == CODEX


def test_uninstall_after_codex_dropped_our_comment(home):
    install(home, home / "Parda", KEY)
    path = home / ".codex/config.toml"
    path.write_text(path.read_text().replace('codex"' + setup.MARK, 'codex"') + "x = 1\n")
    disconnect_tools(home, home / "Parda", KEY)
    assert path.read_text() == CODEX + "x = 1\n"


def test_missing_settings_file(home):
    (home / ".claude/settings.json").unlink()
    install(home, home / "Parda", KEY)
    disconnect_tools(home, home / "Parda", KEY)
    assert not (home / ".claude/settings.json").exists() and not (home / ".codex/.env").exists()


@pytest.mark.parametrize("text, apps", [
    ('model = "x"\n[features]  # mine\ngoals = true\n\n[tui]\na = 1\n', False), ("[analytics]\nenabled = true\n[features]\napps = true\n", True),
    ("features.goals = true\n", False), ("features = { goals = true }\n", None), ("[features]\n", False), ("", False)])
def test_codex_settings_that_are_already_there(text, apps):
    new = setup.connect_codex(text, None)
    assert tomllib.loads(new)["features"].get("apps") is apps and setup.disconnect_codex(new, None) == text
    old = tomllib.loads(text)
    assert all(tomllib.loads(new)[table][k] == v for table, values in old.items() if isinstance(values, dict) for k, v in values.items())


def test_codex_env_file(home, monkeypatch):
    """Codex 0.179 refuses a chatgpt_base_url without https, so the rest of its traffic comes through its .env file."""
    folder, path, before = home / "Library/Application Support/Parda", home / ".codex/.env", "# mine\nexport EXA_KEY=abc # x\n"
    path.write_text(before)
    monkeypatch.setattr(setup, "old_sessions", lambda connected_at: [])
    install(home, folder, KEY)
    assert "chatgpt_base_url" not in tomllib.loads((home / ".codex/config.toml").read_text())
    text = path.read_text()
    assert text.endswith(before) and "\nHTTPS_PROXY='http://127.0.0.1:" in "\n" + text and f"SSL_CERT_FILE='{folder}/all-certificates.pem'" in text
    assert find_problems(home, folder) == []
    path.write_text(text.replace("HTTPS_PROXY", "OTHER"))
    assert "Codex network does not use Parda" in find_problems(home, folder)[0]
    path.write_text(text + "LATER=1\n")
    disconnect_tools(home, folder, KEY)
    assert path.read_text() == before + "LATER=1\n"


@pytest.mark.parametrize("file, text", [
    (".claude/settings.json", "{not json"), (".claude/settings.json", '{"env": {"HTTPS_PROXY": "http://company:1"}}'),
    (".claude/settings.json", '{"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}}'), (".codex/config.toml", 'model_provider = "azure"'),
    (".codex/config.toml", 'openai_base_url = "http://other"'), (".codex/config.toml", "= broken"),
    (".codex/.env", "export HTTPS_PROXY=http://company:1\n")])
def test_problems_change_nothing(home, file, text):
    (home / file).write_text(text)
    with pytest.raises(CannotInstall):
        install(home, home / "Parda", KEY)
    assert {(home / f).read_text() for f in (".claude/settings.json", ".codex/config.toml")} & {CLAUDE, CODEX}
    assert (home / file).read_text() == text and not (home / "Parda").exists()


def test_certificate_only_works_for_the_two_providers(tmp_path):
    make_certificate(tmp_path, certificate_password(KEY))
    assert b"ENCRYPTED" in (tmp_path / "mitmproxy-ca.pem").read_bytes()
    store = CertStore.from_store(tmp_path, "mitmproxy", 2048, certificate_password(KEY).encode())

    def connect(host):
        from cryptography import x509
        entry = store.get_cert(host, [x509.DNSName(host)])
        (tmp_path / "leaf.pem").write_bytes(entry.cert.to_pem() + entry.privatekey.private_bytes(*_plain()))
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(tmp_path / "leaf.pem")
        a, b = socket.socketpair()

        def serve():
            try:
                server.wrap_socket(a, server_side=True).close()
            except OSError:
                a.close()
        threading.Thread(target=serve, daemon=True).start()
        ssl.create_default_context(cafile=str(tmp_path / "parda-ca.pem")).wrap_socket(b, server_hostname=host).close()

    connect("api.anthropic.com")
    connect("chatgpt.com")
    for host in ("google.com", "anthropic.com.evil.com"):
        with pytest.raises(ssl.SSLCertVerificationError, match="permitted subtree violation"):
            connect(host)


def _plain():
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    return Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()


def test_problems_are_noticed(home, monkeypatch):
    folder, settings = home / "Parda", home / ".claude/settings.json"
    monkeypatch.setattr(setup, "old_sessions", lambda connected_at: [])
    assert "not connected" in find_problems(home, folder)[0]
    install(home, folder, KEY)
    assert find_problems(home, folder) == []
    connected = settings.read_text()
    settings.write_text(connected.replace("NO_PROXY", "OTHER"))
    assert "Claude Code does not use Parda" in find_problems(home, folder)[0]
    install(home, folder, KEY)  # repairs it
    assert find_problems(home, folder) == []
    (home / ".codex/config.toml").unlink()
    assert "Codex does not use Parda" in find_problems(home, folder)[0]


def test_uninstall_keeps_only_the_saved_values(home, monkeypatch, capsys):
    folder, app = home / "Parda", setup.app_program(home)
    monkeypatch.setattr(setup, "stop_app", lambda home: None)
    install(home, folder, KEY)
    for path in (folder / "vault", folder / "choices.json", folder / "ai/tracer/weights.safetensors", home / "Library/Logs/Parda/parda.log", app):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    setup.uninstall(home, folder, KEY)
    assert {path.name for path in folder.iterdir()} == {"vault", "choices.json"}
    assert not (home / "Library/Logs/Parda").exists() and list((home / "Applications").iterdir()) == []
    assert (home / ".claude/settings.json").read_text() == CLAUDE and (home / ".codex/config.toml").read_text() == CODEX
    setup.uninstall(home, home / "never installed", None)  # nothing to do, and no error


def test_removed_program_files_are_noticed(home, monkeypatch):
    install(home, home / "Parda", KEY)
    monkeypatch.setattr(setup, "__file__", str(home / "gone/parda/install.py"))
    assert "parda uninstall" in find_problems(home, home / "Parda")[0]


def test_readme_shows_the_install_command():
    """And the app shows the same one. The bare name "parda" could one day be somebody else's package."""
    assert setup.INSTALL_COMMAND in (Path(__file__).parents[1] / "README.md").read_text()


def test_sessions_from_before_the_installation(monkeypatch):
    listing = ("Thu Dec 24 09:00:00 2026 /Applications/Claude.app/Contents/MacOS/Claude\n"
               "Thu Dec 24 09:00:00 2026 /Users/x/Library/Application Support/Claude/claude-code/2.1/claude.app/Contents/MacOS/claude\n"
               "Thu Dec 24 09:00:00 2026 claude\nThu Dec 24 11:00:00 2026 claude\nThu Dec 24 09:00:00 2026 /opt/codex/bin/codex\n")
    monkeypatch.setattr(setup.subprocess, "run", lambda *args, **options: SimpleNamespace(stdout=listing))
    ten = time.mktime(time.strptime("2026-12-24 10:00", "%Y-%m-%d %H:%M"))
    assert setup.old_sessions({"Claude Code": ten}) == ["2 Claude Code sessions"]
    assert setup.old_sessions({"Claude Code": ten, "Codex": ten}) == ["2 Claude Code sessions", "1 Codex session"]
