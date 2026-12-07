"""`python3 -m app`: read settings from the environment (and ./.env), then serve."""
import logging
import os
import secrets
from pathlib import Path

from .agents import AgentHub
from .server import make_server
from .service import CaseService
from .store import Store


def load_env(path, env) -> None:
    """Plain KEY=VALUE lines. A variable already in `env` wins."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return
    for line in text.splitlines():
        name, found, value = line.strip().partition("=")
        name, value = name.strip(), value.strip()
        if not found or not name or name.startswith("#"):
            continue
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env.setdefault(name, value)


def settings(env) -> dict:
    def read(name, default=""):
        return (env.get(name) or "").strip() or default

    pin = read("CAFE_OPERATOR_PIN")
    return {"host": read("HOST", "127.0.0.1"), "port": int(read("PORT", "8000")),
            "db_path": read("DB_PATH", "udyami.db"),
            # set only behind a proxy that reports the visitor's address; Render sets RENDER itself
            "trust_proxy": "true" in (read("RENDER").lower(), read("TRUST_PROXY").lower()),
            # demo mode shows the SIMULATED OTP in the reply, so anything unrecognised turns it off
            "demo_mode": read("DEMO_MODE", "1").lower() in ("1", "true", "yes", "on"),
            "pin": pin or f"{secrets.randbelow(10 ** 8):08d}", "pin_generated": not pin}


def main():
    load_env(".env", os.environ)
    config = settings(os.environ)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    store = Store(config["db_path"])
    service = CaseService(store, demo_mode=config["demo_mode"], agents=AgentHub.from_env(os.environ))
    try:
        server = make_server(service, config["host"], config["port"], config["pin"],
                             trust_proxy=config["trust_proxy"])
    except ValueError as e:                                   # e.g. a PIN too short: say why, never the value
        store.close()
        raise SystemExit(f"Not starting: {e}") from None
    print(f"Serving on http://{config['host']}:{server.server_address[1]} "
          f"(demo mode {'on' if config['demo_mode'] else 'off'}; Ctrl-C stops)", flush=True)
    if config["pin_generated"]:
        print(f"Cafe operator PIN for this run: {config['pin']}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
