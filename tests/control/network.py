"""Local deterministic impairment of the synthetic caller's video RTP only."""
from collections import deque
from contextlib import contextmanager
import select
import socket
import threading
import time
from uuid import uuid4

from call import udp, request, receive, field, sdp


class Direct:
    """Send SIP to the gateway container instead of the registrar."""

    def __init__(self, sock):
        self.socket = sock
        self.host = socket.gethostbyname("gateway")

    def sendto(self, packet, destination):
        return self.socket.sendto(packet, (self.host, 5062))

    def __getattr__(self, name):
        return getattr(self.socket, name)


def second_call():
    with udp(6003) as sock:
        caller = Direct(sock)
        cid = uuid4().hex
        uri = f"sip:1002@{caller.host}:5062"
        request(caller, "INVITE", uri, f"<{uri}>", cid, sdp(4010, 4410, 99, "sendonly"), branch=cid)
        result = receive(caller, "SIP/2.0 486")
        request(caller, "ACK", uri, field(result, "To"), cid, branch=cid)
        print("Second call rejected with 486")


@contextmanager
def impair(host, port, drop_every, delay):
    # No privileged network changes. Never forward a packet outside the lab.
    pending = deque()
    stopped = threading.Event()
    counts = [0, 0, 0]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", 4600))

        output = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        output.bind(("0.0.0.0", 4400))

        def worker():
            while not stopped.is_set() or pending:
                now = time.monotonic()
                while pending and pending[0][0] <= now:
                    output.sendto(pending.popleft()[1], (host, port))
                    counts[2] += 1
                wait = max(0, pending[0][0] - now) if pending else .05
                if select.select([sock], [], [], wait)[0]:
                    data = sock.recv(65536)
                    counts[0] += 1
                    if drop_every and counts[0] % drop_every == 0:
                        counts[1] += 1
                    else:
                        pending.append((time.monotonic() + delay, data))

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stopped.set()
            thread.join(2)
            output.close()
        print("RTP received/dropped/sent", counts)
        assert not thread.is_alive() and counts[2] > 0
        assert counts[0] == counts[1] + counts[2]
        if drop_every:
            assert counts[1] > 0
