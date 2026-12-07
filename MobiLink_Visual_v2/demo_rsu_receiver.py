"""Phase 3 demo-only RSU receiver, not the full rsu_app.py.

Run two terminals:
    python demo_rsu_receiver.py --rsu RSU_1
    python demo_rsu_receiver.py --rsu RSU_2

It prints TRANSFER_EVENT and verifies that it is addressed to this RSU.
It does not simulate CAM discovery, OBUs or a processing ACK.
"""

from __future__ import annotations

import argparse
import socket
from pathlib import Path

from controller import DEFAULT_SCENARIO, load_controller_config
from protocol import MAX_MESSAGE_BYTES, ProtocolError, decode_message


def main() -> int:
    parser = argparse.ArgumentParser(description="Temporary RSU receiver for Phase 3")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--rsu", required=True, help="Example: RSU_1 or RSU_2")
    parser.add_argument("--max-messages", type=int, default=0, help="0=run until Ctrl+C")
    args = parser.parse_args()
    if args.max_messages < 0:
        parser.error("--max-messages must be >= 0")

    config = load_controller_config(args.scenario)
    matches = [rsu for rsu in config.rsus if rsu.rsu_id == args.rsu]
    if not matches:
        parser.error(f"Unknown RSU ID: {args.rsu}")
    rsu = matches[0]
    received = 0
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((rsu.host, rsu.port))
            listener.listen(5)
            print(f"[{rsu.rsu_id}] Listening on {rsu.host}:{rsu.port}", flush=True)
            while not args.max_messages or received < args.max_messages:
                client, _ = listener.accept()
                with client:
                    client.settimeout(5)
                    with client.makefile("rb") as stream:
                        line = stream.readline(MAX_MESSAGE_BYTES + 1)
                        try:
                            if not line:
                                continue
                            event = decode_message(line)
                            if event["type"] != "TRANSFER_EVENT" or event["receiver_id"] != rsu.rsu_id:
                                print(f"[{rsu.rsu_id}] Ignored unexpected message", flush=True)
                                continue
                            payload = event["payload"]
                            print(f"[{rsu.rsu_id}] TRANSFER_EVENT | trip={payload['train_trip_id']}"
                                  f" | ETA={payload['eta']} | stops={payload['target_stop_ids']}", flush=True)
                            received += 1
                        except ProtocolError as exc:
                            print(f"[{rsu.rsu_id}] Invalid message: {exc}", flush=True)
    except KeyboardInterrupt:
        print(f"\n[{rsu.rsu_id}] Stopped")
    except OSError as exc:
        print(f"[{rsu.rsu_id}] Network error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
