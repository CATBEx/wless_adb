# Wireless ADB bKash UI helper

This small FastAPI service runs on the VPS, connects to the phone's Wireless ADB endpoint over Tailscale, and listens on `127.0.0.1:9980`.

## VPS setup

```bash
cd ~/wless_adb
source .venv/bin/activate
git pull --ff-only origin main
pip install -r requirements.txt
cp -n .env.example .env
chmod 600 .env
nano .env
```

Set `BKASH_PIN` in `.env` locally. Do not commit or share `.env`. The service only uses the PIN after it verifies the registered bKash PIN page, and never returns or logs the PIN value.

Confirm the phone is reachable and root is available through `su` (the phone may reject `adb root`):

```bash
adb connect 100.111.183.96:5555
adb devices -l
adb -s 100.111.183.96:5555 shell "su -c id"
```

Start the API in the foreground:

```bash
uvicorn app:app --host 127.0.0.1 --port 9980
```

## Login UI flow

Run the complete guarded flow with one UID (the PIN is loaded from the VPS `.env`). This endpoint returns only JSON `true` or `false`:

```bash
curl -X POST http://127.0.0.1:9980/login-bkash/10
```

The full flow wakes the display, sends Android Home, and confirms the launcher before opening bKash for the requested UID. After launch it waits 10 seconds, then checks page state every 3 seconds for up to 60 seconds. It enters the configured five-digit PIN only on the verified PIN page and taps the uniquely identified Next button. After the tap it waits 10 seconds and checks page state every 3 seconds for up to 60 seconds to confirm `Home-Page`. If the expected page is not confirmed, it restarts the flow once, beginning again from a confirmed Android Home screen. A retry enters the PIN only if the registered PIN page is detected again. OTP pages stop the flow without OTP automation.

The standalone launch endpoints also check Android's power state and wake the display if needed. They do not unlock the phone. Full-flow debug results include the Home confirmation, poll counts, attempt number, and detected page names.

For a local USB test from the project directory, run:

```powershell
python .\scripts\local_login_flow.py --uid 10
```

The local script uses `C:\tools\platform-tools\adb.exe` by default. Override it with `--adb-path` if platform-tools is elsewhere. It reads `BKASH_PIN` from the project's local `.env`; it does not print the PIN.

For the same flow with detailed, secret-free step results, use the debug endpoint instead:

```bash
curl -X POST http://127.0.0.1:9980/debug/bkash-login/10
```

Use either endpoint for a run. If a recent run entered the PIN but failed before the Next tap, the debug flow reuses that in-memory state for up to 120 seconds rather than entering the PIN again.

For manual step-by-step calls, the PIN digits are entered only on a verified registered PIN page. The PIN step caches the unique Next control from that same page, and `login-tap` taps the cached location after a short wait without a second hierarchy dump. Check the resulting page with `detect-page`.

For manual step-by-step calls, run these on the VPS in another shell:

```bash
curl http://127.0.0.1:9980/health
curl http://127.0.0.1:9980/run-bkash/10
sleep 2
curl http://127.0.0.1:9980/detect-page/10
curl -X POST http://127.0.0.1:9980/input-login-pin/10
curl -X POST http://127.0.0.1:9980/login-tap/10
sleep 2
curl http://127.0.0.1:9980/detect-page/10
```

The PIN input endpoint requires the registered PIN keypad to be visible for the requested Android user. It returns the number of digits tapped and `submitted: false`. The separate `login-tap` endpoint is allowed only within 120 seconds after that service process entered the PIN; it taps only one uniquely identified, enabled Next target on the verified PIN page. It does not return the PIN. Check the resulting page with `detect-page`.

Available routes include `/health`, `/run-bkash/{uid}`, `/detect-page/{uid}`, `POST /input-login-pin/{uid}`, `POST /login-tap/{uid}`, `POST /login-bkash/{uid}`, and `POST /debug/bkash-login/{uid}`. Keep the API bound to loopback and access it from the VPS itself.
