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

Run these on the VPS in another shell:

```bash
curl http://127.0.0.1:9980/health
curl http://127.0.0.1:9980/run-bkash/10
sleep 2
curl http://127.0.0.1:9980/detect-page/10
curl -X POST http://127.0.0.1:9980/input-login-pin/10
```

The PIN input endpoint requires the registered PIN keypad to be visible for the requested Android user. It returns the number of digits tapped and `submitted: false`; confirm the login manually in bKash. The service returns only page labels and never returns the PIN.

Available pages include `/health`, `/run-bkash/{uid}`, `/detect-page/{uid}`, and `POST /input-login-pin/{uid}`. Keep the API bound to loopback and access it from the VPS itself.
