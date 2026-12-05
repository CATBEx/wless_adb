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

Set `BKASH_PIN` in `.env` locally. Do not commit or share `.env`. The PIN route only taps digits after it verifies the registered bKash login PIN screen; it does not press the login/confirmation button.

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

This launches bKash, waits for either the verified registered PIN page or an already signed-in Home page, enters the configured five-digit PIN only on the verified PIN page, taps the uniquely identified Next button, and waits for `Home-Page`. The detailed debug response includes step status and page names only. If bKash requests an OTP or shows another unexpected page, the flow stops without attempting that step.

Every bKash launch checks Android's power state first. If the screen is asleep, the service sends a wake event and verifies the screen is awake before launching the app. Launch responses include `screen_awake` and `screen_woken`; the service does not unlock the phone.

For the same flow with detailed, secret-free step results, use the debug endpoint instead:

```bash
curl -X POST http://127.0.0.1:9980/debug/bkash-login/10
```

Use either endpoint for a run. If a recent run entered the PIN but failed before the Next tap, the debug flow reuses that in-memory state for up to 120 seconds rather than entering the PIN again.

If a response fails at `tap_next` after `input_pin` succeeded, the PIN digits have already been entered. Retry only `POST /login-tap/{uid}` within 120 seconds and without restarting the service; do not rerun the full flow, which would enter the PIN again. The tap endpoint also verifies the registered PIN page and requires the unique Next target to be enabled.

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
