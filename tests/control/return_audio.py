"""Check the remote 500 Hz tone in the return PCMA stream."""
import time


def check_tone(sock):
    deadline = time.monotonic() + 6
    good = 0
    while time.monotonic() < deadline:
        packet = sock.recv(2048)
        if len(packet) < 172 or packet[1] & 127 != 8:
            continue
        # A-law's top bit is the sign. Expect 20 crossings per 20 ms.
        samples = packet[-160:]
        changes = sum(bool((a ^ b) & 128) for a, b in zip(samples, samples[1:]))
        if 18 <= changes <= 22 and len(set(samples)) > 6:
            good += 1
        if good == 20:
            print("Return PCMA OK: 20 packets with 500 Hz tone")
            return
    raise AssertionError(f"Only {good} packets with remote test tone")
