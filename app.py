"""
bKash launcher — minimal FastAPI service.
Receives a uid and launches bKash for that Android user profile over ADB.
Binds to 127.0.0.1:9980 (same-machine only).
"""
import os
import subprocess

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

ADB_PATH = os.environ.get("ADB_PATH", "adb")
ADB_DEVICE_SERIAL = os.environ.get("ADB_DEVICE_SERIAL", "100.111.183.96:5555")
BKASH_COMPONENT = os.environ.get("BKASH_COMPONENT", "com.bKash.customerapp/.MainActivity")
ADB_TIMEOUT = int(os.environ.get("ADB_TIMEOUT", "20"))

app = FastAPI(title="bKash Launcher", docs_url=None, redoc_url=None, openapi_url=None)


class RunRequest(BaseModel):
    uid: int


def _adb(args, timeout=ADB_TIMEOUT):
    cmd = [ADB_PATH, "-s", ADB_DEVICE_SERIAL] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def launch_bkash(uid: int):
    if uid < 0:
        raise HTTPException(status_code=422, detail="uid must be a non-negative integer")
    try:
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

    return {"ok": True, "uid": uid, "component": BKASH_COMPONENT, "output": combined}


@app.post("/run-bkash")
def run_bkash(req: RunRequest):
    return launch_bkash(req.uid)


@app.get("/run-bkash/{uid}")
def run_bkash_get(uid: int):
    return launch_bkash(uid)


@app.get("/health")
def health():
    try:
        proc = _adb(["get-state"], timeout=5)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=str(e))
    state = (proc.stdout or "").strip()
    return {"ok": state == "device", "device": ADB_DEVICE_SERIAL, "state": state}
