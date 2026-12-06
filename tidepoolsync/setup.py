"""Interactive setup (--setup) and connection check (--check)."""
from __future__ import annotations

import getpass
import os
import pathlib
from typing import Dict

from .config import Config
from .nightscout import NightscoutClient
from .tidepool import TidepoolClient


def check(config: Config) -> bool:
    """Log in to Tidepool and Nightscout and report what works. Returns True when all is well."""
    ok = True
    tp = TidepoolClient(config.tidepool_url, config.tidepool_email, config.tidepool_password,
                        config.tidepool_user_id)
    try:
        tp.login()
        print("✓ Tidepool: logged in, syncing data for user id %s" % tp.user_id)
    except Exception as e:  # noqa: BLE001 - report any failure to the user
        print("✗ Tidepool: %s" % e)
        ok = False

    ns = NightscoutClient.from_config(config)
    try:
        status = ns.status()
        units = (status.get("settings") or {}).get("units", "mg/dl")
        print("✓ Nightscout: reached %s (version %s, units %s)" % (config.ns_url, status.get("version", "?"), units))
    except Exception as e:  # noqa: BLE001
        print("✗ Nightscout: %s" % e)
        return False

    try:
        auth = ns.verify_auth().get("message")
        can_write = auth.get("canWrite") if isinstance(auth, dict) else auth == "OK"
        if can_write:
            print("✓ Nightscout: credentials can write data")
        else:
            print("✗ Nightscout: NS_TOKEN is not allowed to write. In Admin Tools, give its subject "
                  "the 'admin' role")
            ok = False
    except Exception as e:  # noqa: BLE001
        print("✗ Nightscout: could not verify credentials: %s" % e)
        ok = False
    return ok


def _ask(prompt: str, default: str = "", secret: bool = False) -> str:
    suffix = " [%s]" % ("********" if secret else default) if default else ""
    while True:
        reader = getpass.getpass if secret else input
        value = reader("%s%s: " % (prompt, suffix)).strip()
        if value or default:
            return value or default
        print("  (required)")


def _quote(val: str) -> str:
    # The .env reader strips one pair of matching outer quotes and does no unescaping.
    if '"' not in val:
        return '"%s"' % val
    if "'" not in val:
        return "'%s'" % val
    return val


def interactive_setup(path: str = ".env") -> None:
    """Ask for credentials and write them to a .env file."""
    env_path = pathlib.Path(path)
    current: Dict[str, str] = {}
    if env_path.exists():
        from .config import _parse_dotenv
        current = _parse_dotenv(env_path)
        print("Updating %s (press Enter to keep the current value)\n" % env_path.resolve())
    else:
        print("Creating %s\n" % env_path.resolve())

    values = dict(current)
    values["TIDEPOOL_EMAIL"] = _ask("Tidepool email", current.get("TIDEPOOL_EMAIL", ""))
    values["TIDEPOOL_PASSWORD"] = _ask("Tidepool password", current.get("TIDEPOOL_PASSWORD", ""), secret=True)
    url = _ask("Nightscout URL (e.g. https://mysite.herokuapp.com)", current.get("NS_URL", ""))
    if not url.startswith("http"):
        url = "https://" + url
    values["NS_URL"] = url
    print("\nIn Nightscout, open Admin Tools -> Add new Subject, name it tidepoolsync, give it the admin\n"
          "role and save. Then copy the access token shown next to it.")
    values["NS_TOKEN"] = _ask("Nightscout access token", current.get("NS_TOKEN", ""), secret=True)
    values.pop("NS_API_SECRET", None)
    values.pop("API_SECRET", None)

    lines = ["# Written by tidepoolsync --setup. See .env.example for all options."]
    for key, val in values.items():
        lines.append("%s=%s" % (key, _quote(val)))
    fd = os.open(str(env_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(str(env_path), 0o600)
    print("\nSaved. Checking the connection...\n")
    for key in ("TIDEPOOL_EMAIL", "TIDEPOOL_PASSWORD", "NS_URL", "NS_TOKEN"):
        os.environ[key] = values[key]
