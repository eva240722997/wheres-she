"""One-time setup in the terminal. Passwords and 2FA codes are typed here, on
the Mac, and never go through the web page or over the Wi-Fi."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path

from . import config


def _ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{prompt}{suffix}: ").strip()
    return val or (default or "")


def _yes(prompt: str, default: bool = True) -> bool:
    val = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not val else val.startswith("y")


# ---- iCloud (the kid's watch) ------------------------------------------------------------
def login_icloud(args) -> int:
    from pyicloud import PyiCloudService
    from pyicloud.utils import store_password_in_keyring

    config.ensure_dirs()
    cfg = config.load()
    apple_id = args.apple_id or _ask("Your Apple ID (the family organiser)", cfg["watch"].get("apple_id"))
    password = getpass.getpass("Apple ID password (not shown): ")
    print("Signing in to iCloud…")
    api = PyiCloudService(
        apple_id,
        password,
        cookie_directory=str(config.ICLOUD_DIR),
        with_family=True,
        refresh_interval=None,
        locate=False,
    )
    if api.requires_2fa:
        if getattr(api, "fido2_devices", None):
            print("This account needs a hardware security key, which the tracker can't use. Sorry.")
            return 1
        api.request_2fa_code()
        how = getattr(api, "two_factor_delivery_method", "unknown")
        print("A code was sent by SMS." if how == "sms" else "Approve the sign-in on your iPhone/Mac and read the 6-digit code.")
        for _ in range(3):
            code = _ask("2FA code")
            if api.validate_2fa_code(code):
                break
            print("That code didn't work.")
        else:
            return 1
        if not api.is_trusted_session:
            api.trust_session()
    elif api.requires_2sa:
        print("This account uses old two-step verification; switch it to two-factor authentication first.")
        return 1

    if _yes("Save the password in the macOS Keychain so the tracker can sign in again by itself?"):
        store_password_in_keyring(apple_id, password)

    print("Reading Find My devices (family included)…")
    mgr = api.devices
    members = (mgr.user_info or {}).get("membersInfo") or {}
    from .watch import _summary

    devs = [_summary(dict(d.data), members) for d in mgr]
    for i, d in enumerate(devs):
        who = d["owner"] or "you"
        print(f"  {i:>2}  {d['class'] or '?':<8} {d['name'] or '?':<32} {who:<20} {'📍' if d['has_location'] else '  '}")
    watches = [i for i, d in enumerate(devs) if d["class"] == "Watch" and d["family"]]
    default = str(watches[0]) if len(watches) == 1 else None
    if not devs:
        print("No devices visible. Is Family Sharing location sharing on?")
        return 1
    pick = _ask("Number of the KID'S watch", default)
    try:
        dev = devs[int(pick)]
    except (ValueError, IndexError):
        print("Not a number from the list.")
        return 1
    config.update({"watch": {"apple_id": apple_id, "device_id": dev["id"], "device_name": dev["name"]}})
    print(f"✓ Tracking {dev['name']}. The tracker picks this up by itself within a minute.")
    return 0


# ---- FindMy.py (the AirTag) --------------------------------------------------------
def login_airtag(args) -> int:
    from findmy import AppleAccount, LocalAnisetteProvider
    from findmy.reports.state import LoginState
    from findmy.reports.twofactor import SmsSecondFactorMethod

    from .airtag import save_account_state

    config.ensure_dirs()
    cfg = config.load()
    apple_id = args.apple_id or _ask("Apple ID to fetch AirTag reports with", cfg["watch"].get("apple_id"))
    password = getpass.getpass("Apple ID password (not shown): ")
    print("Starting the local anisette engine (first run downloads ~2 MB of Apple libraries)…")
    acc = AppleAccount(LocalAnisetteProvider(libs_path=str(config.ANISETTE_LIBS)))
    state = acc.login(apple_id, password)
    if state == LoginState.REQUIRE_2FA:
        methods = acc.get_2fa_methods()
        for i, m in enumerate(methods):
            label = f"SMS to {m.phone_number}" if isinstance(m, SmsSecondFactorMethod) else "Code on a trusted Apple device"
            print(f"  {i}: {label}")
        m = methods[int(_ask("How should Apple send the code", "0"))]
        m.request()
        state = m.submit(_ask("2FA code"))
    if state != LoginState.LOGGED_IN:
        print(f"Sign-in didn't finish (state: {state}).")
        return 1
    save_account_state(acc.to_json())
    print(f"✓ AirTag session saved (password kept in the Keychain as '{config.KEYRING_FINDMY}').")
    return 0


def add_airtag(args) -> int:
    from findmy import FindMyAccessory

    src = Path(args.plist).expanduser()
    try:
        tag = FindMyAccessory.from_plist(str(src))
    except Exception as exc:
        print(f"That doesn't look like an AirTag key plist: {exc!r}")
        return 1
    name = args.name or tag.name or src.stem
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in name).strip("-") or "airtag"
    config.ensure_dirs()
    dst = config.AIRTAG_DIR / f"{safe}.plist"
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o600)
    dst.with_suffix(".state.json").unlink(missing_ok=True)
    print(f"✓ Added AirTag '{safe}' (model {tag.model or '?'}, paired {tag.paired_at:%Y-%m-%d}).")
    print(f"  Delete the original key file when you're done: {src}")
    return 0


EXPORTER = config.ROOT / "vendor" / "export-findmy" / "target" / "release" / "export-findmy"


def export_airtag(args) -> int:
    """Run the (reviewed, patched) export-findmy in a private scratch folder,
    import the AirTag key, then delete everything else it left behind."""
    import subprocess
    import tempfile

    if not EXPORTER.exists():
        print(f"Build the exporter first (see README): {EXPORTER}")
        return 1
    print(__doc_export__)
    if not _yes("Continue?", False):
        return 1
    cfg = config.load()
    apple_id = args.apple_id or _ask("Apple ID that owns the AirTag", cfg["watch"].get("apple_id"))
    config.ensure_dirs()
    run_dir = Path(tempfile.mkdtemp(prefix="export-", dir=config.DATA))
    os.chmod(run_dir, 0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("RUST_LOG")}  # debug logs print tokens
    try:
        rc = subprocess.run(
            [str(EXPORTER), "--apple-id", apple_id, "--output-dir", "keys"], cwd=run_dir, env=env
        ).returncode
        keys = sorted((run_dir / "keys").glob("*.plist"))
        if rc != 0 or not keys:
            print(f"The exporter didn't produce a key (exit {rc}).")
            return 1
        print("\nAccessories found:")
        for i, k in enumerate(keys):
            print(f"  {i}: {k.stem}")
        picks = _ask("Which to track (numbers, comma-separated)", "0")
        for idx in [int(x) for x in picks.split(",") if x.strip().isdigit()]:
            if 0 <= idx < len(keys):
                add_airtag(argparse.Namespace(plist=str(keys[idx]), name=None))
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)  # keystore.plist, anisette_state, unused keys
    print(__doc_after__)
    return 0


__doc_export__ = """
AirTag key export (macOS 26 can't hand out AirTag keys, so this asks iCloud):
  • You'll type your Apple ID password, an SMS 2FA code, and the PASSCODE of
    one of your devices (it unlocks the iCloud Keychain escrow, as when you set
    up a new iPhone). Pick the escrow entry whose serial matches your iPhone
    (Settings → General → About). Apple limits wrong passcode tries: stop after
    one failure.
  • This adds a new trusted "iPhone" to your iCloud Keychain. BEFORE you start,
    look at your device list (Settings → your name → scroll down) so you can
    spot and remove the new one afterwards.
  • The exporter was reviewed and patched (no hard-coded escrow secret,
    pinned dependencies). Anisette headers come from ani.sidestore.io, which
    never sees your Apple ID or password.
"""

__doc_after__ = """
Afterwards, please:
  1. Remove the new fake "iPhone" from your Apple ID device list
     (Settings → your name → devices, or account.apple.com → Devices).
  2. Consider changing your Apple ID password: it ends the sessions the
     exporter opened (the tracker then needs ./tracker login-icloud and
     ./tracker login-airtag once more).
The exporter's scratch folder (keychain state, anisette state) was deleted.
"""


def status(_args) -> int:
    cfg = config.load()
    print(json.dumps({k: cfg[k] for k in ("child_name", "watch", "airtag", "intervals")}, indent=2))
    print("iCloud session files:", len(list(config.ICLOUD_DIR.glob("*"))) if config.ICLOUD_DIR.exists() else 0)
    print("AirTag session:", "yes" if config.FINDMY_ACCOUNT.exists() else "no")
    print("AirTag keys:", ", ".join(p.stem for p in config.AIRTAG_DIR.glob("*.plist")) or "none")
    return 0


def forget(_args) -> int:
    """Sign out everywhere: remove sessions and Keychain passwords (keeps history and places)."""
    import keyring

    cfg = config.load()
    if not _yes("Remove the iCloud + AirTag sessions and saved passwords from this Mac?", False):
        return 1
    shutil.rmtree(config.ICLOUD_DIR, ignore_errors=True)
    try:
        state = json.loads(config.FINDMY_ACCOUNT.read_text())
        user = state["account"]["username"]
        keyring.delete_password(config.KEYRING_FINDMY, user)
    except Exception:
        pass
    config.FINDMY_ACCOUNT.unlink(missing_ok=True)
    if cfg["watch"].get("apple_id"):
        try:
            keyring.delete_password("pyicloud", cfg["watch"]["apple_id"])
        except Exception:
            pass
    config.update({"watch": {"apple_id": None}})
    print("✓ Signed out. AirTag key files in data/airtags were kept; delete them by hand if you want.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="tracker", description="Set up the watch + AirTag tracker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("login-icloud", help="sign in to iCloud Find My and pick the kid's watch")
    p.add_argument("--apple-id")
    p.set_defaults(fn=login_icloud)
    p = sub.add_parser("login-airtag", help="sign in FindMy.py to download AirTag reports")
    p.add_argument("--apple-id")
    p.set_defaults(fn=login_airtag)
    p = sub.add_parser("export-airtag", help="pull the AirTag key from iCloud (export-findmy) and import it")
    p.add_argument("--apple-id")
    p.set_defaults(fn=export_airtag)
    p = sub.add_parser("add-airtag", help="import an AirTag key .plist (from export-findmy)")
    p.add_argument("plist")
    p.add_argument("--name")
    p.set_defaults(fn=add_airtag)
    sub.add_parser("status", help="show what is set up").set_defaults(fn=status)
    sub.add_parser("forget", help="remove sessions and saved passwords").set_defaults(fn=forget)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
