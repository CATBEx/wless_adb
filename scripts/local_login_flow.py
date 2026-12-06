"""Local USB test flow for bKash. Does not push or modify the service."""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from getpass import getpass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import app

ADB_PATH = os.environ.get("LOCAL_ADB_PATH", r"C:\tools\platform-tools\adb.exe")
BKASH_PACKAGE = "com.bKash.customerapp"
BKASH_COMPONENT = "com.bKash.customerapp/.MainActivity"


def adb(serial, args, timeout=20):
    result = subprocess.run(
        [ADB_PATH, "-s", serial, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ADB command failed: {args[0]}")
    return result


def select_usb_serial(requested):
    if requested:
        return requested
    result = subprocess.run([ADB_PATH, "devices"], capture_output=True, text=True, timeout=10)
    devices = [
        line.split()[0]
        for line in result.stdout.splitlines()[1:]
        if len(line.split()) >= 2
        and line.split()[1] == "device"
        and ":" not in line.split()[0]
    ]
    if len(devices) != 1:
        raise RuntimeError("Connect exactly one USB ADB device, or pass --serial")
    return devices[0]


def foreground(serial):
    output = adb(serial, ["shell", "dumpsys", "activity", "activities"]).stdout
    line = next(
        (row for row in output.splitlines() if "topResumedActivity" in row or "mResumedActivity" in row),
        "",
    )
    match = re.search(r"\bu(\d+)\s+([^/\s]+)/", line)
    return (match.group(1), match.group(2)) if match else (None, None)


def next_button_point(root):
    matches = []
    for node in root.iter("node"):
        label = " ".join((node.get("text") or node.get("content-desc") or "").casefold().split())
        if (
            node.get("package") != BKASH_PACKAGE
            or node.get("class") != "android.widget.Button"
            or label != "login_proceed_button_next"
        ):
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if bounds:
            x1, y1, x2, y2 = map(int, bounds.groups())
            matches.append(((x1 + x2) // 2, (y1 + y2) // 2))
    return matches[0] if len(matches) == 1 else None


def page_for_root(root, uid):
    original = app._read_bkash_hierarchy
    try:
        app._read_bkash_hierarchy = lambda requested_uid: root
        return app.detect_bkash_page(uid).get("page")
    finally:
        app._read_bkash_hierarchy = original


def local_pin():
    pin = app.os.environ.get("BKASH_PIN", "")
    if not re.fullmatch(r"[0-9]{5}", pin):
        pin = getpass("Enter the 5-digit bKash PIN (input hidden): ")
    if not re.fullmatch(r"[0-9]{5}", pin):
        raise RuntimeError("PIN must be exactly five digits")
    return pin


def ensure_android_home(serial):
    wake = app._ensure_screen_awake()
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_HOME"])
    for _ in range(8):
        time.sleep(0.25)
        user, package = foreground(serial)
        if user == "0" and package and "launcher" in package.casefold():
            return {"screen_awake": wake.get("screen_awake"), "home_package": package}
    raise RuntimeError("Android Home screen was not confirmed; unlock the phone manually if needed")


def restart_once(args, serial):
    if args.restart_count >= 1:
        return None
    home = ensure_android_home(serial)
    command = [
        sys.executable,
        __file__,
        "--uid", str(args.uid),
        "--serial", serial,
        "--adb-path", ADB_PATH,
        "--restart-count", "1",
    ]
    if args.dry_run:
        command.append("--dry-run")
    print(json.dumps({"step": "restart", "reason": "60-second confirmation timeout", **home}), flush=True)
    return subprocess.run(command).returncode


def main():
    global ADB_PATH
    parser = argparse.ArgumentParser(description="Run the bKash UI flow over local USB ADB")
    parser.add_argument("--uid", type=int, default=10)
    parser.add_argument("--serial", help="USB ADB serial; auto-detects one connected USB device by default")
    parser.add_argument("--adb-path", default=ADB_PATH, help="Local adb executable path")
    parser.add_argument("--dry-run", action="store_true", help="wake, go Home, launch, and verify PIN page without typing")
    parser.add_argument("--restart-count", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    ADB_PATH = args.adb_path
    serial = select_usb_serial(args.serial)
    app.ADB_PATH = ADB_PATH
    app.ADB_DEVICE_SERIAL = serial

    state = adb(serial, ["get-state"], timeout=8).stdout.strip()
    if state != "device":
        raise RuntimeError("USB ADB device is not ready")

    result = {"ok": False, "uid": args.uid, "serial": serial, "steps": []}

    started = time.perf_counter()
    wake = app._ensure_screen_awake()
    result["steps"].append({"step": "awake", "seconds": round(time.perf_counter() - started, 2), **wake})

    home = ensure_android_home(serial)
    launcher = home["home_package"]
    result["steps"].append({"step": "android_home", "ok": True, "package": launcher})

    adb(serial, ["shell", "am", "start", "--user", str(args.uid), "-n", BKASH_COMPONENT])
    started = time.perf_counter()
    # Give bKash a full 10 seconds to finish rendering before checking page state.
    time.sleep(10)
    deadline = started + 60
    root = None
    verified = False
    key_nodes = {}
    page = None
    poll_attempts = 0
    while time.monotonic() < deadline:
        poll_attempts += 1
        try:
            root = app._read_bkash_hierarchy(args.uid)
            if root is not None:
                verified, key_nodes = app._registered_pin_keypad(root)
                page = "Login-Pin-Page" if verified else page_for_root(root, args.uid)
                if page in {"Login-Pin-Page", "Home-Page"}:
                    break
        except Exception:
            pass
        if page in {"Login-Pin-Page", "Home-Page"}:
            break
        time.sleep(3)
    result["steps"].append({
        "step": "page_state",
        "ok": page in {"Login-Pin-Page", "Home-Page"},
        "page": page,
        "poll_attempts": poll_attempts,
        "seconds": round(time.perf_counter() - started, 2),
    })

    if root is None or page not in {"Login-Pin-Page", "Home-Page"}:
        retry_code = restart_once(args, serial)
        if retry_code is not None:
            return retry_code
        raise RuntimeError(f"Page-state did not settle on PIN or Home; last page: {page}")

    if page == "Home-Page":
        result["already_logged_in"] = True
        if args.dry_run:
            result.update({"ok": True, "dry_run": True, "pin_entered": False, "next_tapped": False})
            print(json.dumps(result, ensure_ascii=False))
            return 0
        time.sleep(10)
        final = app.detect_bkash_page(args.uid).get("page")
        result["steps"].append({"step": "final_page", "ok": final == "Home-Page", "page": final})
        result["ok"] = final == "Home-Page"
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    if page != "Login-Pin-Page":
        raise RuntimeError(f"Registered PIN keypad not confirmed; detected page: {page}")
    point = next_button_point(root)
    if point is None:
        raise RuntimeError("PIN keypad was confirmed, but the Next control was not found")

    if args.dry_run:
        result.update({"ok": True, "dry_run": True, "pin_entered": False, "next_tapped": False})
        print(json.dumps(result, ensure_ascii=False))
        return 0

    pin = local_pin()
    if not set(pin).issubset(key_nodes):
        raise RuntimeError("Could not locate every PIN digit on the confirmed keypad")
    for digit in pin:
        x, y = key_nodes[digit]
        adb(serial, ["shell", "input", "tap", str(x), str(y)])
        time.sleep(0.15)
    time.sleep(1.5)
    x, y = point
    adb(serial, ["shell", "input", "tap", str(x), str(y)])
    result["steps"].append({"step": "pin_and_next", "ok": True, "digits_tapped": 5, "next_tap_sent": True})

    tapped_at = time.monotonic()
    time.sleep(10)
    final_deadline = tapped_at + 60
    final = None
    final_poll_attempts = 0
    while True:
        final_poll_attempts += 1
        try:
            final = app.detect_bkash_page(args.uid).get("page")
        except Exception:
            final = None
        if final == "Home-Page" or time.monotonic() >= final_deadline:
            break
        time.sleep(3)
    result["steps"].append({
        "step": "final_page",
        "ok": final == "Home-Page",
        "page": final,
        "poll_attempts": final_poll_attempts,
    })
    result["ok"] = final == "Home-Page"
    if not result["ok"]:
        retry_code = restart_once(args, serial)
        if retry_code is not None:
            return retry_code
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)
