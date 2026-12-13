"""Two minimal UDP user agents for the isolated Asterisk control call."""
import re
import socket
import struct
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

# Map extension 1001/1002 to unprivileged SIP ports 6001/6002.
SIP_OFFSET = 5000
PBX = socket.gethostbyname("asterisk")
IP = socket.gethostbyname(socket.gethostname())
FF = ["ffmpeg", "-nostdin", "-loglevel", "error"]


def udp(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((IP, port))
    sock.settimeout(6)
    return sock


def field(msg, key):
    match = re.search(rf"^{key}: *([^\r\n]+)", msg, re.M | re.I)
    if not match:
        raise ValueError(f"Missing {key} in {msg}")
    return match[1]


def receive(sock, prefix):
    while True:
        msg = sock.recv(16384).decode()
        if not msg.startswith("SIP/2.0 1"):
            break
    if not msg.startswith(prefix):
        raise RuntimeError(msg)
    return msg


def send(sock, headers, body=""):
    if body:
        headers.append("Content-Type: application/sdp")
    message = "\r\n".join(headers) + f"\r\nContent-Length: {len(body)}\r\n\r\n{body}"
    sock.sendto(message.encode(), (PBX, 5060))


def contact(sock):
    port = sock.getsockname()[1]
    return f"<sip:{port - SIP_OFFSET}@{IP}:{port}>"


def request(sock, method, uri, to, call_id, body="", seq=1, branch=None):
    port = sock.getsockname()[1]
    send(sock, [
        f"{method} {uri} SIP/2.0",
        f"Via: SIP/2.0/UDP {IP}:{port};branch=z9hG4bK{branch or uuid.uuid4().hex}",
        "Max-Forwards: 70",
        f"From: <sip:{port - SIP_OFFSET}@{PBX}>;tag={call_id[:10]}",
        f"To: {to}",
        f"Call-ID: {call_id}",
        f"CSeq: {seq} {method}",
        f"Contact: {contact(sock)}",
    ], body)


def answer(sock, msg, body=""):
    to = field(msg, "To")
    if ";tag=" not in to:
        to += ";tag=receiver"
    headers = [f"{k}: {field(msg, k)}" for k in ("Via", "From", "Call-ID", "CSeq")]
    send(sock, ["SIP/2.0 200 OK", *headers, f"To: {to}", f"Contact: {contact(sock)}"], body)


def sdp(audio, video, pt, direction):
    lines = ["v=0", f"o=test 1 1 IN IP4 {IP}", "s=control", f"c=IN IP4 {IP}", "t=0 0"]
    if audio:
        lines += [f"m=audio {audio} RTP/AVP 8", "a=rtpmap:8 PCMA/8000", "a=sendrecv"]
    lines += [f"m=video {video} RTP/AVP {pt}", f"a=rtpmap:{pt} H264/90000",
              f"a=fmtp:{pt} packetization-mode=1;profile-level-id=42c01f", f"a={direction}"]
    return "\r\n".join(lines) + "\r\n"


def media(msg):
    audio = re.search(r"m=audio ([1-9]\d*) RTP/AVP 8\b", msg)
    video = re.search(r"m=video ([1-9]\d*) RTP/AVP (\d+)", msg)
    if not audio or not video or f"a=rtpmap:{video[2]} H264/90000" not in msg:
        raise ValueError(f"Expected PCMA and H.264 in {msg}")
    return int(audio[1]), int(video[1]), video[2]


def process(stack, args, **kwargs):
    proc = subprocess.Popen(FF + args, **kwargs)
    stack.callback(proc.wait)
    stack.callback(proc.kill)
    return proc


def test_call(stack):
    caller, target = [stack.enter_context(udp(n)) for n in (6001, 6002)]
    for sock in (caller, target):
        number = sock.getsockname()[1] - SIP_OFFSET
        request(sock, "REGISTER", f"sip:{PBX}", f"<sip:{number}@{PBX}>", uuid.uuid4().hex)
        receive(sock, "SIP/2.0 200")
        print("REGISTER OK", number)

    a, b = [stack.enter_context(udp(n)) for n in (4000, 4002)]
    cid = uuid.uuid4().hex
    uri = f"sip:1002@{PBX}"
    request(caller, "INVITE", uri, f"<{uri}>", cid, sdp(4000, 4400, 99, "sendonly"))
    invite = receive(target, "INVITE")
    b_port, _, pt = media(invite)
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    desc = folder / "video.sdp"
    desc.write_bytes(sdp(None, 4200, pt, "recvonly").encode())
    decoder = process(stack, [
        "-protocol_whitelist", "file,udp,rtp", "-analyzeduration", "300000",
        "-i", str(desc), "-frames:v", "15", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"
    ], stdout=subprocess.PIPE)
    # Check actual receiver sockets before answering the INVITE.
    for _ in range(100):
        ports = {int(row.split()[1].split(":")[1], 16)
                 for row in Path("/proc/net/udp").read_text().splitlines()[1:]}
        if {4200, 4201} <= ports and decoder.poll() is None:
            break
        time.sleep(0.02)
    else:
        raise RuntimeError("FFmpeg did not bind 4200/4201")

    answer(target, invite, sdp(4002, 4200, pt, "recvonly"))
    ok = receive(caller, "SIP/2.0 200")
    a_port, v_port, tx_pt = media(ok)
    to = field(ok, "To")
    remote = field(ok, "Contact").split("<")[1].split(">")[0]
    request(caller, "ACK", remote, to, cid)
    receive(target, "ACK")
    print(f"INVITE OK, H.264 payload {tx_pt} -> {pt}")

    process(stack, [
        "-re", "-f", "lavfi", "-i", "testsrc2=size=640x480:rate=15", "-t", "6",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "15",
        "-payload_type", tx_pt, "-f", "rtp", f"rtp://{PBX}:{v_port}?localrtpport=4400"
    ], stdout=subprocess.DEVNULL)
    for i in range(25):
        for sock, port, src in ((a, a_port, 1), (b, b_port, 2)):
            packet = struct.pack("!BBHII", 128, 8, i, 160*i, src)
            sock.sendto(packet + bytes([src]) * 160, (PBX, port))
        time.sleep(0.02)
    for sock, expected in ((a, 2), (b, 1)):
        packet = sock.recv(2048)
        if packet[1] & 127 != 8 or not packet.endswith(bytes([expected]) * 160):
            raise RuntimeError("Missing opposite endpoint's PCMA payload")
    print("PCMA OK in both directions")

    raw, _ = decoder.communicate(timeout=10)
    size = 640 * 480 * 3 // 2
    if decoder.returncode or len(raw) != 15 * size or raw[:size] == raw[-size:]:
        raise RuntimeError(f"Missing moving YUV420P frames ({len(raw)} bytes)")
    print("VIDEO OK: 15 moving frames, 640x480 YUV420P")
    request(caller, "BYE", remote, to, cid, seq=2)
    answer(target, receive(target, "BYE"))
    receive(caller, "SIP/2.0 200")
    print("BYE OK")


if __name__ == "__main__":
    with ExitStack() as stack:
        test_call(stack)
