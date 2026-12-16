"""Private owner-operated Settings enrollment, no listener or provider test.

Run only from an empty private folder with an independent protected vault
folder as argument. Never supply the provider key by argv, file or env.
"""
import base64
import getpass
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import resource
import secrets
import stat
import sys
import sysconfig
import uuid
import warnings


def require(value):
    if not value:
        raise RuntimeError("Enrollment refused")


def private(path):
    info = path.lstat()
    require(path == path.resolve(strict=True) and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.geteuid())


# Match web/settings.js: String.prototype.trim() removes ECMAScript
# WhiteSpace and LineTerminator characters, not all of Python's str.strip().
_UI_TRIM = ("\t\v\f \u00a0\ufeff\n\r\u2028\u2029\u1680\u2000\u2001\u2002"
            "\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000")
_STOP = " Stop; keep both folders private. Do not retry in place."


def _read_override():
    from cutline.provider_settings import ProviderSettingsError, _validated_key
    from cutline.v3.provider_http import HTTPTransportError, validate_transport_key_format

    # Fixed diagnostics only: never interpolate input or exception text.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass("Isolated Cutline Settings > Workspace override (hidden): ")
    except getpass.GetPassWarning:
        raise SystemExit("Hidden input unavailable. No key saved." + _STOP) from None
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Entry cancelled. No key saved." + _STOP) from None
    secret = secret.strip(_UI_TRIM)
    if not secret:
        raise SystemExit("Empty input. No key saved." + _STOP)
    try:
        _validated_key(secret)
        validate_transport_key_format(secret)
    except (ProviderSettingsError, HTTPTransportError):
        raise SystemExit("Settings rejected the key format. No key saved." + _STOP) from None
    return secret


def enroll():
    require(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
            and sys.flags.dont_write_bytecode and len(sys.argv) == 2
            and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"})
            and len(os.listdir("/proc/self/task")) == 1)
    if not all(os.isatty(i) for i in range(3)):
        raise SystemExit("Hidden input unavailable. No key saved." + _STOP)
    require([line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"])
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    root, vault = Path.cwd(), Path(sys.argv[1])
    checkout = Path(__file__).resolve().parent.parent
    for path in (root, vault):
        private(path)
        require(not any(path.iterdir()) and not path.is_relative_to(checkout))
    require(not vault.is_relative_to(root) and not root.is_relative_to(vault))
    attempts = []

    def offline(event, args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                             "os.fork", "os.system", "urllib.Request")):
            attempts.append(event)
            raise PermissionError("Offline Settings only")

    sys.addaudithook(offline)
    sys.path[:0] = [str(checkout), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
    from cryptography.fernet import Fernet
    from cutline.db import Store
    from cutline.server import Studio
    from cutline.provider_settings import _eligible

    key = Fernet.generate_key()
    os.environ["CUTLINE_STORAGE_ENCRYPTION_KEY"] = key.decode("ascii")
    password = secrets.token_hex(32)
    workspace = root / "workspace"
    workspace.mkdir(mode=0o700)
    app = Studio(Store(workspace, allow_legacy_key=False), password)
    require(app.worker is None and not app.live.deployment_enabled and not app.accounts.public_signup
            and app.store.allow_legacy_key is False)

    def request(path, data=None):
        raw = b"" if data is None else json.dumps(data).encode("ascii")
        env = {"REQUEST_METHOD": "GET" if data is None else "POST", "PATH_INFO": path,
               "HTTP_AUTHORIZATION": "Basic " + base64.b64encode(("owner:" + password).encode()).decode(),
               "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": "default",
               "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
        status = []
        body = b"".join(app(env, lambda code, headers: status.append(code)))
        require(status == ["200 OK"] and not attempts)
        return json.loads(body)

    state = request("/api/providers")
    require(state["workspace_scope"] == "default" and state["key"]["editable"] is True
            and not state["key"]["configured"] and not state["account_key"]["configured"])
    secret = _read_override()
    directory = os.open(vault, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fd = os.open("settings.fernet", os.O_EXCL | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
            f.flush()
            os.fsync(fd)
        os.fsync(directory)
    finally:
        os.close(directory)
    require(request("/api/providers/key", {"key": secret}) == {"ok": True})
    saved = request("/api/providers")
    require(saved["key"]["source"] == "stored" and saved["key"]["policy"] == "override"
            and saved["key"]["masked"] == "****" + secret[-4:] and not saved["account_key"]["configured"])
    with Store(workspace, allow_legacy_key=False, require_existing=True).tx(False) as cx:
        source, version, models = _eligible(cx, None, False)
        require(source == "workspace" and str(uuid.UUID(version)) == version
                and models["text"] == "gemini-3.8-flash")
        rows = list(cx.execute("SELECT id,ciphertext FROM cutline_provider_versions"))
        require(len(rows) == 1 and rows[0][0] == version)
        require(cx.execute("SELECT count(*) FROM cutline_account_provider_versions").fetchone()[0] == 0)
        require(cx.execute("SELECT count(*) FROM runs").fetchone()[0] == 0)
        sealed = rows[0][1].encode("ascii")
        require(Fernet(key).decrypt(sealed) == secret.encode("ascii"))
    require(not attempts)
    print("Workspace override saved. No provider request. Not verified for sending.")
    print("Version:", version, "Sealed row SHA256:", sha256(sealed).hexdigest())


if __name__ == "__main__":
    try:
        enroll()
    except (Exception, KeyboardInterrupt):
        print("Settings not verified. Stop; keep both folders private. Do not retry in place.", file=sys.stderr)
        sys.exit(1)
