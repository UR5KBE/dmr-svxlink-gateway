#!/usr/bin/env python3
"""TG follow daemon.

Keeps Analog_Bridge's outgoing talkgroup (txTg) in sync with the talkgroup of
the last DMR audio received by MMDVM_Bridge.  This way a reply coming from the
SvxLink reflector is transmitted back on the same DMR talkgroup the audio came
from.

* The MMDVM_Bridge log is tailed (rotation safe).
* Switching is deferred while the gateway itself is transmitting, so that an
  outgoing voice burst is never re-targeted mid-stream.
* When no DMR audio has been heard for TG_FOLLOW_REVERT seconds the txTg falls
  back to TG_FOLLOW_DEFAULT (the "home" talkgroup).
"""

import glob
import json
import os
import re
import socket
import struct
import time

LOG_DIR = os.environ.get("TG_FOLLOW_LOG_DIR", "/var/log/mmdvm")
LOG_GLOB = os.environ.get("TG_FOLLOW_LOG_GLOB", "MMDVM_Bridge-*.log")
AB_HOST = os.environ.get("TG_FOLLOW_HOST", "127.0.0.1")
AB_PORT_OVERRIDE = os.environ.get("TG_FOLLOW_PORT", "").strip()
AB_INFO_GLOB = os.environ.get("TG_FOLLOW_ABINFO", "/tmp/ABInfo_*.json")
DEFAULT_TG = int(os.environ.get("TG_FOLLOW_DEFAULT", "25518"))
REVERT_AFTER = int(os.environ.get("TG_FOLLOW_REVERT", "900"))
POLL = 0.5

RE_HEADER = re.compile(r"received network voice header from \S+ to TG (\d+)")
RE_TX_ON = re.compile(r"DMR, TX state = ON")
RE_TX_OFF = re.compile(r"DMR, TX state = OFF")


def ab_control_port():
    """Return the UDP port Analog_Bridge listens on for TLV control commands.

    Analog_Bridge publishes its live ports in /tmp/ABInfo_<usrp_rx_port>.json,
    where tlv.rx_port is the control/AMBE receive port.  Fall back to the
    classic DVSwitch default (36000) if the file is not available yet.
    """
    if AB_PORT_OVERRIDE:
        return int(AB_PORT_OVERRIDE)
    for info in sorted(glob.glob(AB_INFO_GLOB)):
        try:
            with open(info, "r") as fh:
                data = json.load(fh)
            return int(data["tlv"]["rx_port"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return 36000


def send_tx_tg(tg):
    cmd = f"txTg={tg}".encode("utf-8")
    packet = struct.pack("BB", 0x05, len(cmd)) + cmd
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(packet, (AB_HOST, ab_control_port()))
    finally:
        sock.close()


def newest_log():
    files = glob.glob(os.path.join(LOG_DIR, LOG_GLOB))
    if not files:
        return None
    try:
        return max(files, key=os.path.getmtime)
    except OSError:
        return None


def main():
    current_tg = DEFAULT_TG
    pending_tg = None
    last_rx = time.time()
    tx_active = False

    fh = None
    path = None
    inode = None
    buf = ""
    initial = True

    send_tx_tg(current_tg)
    print(f"tg_follow: started, txTg={current_tg}, control port={ab_control_port()}, revert={REVERT_AFTER}s", flush=True)

    while True:
        new_path = newest_log()
        if new_path is None:
            maybe_revert = True
        else:
            try:
                st = os.stat(new_path)
            except OSError:
                time.sleep(POLL)
                continue

            if fh is None or new_path != path or st.st_ino != inode:
                if fh is not None:
                    # Drain whatever was appended to the old file first.
                    tail = fh.read()
                    if tail:
                        buf += tail
                    fh.close()
                    # Old logs normally end with a newline; drop a torn line.
                    if buf and not buf.endswith("\n"):
                        buf = buf.rsplit("\n", 1)[0] + "\n" if "\n" in buf else ""
                path, inode = new_path, st.st_ino
                fh = open(path, "r", errors="replace")
                if initial:
                    fh.seek(0, os.SEEK_END)
                    initial = False
                    buf = ""

            chunk = fh.read()
            if chunk:
                buf += chunk

            while "\n" in buf:
                line, buf = buf.split("\n", 1)

                if RE_TX_ON.search(line):
                    tx_active = True
                elif RE_TX_OFF.search(line):
                    tx_active = False

                match = RE_HEADER.search(line)
                if match:
                    tg = int(match.group(1))
                    last_rx = time.time()
                    if tg != current_tg:
                        pending_tg = tg

            # Apply a pending switch once the gateway is idle again.
            if pending_tg is not None and not tx_active:
                if pending_tg != current_tg:
                    current_tg = pending_tg
                    send_tx_tg(current_tg)
                    print(f"tg_follow: following DMR TG -> txTg={current_tg}", flush=True)
                pending_tg = None

            maybe_revert = pending_tg is None

        if maybe_revert and current_tg != DEFAULT_TG and \
                time.time() - last_rx > REVERT_AFTER:
            current_tg = DEFAULT_TG
            send_tx_tg(current_tg)
            print(f"tg_follow: idle revert, txTg={current_tg}", flush=True)

        time.sleep(POLL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
