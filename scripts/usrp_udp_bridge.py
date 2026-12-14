#!/usr/bin/env python3
"""
USRP (Analog_Bridge) <-> SvxLink UDP audio bridge.

Replaces the old ALSA/snd-aloop version. No external dependencies.

Directions:
  DMR -> SvxLink : USRP in on USRP_LISTEN_PORT
                   -> resample 8k mono to SVX_RATE stereo
                   -> send to SVX_RX_PORT  (SvxLink Rx1, mode RD = binds port)
  SvxLink -> DMR : listen on SVX_TX_PORT    (SvxLink Tx1, mode WR = sends here)
                   -> downmix + resample SVX_RATE to 8k
                   -> USRP out to USRP_TARGET_PORT with VOX/keyup

USRP: 8 kHz, 16-bit mono, 20 ms (160 samples / 320 bytes) + 32-byte header.
SvxLink UDP audio: SVX_RATE Hz, 16-bit signed, 2 interleaved channels (L,R).

Only integer resampling ratios are used (SVX_RATE must be a multiple of 8000,
e.g. 16000 or 48000), which keeps the CPU load low on small ARM boards.
"""

import os
import socket
import struct
import time
import signal
import threading
from array import array
from collections import deque

USRP_LISTEN_HOST = os.environ.get("USRP_LISTEN_HOST", "127.0.0.1")
USRP_LISTEN_PORT = int(os.environ.get("USRP_LISTEN_PORT", "34001"))
USRP_TARGET_HOST = os.environ.get("USRP_TARGET_HOST", "127.0.0.1")
USRP_TARGET_PORT = int(os.environ.get("USRP_TARGET_PORT", "32001"))

SVX_RX_HOST = os.environ.get("SVX_RX_HOST", "127.0.0.1")
SVX_RX_PORT = int(os.environ.get("SVX_RX_PORT", "34010"))  # SvxLink Rx1 (we send)
SVX_TX_HOST = os.environ.get("SVX_TX_HOST", "127.0.0.1")
SVX_TX_PORT = int(os.environ.get("SVX_TX_PORT", "34011"))  # SvxLink Tx1 (we listen)

SVX_RATE = int(os.environ.get("SVX_RATE", "16000"))
USRP_RATE = 8000

VOX_THRESH = int(os.environ.get("VOX_THRESH", "40"))
HANG_FRAMES = int(os.environ.get("HANG_FRAMES", "50"))  # 20 ms frames

FRAME_DT = 0.02                     # 20 ms
USRP_SAMPLES = 160                  # 20 ms @ 8 kHz
USRP_AUDIO_BYTES = USRP_SAMPLES * 2

# integer resample factor
if SVX_RATE % USRP_RATE != 0:
    raise SystemExit(f"SVX_RATE={SVX_RATE} must be a multiple of {USRP_RATE}")
FACTOR = SVX_RATE // USRP_RATE

HEADER_FMT = ">4sIIIIIII"
HEADER_SIZE = 32

running = True
_seq = 0
_seq_lock = threading.Lock()


def make_header(keyup=0):
    global _seq
    with _seq_lock:
        seq = _seq
        _seq = (_seq + 1) & 0xFFFFFFFF
    # magic, seq, memory, keyup, talkgroup, type, mpxid, reserved
    return struct.pack(HEADER_FMT, b"USRP", seq, 0, 1 if keyup else 0, 0, 0, 0, 0)


def upsample(arr):
    """Integer-factor linear upsample of array('h')."""
    n = len(arr)
    if n == 0 or FACTOR == 1:
        return arr
    out = array("h", [0]) * (n * FACTOR)
    j = 0
    for i in range(n - 1):
        a = arr[i]
        b = arr[i + 1]
        out[j] = a
        j += 1
        for k in range(1, FACTOR):
            out[j] = int(a + (b - a) * k / FACTOR)
            j += 1
    a = arr[n - 1]
    for _ in range(FACTOR):
        out[j] = a
        j += 1
    return out


def downsample(arr):
    """Integer-factor averaging downsample of array('h')."""
    if FACTOR == 1:
        return arr
    n = len(arr) // FACTOR
    out = array("h", [0]) * n
    f = FACTOR
    for i in range(n):
        base = i * f
        s = 0
        for k in range(f):
            s += arr[base + k]
        out[i] = s // f
    return out


def mono_to_stereo(mono):
    out = array("h", [0]) * (len(mono) * 2)
    out[0::2] = mono
    out[1::2] = mono
    return out


def rms(arr):
    n = len(arr)
    if n == 0:
        return 0
    return int((sum(x * x for x in arr) / n) ** 0.5)


def thread_dmr_to_svx():
    """USRP audio from Analog_Bridge -> SvxLink Rx1 (continuous 20 ms stream)."""
    sock_in = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock_in.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock_in.bind((USRP_LISTEN_HOST, USRP_LISTEN_PORT))
    sock_in.setblocking(False)

    sock_out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    svx_target = (SVX_RX_HOST, SVX_RX_PORT)

    silence = bytes((SVX_RATE // 50) * 2 * 2)  # 20 ms stereo int16 zeros
    next_t = time.monotonic()
    # Queue of 8 kHz mono frames (160 samples each). Preserve every frame
    # received from Analog_Bridge instead of only keeping the latest one.
    q = deque(maxlen=100)  # up to 2 s of buffered audio
    print(
        f"DMR->SVX: USRP {USRP_LISTEN_HOST}:{USRP_LISTEN_PORT} -> "
        f"{SVX_RX_HOST}:{SVX_RX_PORT} ({SVX_RATE} Hz stereo)",
        flush=True,
    )
    while running:
        # Drain all available USRP datagrams into the queue.
        while True:
            try:
                pkt = sock_in.recv(4096)
            except BlockingIOError:
                break
            except OSError:
                break
            if len(pkt) <= HEADER_SIZE:
                continue
            audio = pkt[HEADER_SIZE:]
            # Split into 20 ms (320 byte) frames.
            for off in range(0, len(audio), USRP_AUDIO_BYTES):
                chunk = audio[off:off + USRP_AUDIO_BYTES]
                if len(chunk) < USRP_AUDIO_BYTES:
                    chunk = chunk + b"\x00" * (USRP_AUDIO_BYTES - len(chunk))
                mono = array("h")
                mono.frombytes(chunk)
                q.append(mono)

        now = time.monotonic()
        if now >= next_t:
            if q:
                st = mono_to_stereo(upsample(q.popleft()))
                sock_out.sendto(st.tobytes(), svx_target)
            else:
                sock_out.sendto(silence, svx_target)
            next_t += FRAME_DT
            if next_t < now:
                next_t = now + FRAME_DT
        time.sleep(0.002)


def thread_svx_to_dmr():
    """SvxLink Tx1 UDP audio -> USRP to Analog_Bridge (with VOX/keying)."""
    sock_in = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock_in.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock_in.bind((SVX_TX_HOST, SVX_TX_PORT))
    sock_in.settimeout(0.01)

    sock_out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    usrp_target = (USRP_TARGET_HOST, USRP_TARGET_PORT)

    buf = array("h")            # pending 8 kHz mono samples
    hang_s = HANG_FRAMES * FRAME_DT
    last_active = 0.0
    keyed = False

    def keydown():
        for _ in range(3):
            sock_out.sendto(make_header(0) + b"\x00" * USRP_AUDIO_BYTES, usrp_target)
            time.sleep(0.01)

    print(
        f"SVX->DMR: {SVX_TX_HOST}:{SVX_TX_PORT} -> USRP "
        f"{USRP_TARGET_HOST}:{USRP_TARGET_PORT} (vox={VOX_THRESH} hang={HANG_FRAMES})",
        flush=True,
    )
    while running:
        try:
            pkt, _ = sock_in.recvfrom(8192)
        except socket.timeout:
            pkt = None
        except OSError:
            break

        if pkt:
            usable = len(pkt) // 4 * 4
            st = array("h")
            st.frombytes(pkt[:usable])
            mono = st[0::2]              # SvxLink AUDIO_CHANNEL=0 -> left
            buf.extend(downsample(mono))

        # Process every complete 20 ms frame exactly once.
        now = time.monotonic()
        while len(buf) >= USRP_SAMPLES:
            frame = buf[:USRP_SAMPLES]
            del buf[:USRP_SAMPLES]
            if rms(frame) >= VOX_THRESH:
                last_active = now

            if (now - last_active) < hang_s:
                if not keyed:
                    keyed = True
                    print("VOX KEYUP", flush=True)
                sock_out.sendto(make_header(1) + frame.tobytes(), usrp_target)
            elif keyed:
                keyed = False
                print("VOX KEYDOWN", flush=True)
                keydown()

        # Hang timer can also expire while no audio is arriving at all.
        if keyed and (time.monotonic() - last_active) >= hang_s:
            keyed = False
            print("VOX KEYDOWN", flush=True)
            keydown()

        # Prevent unbounded growth if we are not keyed for a long time.
        if not keyed and len(buf) > USRP_SAMPLES * 10:
            del buf[:]

    if keyed:
        keydown()


def main():
    global running

    def stop(*_):
        global running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    t1 = threading.Thread(target=thread_dmr_to_svx, daemon=True)
    t2 = threading.Thread(target=thread_svx_to_dmr, daemon=True)
    t1.start()
    t2.start()
    print(
        f"USRP<->SvxLink UDP bridge running (usrp=8k svx={SVX_RATE} factor={FACTOR})",
        flush=True,
    )
    while running:
        time.sleep(0.5)
    time.sleep(0.1)


if __name__ == "__main__":
    main()
