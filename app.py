"""
bKash launcher — minimal FastAPI service.
Receives a uid and launches bKash for that Android user profile over ADB.
Binds to 127.0.0.1:9980 (same-machine only).
"""
import os
import re
import subprocess
import time
from threading import Lock
import xml.etree.ElementTree as ET
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=False)

ADB_PATH = os.environ.get("ADB_PATH", "adb")
ADB_DEVICE_SERIAL = os.environ.get("ADB_DEVICE_SERIAL", "100.111.183.96:5555")
BKASH_COMPONENT = os.environ.get("BKASH_COMPONENT", "com.bKash.customerapp/.MainActivity")
ADB_TIMEOUT = int(os.environ.get("ADB_TIMEOUT", "20"))
UI_DUMP_PATH = "/data/local/tmp/wless-adb-window.xml"

app = FastAPI(title="bKash Launcher", docs_url=None, redoc_url=None, openapi_url=None)


class RunRequest(BaseModel):
    uid: int


def _adb(args, timeout=ADB_TIMEOUT):
    cmd = [ADB_PATH, "-s", ADB_DEVICE_SERIAL] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _foreground_bkash_user():
    proc = _adb(["shell", "dumpsys", "activity", "activities"])
    if proc.returncode != 0:
        raise HTTPException(status_code=502, detail="could not inspect foreground activity")
    return re.search(
        r"(?:topResumedActivity|mResumedActivity)\s*[:=].*?ActivityRecord\{[^}]*\bu(\d+)\s+com\.bKash\.customerapp/",
        proc.stdout or "",
    )


def _read_bkash_hierarchy(uid: int):
    """Return the current user's bKash accessibility tree, removing the device copy."""
    active = _foreground_bkash_user()
    if not active or int(active.group(1)) != uid:
        return None
    try:
        dumped = None
        retry_delays = (0.5, 1.0, 1.5, 2.0)
        for attempt in range(len(retry_delays) + 1):
            dumped = _adb(["shell", "uiautomator", "dump", UI_DUMP_PATH], timeout=ADB_TIMEOUT)
            dump_message = (dumped.stdout or "") + "\n" + (dumped.stderr or "")
            if dumped.returncode == 0 and "dumped to" in dump_message.lower():
                break
            if attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])
        else:
            raise HTTPException(status_code=502, detail="Android UI hierarchy dump failed")
        read = _adb(["shell", "cat", UI_DUMP_PATH], timeout=ADB_TIMEOUT)
        if read.returncode != 0:
            raise HTTPException(status_code=502, detail="could not read Android UI hierarchy")
        try:
            root = ET.fromstring(read.stdout or "")
        except ET.ParseError:
            raise HTTPException(status_code=502, detail="Android returned an invalid UI hierarchy")
        first_node = root.find("node")
        if first_node is None or first_node.get("package") != "com.bKash.customerapp":
            return None
        return root
    finally:
        _adb(["shell", "rm", "-f", UI_DUMP_PATH], timeout=5)


def _registered_pin_keypad(root):
    """Use the tested controller's visible-label checks; never read PIN field contents."""
    nodes = list(root.iter())
    labels = [
        " ".join((node.get("text") or "", node.get("content-desc") or "")).strip().casefold()
        for node in nodes
    ]
    digit_map = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

    def is_phone_number(label):
        digits = re.sub(r"\D", "", label.translate(digit_map))
        if len(digits) == 13 and digits.startswith("880"):
            digits = digits[2:]
        return len(digits) == 11 and digits.startswith("01") and digits[2] in "3456789"

    account_labels = {"account number", "একাউন্ট নাম্বার", "একাউন্ট নম্বর", "অ্যাকাউন্ট নম্বর"}
    phone_visible = any(is_phone_number(label) for label in labels)
    account_visible = any(label in account_labels for label in labels)
    pin_label = any("bkash pin" in label or "বিকাশ পিন" in label for label in labels)
    key_nodes = {}
    for node in nodes:
        if node.get("class") != "android.widget.Button":
            continue
        label = (node.get("content-desc") or node.get("text") or "").strip().translate(digit_map)
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if label in "0123456789" and len(label) == 1 and bounds:
            x1, y1, x2, y2 = map(int, bounds.groups())
            key_nodes[label] = ((x1 + x2) // 2, (y1 + y2) // 2)

    pin_pad_visible = "0" in key_nodes and len(key_nodes) >= 8
    verified = phone_visible and account_visible and pin_label and pin_pad_visible
    return verified, key_nodes


def _login_button_tap_point(root):
    """Find one enabled Login/Next target, including bKash's non-clickable label child."""
    parents = {child: parent for parent in root.iter() for child in parent}
    candidates = {}
    for node in root.iter("node"):
        if node.get("package") != "com.bKash.customerapp":
            continue
        label = " ".join((node.get("text") or node.get("content-desc") or "").casefold().split())
        if label not in _LOGIN_BUTTON_LABELS or node.get("enabled", "false").casefold() != "true":
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if not bounds:
            continue
        x1, y1, x2, y2 = map(int, bounds.groups())
        directly_clickable = node.get("clickable", "false").casefold() == "true"
        known_bkash_next = (
            label == "login_proceed_button_next"
            and node.get("class") == "android.widget.Button"
        )
        ancestor = parents.get(node)
        parent_clickable = False
        while ancestor is not None:
            if (
                ancestor.get("package") == "com.bKash.customerapp"
                and ancestor.get("clickable", "false").casefold() == "true"
                and ancestor.get("enabled", "false").casefold() == "true"
            ):
                parent_bounds = re.fullmatch(
                    r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", ancestor.get("bounds", "")
                )
                if parent_bounds:
                    px1, py1, px2, py2 = map(int, parent_bounds.groups())
                    parent_clickable = px1 <= x1 and py1 <= y1 and px2 >= x2 and py2 >= y2
            if parent_clickable:
                break
            ancestor = parents.get(ancestor)
        if not directly_clickable and not known_bkash_next and not parent_clickable:
            continue
        candidates[(x1, y1, x2, y2)] = ((x1 + x2) // 2, (y1 + y2) // 2)
    if len(candidates) != 1:
        return None
    return next(iter(candidates.values()))


def _registered_next_button_point(root):
    """Cache the exact bKash Next control while the verified PIN page is visible."""
    candidates = set()
    for node in root.iter("node"):
        label = " ".join((node.get("text") or node.get("content-desc") or "").casefold().split())
        if (
            node.get("package") != "com.bKash.customerapp"
            or node.get("class") != "android.widget.Button"
            or label != "login_proceed_button_next"
        ):
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if bounds:
            x1, y1, x2, y2 = map(int, bounds.groups())
            candidates.add(((x1 + x2) // 2, (y1 + y2) // 2))
    return next(iter(candidates)) if len(candidates) == 1 else None


def _screen_is_awake():
    power = _adb(["shell", "dumpsys", "power"], timeout=ADB_TIMEOUT)
    if power.returncode != 0:
        raise HTTPException(status_code=502, detail="could not inspect Android screen power state")
    output = power.stdout or ""
    display = re.search(r"Display Power:\s*state=(ON|OFF|DOZE)\b", output, re.IGNORECASE)
    if display:
        return display.group(1).casefold() == "on"
    wakefulness = re.search(r"\bmWakefulness\s*=\s*(Awake|Asleep|Dozing|Dreaming)\b", output, re.IGNORECASE)
    if wakefulness:
        return wakefulness.group(1).casefold() == "awake"
    raise HTTPException(status_code=503, detail="could not determine whether the Android screen is awake")


def _ensure_screen_awake():
    """Wake the display if needed and fail closed if Android still reports it asleep."""
    for attempt in range(3):
        if _screen_is_awake():
            return {"screen_awake": True, "screen_woken": attempt > 0}
        result = _adb(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=ADB_TIMEOUT)
        if result.returncode != 0:
            raise HTTPException(status_code=502, detail="ADB could not send the screen wake event")
        time.sleep(0.75)
    if _screen_is_awake():
        return {"screen_awake": True, "screen_woken": True}
    raise HTTPException(status_code=503, detail="Android screen remained asleep after wake attempts")


def _ensure_android_home():
    """Wake the display and confirm Android's owner-profile launcher is foreground."""
    screen = _ensure_screen_awake()
    sent = _adb(["shell", "input", "keyevent", "KEYCODE_HOME"], timeout=ADB_TIMEOUT)
    if sent.returncode != 0:
        raise HTTPException(status_code=502, detail="ADB could not send the Android Home key")

    for _ in range(8):
        time.sleep(0.25)
        proc = _adb(["shell", "dumpsys", "activity", "activities"], timeout=ADB_TIMEOUT)
        if proc.returncode != 0:
            continue
        line = next(
            (row for row in (proc.stdout or "").splitlines()
             if "topResumedActivity" in row or "mResumedActivity" in row),
            "",
        )
        active = re.search(r"ActivityRecord\{[^}]*\bu(\d+)\s+([^/\s]+)/", line)
        if active and active.group(1) == "0" and "launcher" in active.group(2).casefold():
            return {**screen, "home_confirmed": True, "home_package": active.group(2)}

    raise HTTPException(status_code=503, detail="Android Home screen was not confirmed")


def launch_bkash(uid: int):
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")
    try:
        screen = _ensure_screen_awake()
        proc = _adb(["shell", "am", "start", "--user", str(uid), "-n", BKASH_COMPONENT])
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="adb command timed out")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail=f"adb not found at '{ADB_PATH}'")

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    combined = "\n".join(x for x in (out, err) if x)

    # am start reports most failures on stdout with returncode 0, so inspect text too.
    failed = proc.returncode != 0 or "Error" in combined or "does not exist" in combined
    if failed:
        raise HTTPException(status_code=502, detail=combined or "adb am start failed")

    return {"ok": True, "uid": uid, "component": BKASH_COMPONENT, "output": combined, **screen}


def detect_bkash_page(uid: int):
    """Classify the visible bKash page from accessibility labels only.

    The hierarchy is held in memory by this service and removed from the phone
    after reading. Editable fields and their contents are excluded from signals.
    """
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")

    try:
        root = _read_bkash_hierarchy(uid)
        if root is None:
            return {"ok": True, "uid": uid, "page": "bKash-not-foreground"}
        verified, _ = _registered_pin_keypad(root)
        if verified:
            return {"ok": True, "uid": uid, "page": "Login-Pin-Page", "registered_pin_keypad": True}

        labels = " ".join(
            (node.get("text") or "") + " " + (node.get("content-desc") or "")
            for node in root.iter()
            if node.get("class") != "android.widget.EditText"
        ).casefold()
        if any(cue in labels for cue in ("verification code", "resend code", "otp", "যাচাই করুন", "ভেরিফিকেশন কোড")):
            page = "OTP-Page"
        elif any(cue in labels for cue in ("home", "send money", "cash out", "হোম", "সেন্ড মানি")):
            page = "Home-Page"
        elif "log in / registration" in labels or "লগ ইন / রেজিস্ট্রেশন" in labels:
            page = "Landing-Page"
        else:
            page = "bKash-Other-Page"
        return {"ok": True, "uid": uid, "page": page}
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="adb UI inspection timed out")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail=f"adb not found at '{ADB_PATH}'")


@app.post("/input-login-pin/{uid}")
def input_login_pin(uid: int):
    """Tap the locally configured PIN only on the verified registered bKash PIN page.

    The endpoint never submits the PIN and never returns or logs its value.
    """
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")
    pin = os.environ.get("BKASH_PIN", "")
    if not re.fullmatch(r"[0-9]{5}", pin):
        raise HTTPException(status_code=503, detail="BKASH_PIN must be set to exactly 5 digits in the local .env file")
    try:
        root = _read_bkash_hierarchy(uid)
        if root is None:
            raise HTTPException(status_code=409, detail="bKash must be foreground for the requested Android profile")
        verified, key_nodes = _registered_pin_keypad(root)
        if not verified:
            raise HTTPException(status_code=409, detail="Verified registered bKash login PIN page is not visible")
        next_point = _registered_next_button_point(root)
        if next_point is None:
            raise HTTPException(status_code=409, detail="Could not uniquely locate bKash's Next control on the verified PIN page")
        if not set(pin).issubset(key_nodes):
            raise HTTPException(status_code=409, detail="Could not locate every PIN digit on the verified keypad")
        for digit in pin:
            x, y = key_nodes[digit]
            result = _adb(["shell", "input", "tap", str(x), str(y)], timeout=ADB_TIMEOUT)
            if result.returncode != 0:
                raise HTTPException(status_code=502, detail="ADB failed while tapping the verified PIN keypad")
            time.sleep(0.15)
        _PIN_TAPPED_USERS[uid] = time.monotonic()
        _PIN_NEXT_POINTS[uid] = next_point
        return {"ok": True, "uid": uid, "page": "Login-Pin-Page", "digits_tapped": 5, "submitted": False}
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="ADB PIN keypad action timed out")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail=f"adb not found at '{ADB_PATH}'")


_PIN_TAPPED_USERS = {}
_PIN_NEXT_POINTS = {}
_LOGIN_FLOW_LOCK = Lock()
LOGIN_PAGE_TIMEOUT = float(os.environ.get("LOGIN_PAGE_TIMEOUT", "60"))
LOGIN_RESULT_TIMEOUT = float(os.environ.get("LOGIN_RESULT_TIMEOUT", "60"))
LOGIN_INITIAL_WAIT = 10.0
LOGIN_POLL_INTERVAL = 3.0
LOGIN_MAX_RESTARTS = 1
_LOGIN_BUTTON_LABELS = {
    "login", "log in", "sign in", "লগ ইন", "লগইন", "next", "পরবর্তী",
    "login_proceed_button_next",
}


@app.post("/login-tap/{uid}")
def login_tap(uid: int):
    """Tap the Next coordinate cached from the verified PIN page after PIN entry."""
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")
    entered_at = _PIN_TAPPED_USERS.get(uid)
    if entered_at is None or time.monotonic() - entered_at > 120:
        raise HTTPException(status_code=409, detail="Run input-login-pin for this profile immediately before login-tap")
    tap_point = _PIN_NEXT_POINTS.get(uid)
    if tap_point is None:
        raise HTTPException(status_code=409, detail="No Next control is cached; enter PIN on the verified page first")
    try:
        time.sleep(1.5)
        x, y = tap_point
        result = _adb(["shell", "input", "tap", str(x), str(y)], timeout=ADB_TIMEOUT)
        if result.returncode != 0:
            raise HTTPException(status_code=502, detail="ADB failed while tapping the Login button")
        _PIN_TAPPED_USERS.pop(uid, None)
        _PIN_NEXT_POINTS.pop(uid, None)
        return {"ok": True, "uid": uid, "login_tap_sent": True, "login_verified": False}
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="ADB login-button action timed out")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail=f"adb not found at '{ADB_PATH}'")


def _login_bkash_workflow(uid: int):
    """Wake and return Home, then run the guarded login flow with one bounded retry."""
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")
    if not _LOGIN_FLOW_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A bKash login flow is already running")

    steps = []
    current_step = "android_home"

    def fail(status_code, message):
        raise HTTPException(
            status_code=status_code,
            detail={"step": current_step, "message": message, "steps": steps},
        )

    try:
        for attempt in range(LOGIN_MAX_RESTARTS + 1):
            attempt_number = attempt + 1
            current_step = "android_home"
            home = _ensure_android_home()
            steps.append({"step": "android_home", "ok": True, "attempt": attempt_number, **home})

            current_step = "launch"
            launch = launch_bkash(uid)
            steps.append({"step": "screen_awake", "ok": launch["screen_awake"], "woke": launch["screen_woken"]})
            steps.append({"step": "launch", "ok": True, "attempt": attempt_number})

            current_step = "wait_for_login_page"
            page_started = time.monotonic()
            page_deadline = page_started + LOGIN_PAGE_TIMEOUT
            time.sleep(min(LOGIN_INITIAL_WAIT, max(0.0, page_deadline - time.monotonic())))
            page = None
            page_polls = 0
            last_page_error = None
            while time.monotonic() < page_deadline:
                page_polls += 1
                try:
                    page = detect_bkash_page(uid).get("page")
                    last_page_error = None
                except HTTPException as exc:
                    page = None
                    last_page_error = str(exc.detail)
                if page in {"Login-Pin-Page", "Home-Page", "OTP-Page", "Landing-Page"}:
                    break
                if time.monotonic() < page_deadline:
                    time.sleep(min(LOGIN_POLL_INTERVAL, max(0.0, page_deadline - time.monotonic())))
            initial_step = {
                "step": "initial_page",
                "ok": page in {"Login-Pin-Page", "Home-Page"},
                "page": page,
                "attempt": attempt_number,
                "poll_attempts": page_polls,
                "seconds": round(time.monotonic() - page_started, 2),
            }
            if last_page_error:
                initial_step["last_error"] = last_page_error
            steps.append(initial_step)

            if page == "Home-Page":
                return {"ok": True, "uid": uid, "page": page, "already_logged_in": True, "steps": steps}
            if page == "OTP-Page":
                fail(409, "bKash requires an OTP step; no OTP automation was attempted")
            if page == "Landing-Page":
                fail(409, "bKash is on its landing page; expected the registered PIN page")
            if page != "Login-Pin-Page":
                if attempt < LOGIN_MAX_RESTARTS:
                    steps.append({"step": "restart", "ok": True, "reason": "page state was not confirmed within 60 seconds"})
                    continue
                fail(504, f"Did not reach the registered PIN page before timeout; last page: {page}")

            current_step = "input_pin"
            entered_at = _PIN_TAPPED_USERS.get(uid)
            pin_already_entered = entered_at is not None and time.monotonic() - entered_at <= 120
            if pin_already_entered:
                steps.append({"step": "input_pin", "ok": True, "already_entered": True})
            else:
                pin_result = input_login_pin(uid)
                steps.append({"step": "input_pin", "ok": True, "digits_tapped": pin_result["digits_tapped"]})

            current_step = "tap_next"
            tap_result = login_tap(uid)
            steps.append({"step": "tap_next", "ok": True, "login_tap_sent": tap_result["login_tap_sent"]})

            current_step = "wait_for_home_page"
            result_started = time.monotonic()
            result_deadline = result_started + LOGIN_RESULT_TIMEOUT
            time.sleep(min(LOGIN_INITIAL_WAIT, max(0.0, result_deadline - time.monotonic())))
            page = None
            result_polls = 0
            last_page_error = None
            while time.monotonic() < result_deadline:
                result_polls += 1
                try:
                    page = detect_bkash_page(uid).get("page")
                    last_page_error = None
                except HTTPException as exc:
                    page = None
                    last_page_error = str(exc.detail)
                if page in {"Home-Page", "OTP-Page", "Landing-Page"}:
                    break
                if time.monotonic() < result_deadline:
                    time.sleep(min(LOGIN_POLL_INTERVAL, max(0.0, result_deadline - time.monotonic())))
            final_step = {
                "step": "final_page",
                "ok": page == "Home-Page",
                "page": page,
                "attempt": attempt_number,
                "poll_attempts": result_polls,
                "seconds": round(time.monotonic() - result_started, 2),
            }
            if last_page_error:
                final_step["last_error"] = last_page_error
            steps.append(final_step)

            if page == "Home-Page":
                return {"ok": True, "uid": uid, "page": page, "steps": steps}
            if page == "OTP-Page":
                fail(409, "bKash requires an OTP step; no OTP automation was attempted")
            if page == "Landing-Page":
                fail(409, "bKash returned to its landing page after PIN submission")
            if attempt < LOGIN_MAX_RESTARTS:
                steps.append({"step": "restart", "ok": True, "reason": "Home-Page was not confirmed within 60 seconds"})
                continue
            fail(504, f"Login did not reach Home-Page before timeout; last page: {page}")

        fail(504, "Login flow exhausted its single restart")
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "steps" in exc.detail:
            raise
        fail(exc.status_code, str(exc.detail))
    finally:
        _LOGIN_FLOW_LOCK.release()


@app.post("/run-bkash")
def run_bkash(req: RunRequest):
    return launch_bkash(req.uid)


@app.post("/login-bkash")
def login_bkash(req: RunRequest):
    """Open bKash for the selected Android profile before page detection."""
    result = launch_bkash(req.uid)
    result["message"] = "bKash opened; complete sign-in manually in the app if prompted"
    return result


@app.post("/login-bkash/{uid}")
def login_bkash_flow(uid: int):
    """Run login and return only the success boolean."""
    try:
        return bool(_login_bkash_workflow(uid).get("ok"))
    except HTTPException:
        return False
    except Exception:
        return False


@app.post("/debug/bkash-login/{uid}")
def debug_bkash_login_flow(uid: int):
    """Run the same login flow and return detailed, secret-free step results."""
    try:
        return _login_bkash_workflow(uid)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "steps" in exc.detail:
            return {"ok": False, "uid": uid, **exc.detail}
        return {"ok": False, "uid": uid, "error": str(exc.detail)}
    except Exception:
        return {"ok": False, "uid": uid, "error": "Unexpected internal error; check service logs"}


@app.get("/run-bkash/{uid}")
def run_bkash_get(uid: int):
    return launch_bkash(uid)


@app.get("/login-bkash/{uid}")
def login_bkash_get(uid: int):
    """Open bKash for a profile before page detection."""
    result = launch_bkash(uid)
    result["message"] = "bKash opened; complete sign-in manually in the app if prompted"
    return result


@app.get("/detect-page/{uid}")
def detect_page(uid: int):
    """Return a safe page classification; never return screenshot or field contents."""
    return detect_bkash_page(uid)


@app.get("/health")
def health():
    try:
        proc = _adb(["get-state"], timeout=5)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=str(e))
    state = (proc.stdout or "").strip()
    return {"ok": state == "device", "device": ADB_DEVICE_SERIAL, "state": state}
