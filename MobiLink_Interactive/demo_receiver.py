"""Temporary local receiver for train_sim.py (NOT the MobiLink controller).

Run in terminal 1:
    python demo_receiver.py
Then in terminal 2:
    python train_sim.py --transport tcp

This receiver exits when the train simulator disconnects.
"""

import argparse
import socket

from protocol import decode_message, ProtocolError


def main():
    parser = argparse.ArgumentParser(description="Temporary TCP receiver for simulated DENM")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.host, args.port))
        server.listen(1)
        print(f"Listening for train updates at {args.host}:{args.port}", flush=True)
        connection, address = server.accept()
        with connection:
            print(f"Connected: {address[0]}:{address[1]}", flush=True)
            with connection.makefile("rb") as stream:
                for raw_line in stream:
                    try:
                        message = decode_message(raw_line)
                    except ProtocolError as exc:
                        print(f"Rejected invalid message: {exc}", flush=True)
                        continue
                    if message["type"] != "DENM":
                        print(f"Ignored message of type {message['type']}", flush=True)
                        continue
                    payload = message["payload"]
                    print(f"RECEIVED DENM | train={payload['train_trip_id']} | "
                          f"station={payload['station_id']} | ETA={payload['eta']} | "
                          f"delay={payload['delay_seconds']}s", flush=True)
    print("Connection closed. Receiver finished.", flush=True)


if __name__ == "__main__":
    main()
