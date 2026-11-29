import os
import sys
import time

import ngrok
import yaml

DEFAULT_DOMAIN = "johnetta-proexperimentation-bonnie.ngrok-free.dev"


def ensure_authtoken():
    """Ensure NGROK_AUTHTOKEN is populated from env or standard config file."""
    if not os.environ.get("NGROK_AUTHTOKEN"):
        for cfg_file in [
            os.path.expanduser("~/Library/Application Support/ngrok/ngrok.yml"),
            os.path.expanduser("~/.config/ngrok/ngrok.yml"),
            os.path.expanduser("~/.ngrok2/ngrok.yml"),
        ]:
            if os.path.exists(cfg_file):
                try:
                    with open(cfg_file, "r") as f:
                        cfg = yaml.safe_load(f)
                    token = cfg.get("agent", {}).get("authtoken") or cfg.get(
                        "authtoken"
                    )
                    if token:
                        os.environ["NGROK_AUTHTOKEN"] = token
                        break
                except Exception:
                    pass


def connect_ngrok(port: int = 8000, domain: str = DEFAULT_DOMAIN):
    ensure_authtoken()
    forwarder = ngrok.forward(
        f"0.0.0.0:{port}", authtoken_from_env=True, domain=domain
    )
    print(f"Available at: {forwarder.url()}", flush=True)
    return forwarder


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    forwarder = connect_ngrok(port=port)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down ngrok tunnel...")
