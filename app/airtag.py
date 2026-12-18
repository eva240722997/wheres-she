"""The AirTag, read from Apple's Find My network with FindMy.py.

Needs two things made once in the terminal:
  * the AirTag's key file  -> data/airtags/<name>.plist   (./tracker add-airtag)
  * a FindMy.py session    -> data/findmy-account.json   (./tracker login-airtag)

The session file never holds the Apple ID password: it lives in the macOS
Keychain and is put back in memory only while the account object is built.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger("tracker.airtag")


def load_account_state() -> dict[str, Any] | None:
    try:
        state = json.loads(config.FINDMY_ACCOUNT.read_text())
    except FileNotFoundError:
        return None
    username = (state.get("account") or {}).get("username")
    if username and not state["account"].get("password"):
        import keyring

        state["account"]["password"] = keyring.get_password(config.KEYRING_FINDMY, username)
    return state


def save_account_state(state: dict[str, Any]) -> None:
    """Write the FindMy.py session with the password moved to the Keychain."""
    import keyring

    state = json.loads(json.dumps(state))  # deep copy
    acct = state.get("account") or {}
    if acct.get("password") and acct.get("username"):
        keyring.set_password(config.KEYRING_FINDMY, acct["username"], acct["password"])
    acct["password"] = None
    config.ensure_dirs()
    tmp = config.FINDMY_ACCOUNT.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.chmod(tmp, 0o600)
    tmp.replace(config.FINDMY_ACCOUNT)


def key_files() -> list[Path]:
    return sorted(config.AIRTAG_DIR.glob("*.plist"))


def _report_fix(rep, name: str) -> dict[str, Any]:
    return {
        "source": "airtag",
        "ts": rep.timestamp.timestamp(),
        "lat": rep.latitude,
        "lon": rep.longitude,
        "acc": float(rep.horizontal_accuracy or 999),
        "kind": "network",
        "battery": None,
        "extra": {"name": name, "confidence": rep.confidence, "status": rep.status},
    }


class AirTagSource:
    def __init__(self) -> None:
        self.account = None
        self.state = "not_set_up"
        self.message = ""
        self.last_ok: float | None = None
        self.names: list[str] = []

    async def close(self) -> None:
        if self.account is not None:
            try:
                await self.account.close()
            except Exception:
                pass
        self.account = None

    async def _account(self):
        if self.account is not None:
            return self.account
        from findmy import AsyncAppleAccount
        from findmy.reports.state import LoginState

        state = load_account_state()
        if state is None:
            self.state, self.message = "needs_login", "Run ./tracker login-airtag on the Mac."
            return None
        acc = AsyncAppleAccount.from_json(state, anisette_libs_path=str(config.ANISETTE_LIBS))
        if acc.login_state != LoginState.LOGGED_IN:
            await acc.close()
            self.state, self.message = "needs_login", "AirTag session isn't signed in. Run ./tracker login-airtag."
            return None
        self.account = acc
        return acc

    async def poll(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        if not cfg["airtag"].get("enabled", True):
            self.state, self.message = "off", "AirTag tracking is off."
            return []
        files = key_files()
        self.names = [f.stem for f in files]
        if not files:
            self.state, self.message = "no_keys", "No AirTag key yet. See README: export the key, then ./tracker add-airtag."
            return []
        acc = await self._account()
        if acc is None:
            return []

        from findmy import FindMyAccessory
        from findmy.errors import InvalidCredentialsError, UnauthorizedError

        fixes: list[dict[str, Any]] = []
        try:
            for plist in files:
                state_file = plist.with_suffix(".state.json")
                first = not state_file.exists()
                if first:
                    tag = FindMyAccessory.from_plist(str(plist), name=plist.stem)
                else:
                    tag = FindMyAccessory.from_json(str(state_file))
                fetcher = getattr(acc, "_reports", None)
                if first or not hasattr(fetcher, "_fetch_accessory_reports"):
                    reports = await acc.fetch_location_history(tag)  # the whole last 7 days
                else:
                    # newest batch only (~the last few days of keys): one or two requests
                    reports = await fetcher._fetch_accessory_reports(tag, only_latest=True)
                tag.to_json(str(state_file))
                os.chmod(state_file, 0o600)
                fixes += [_report_fix(r, plist.stem) for r in reports or []]
            save_account_state(acc.to_json())
        except (UnauthorizedError, InvalidCredentialsError) as exc:
            log.warning("AirTag fetch unauthorized: %r", exc)
            await self.close()
            self.state, self.message = "needs_login", "Apple refused the AirTag session. Run ./tracker login-airtag."
            return []
        except Exception as exc:
            log.warning("AirTag fetch failed: %r", exc)
            self.state, self.message = "error", f"AirTag fetch failed: {exc.__class__.__name__}"
            return []
        self.state, self.message = "ok", ""
        self.last_ok = time.time()
        return fixes

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "message": self.message, "last_ok": self.last_ok, "names": self.names}
