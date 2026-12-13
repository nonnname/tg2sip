"""Send real audio and video to the gateway. The sink controls the sequence."""
import re
import socket
import subprocess
import time
import uuid

from network import Direct, impair, second_call
from call import PBX, FF, udp, request, receive, answer, sdp, field, media


def answer_reverse(caller):
    """Answer a real PJSIP INVITE triggered by a simulated Telegram caller."""
    caller = Direct(caller)
    invite = receive(caller, "INVITE")
    assert field(invite, "X-TG-ID") == "123456"
    audio = re.search(r"m=audio (\d+) RTP/AVP [^\r\n]*\b8\b", invite)[1]
    answer(caller, invite, sdp(4000, 0, 99, "inactive").split("m=video")[0])
    receive(caller, "ACK")
    subprocess.run(FF + [
        "-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000",
        "-t", "3", "-c:a", "pcm_alaw", "-f", "rtp", f"rtp://{caller.host}:{audio}?localrtpport=4000",
    ], check=True, stdout=subprocess.DEVNULL, timeout=7)
    answer(caller, receive(caller, "BYE"))


def make_call(caller, case):
    if case.startswith("reverse-"):
        return answer_reverse(caller)
    duration = {
        "soak": "1800", "soak-hd": "1800", "drop": "9", "repeat": "2", "loopback": "8", "doorphone": "30",
    }.get(case, "3")
    if case.startswith("camera-"):
        duration = "10" if case == "camera-rtsp" else "6"
    sizes = {"480p": "640x480", "720p": "1280x720", "1080p": "1920x1080"}
    if case in sizes or case in ("loss", "delay"):
        duration = "7"
    host = PBX
    if case in ("direct", "disabled", "unsupported", "legacy", "timeout", "decline"):
        caller = Direct(caller)
        host = caller.host
    cid = uuid.uuid4().hex
    uri = f"sip:1002@{host}"
    offer = sdp(4000, 4400, 99, "sendonly")
    if case == "mode0":
        offer = sdp(4000, 4400, 113, "sendonly").replace("mode=1", "mode=0")
    if case in ("main", "high"):
        offer = offer.replace("42c01f", "4d401f" if case == "main" else "64001f")
    if case == "unsupported":
        offer = offer.replace("H264/90000", "VP8/90000")
    if case == "disabled":
        offer = offer.replace("m=video 4400", "m=video 0")
    if case == "audio" or case.startswith("camera-"):
        offer = offer.split("m=video")[0]
    request(caller, "INVITE", uri, f"<{uri}>", cid, offer, branch=cid)
    if case == "cancel":
        while True:
            status = caller.recv(16384).decode().split()[1]
            if status == "180":
                break
            assert status == "100"
        time.sleep(.2)
        request(caller, "CANCEL", uri, f"<{uri}>", cid, branch=cid)
        receive(caller, "SIP/2.0 200")
        rejected = receive(caller, "SIP/2.0 487")
        request(caller, "ACK", uri, field(rejected, "To"), cid, branch=cid)
        return
    if case in ("decline", "timeout"):
        rejected = receive(caller, "SIP/2.0 480")
        request(caller, "ACK", uri, field(rejected, "To"), cid, branch=cid)
        return
    ok = receive(caller, "SIP/2.0 200")
    to = field(ok, "To")
    remote = field(ok, "Contact").split("<")[1].split(">")[0]
    request(caller, "ACK", remote, to, cid)
    audio = re.search(r"m=audio (\d+) RTP/AVP 8\b", ok)[1]
    sound = "sine=frequency=440:sample_rate=8000"
    if case in ("loopback", "doorphone"):
        sound += ",asetnsamples=n=160,volume='if(lt(mod(t,1),0.18),1,0)':eval=frame"
    command = FF + ["-re", "-f", "lavfi", "-i", sound]
    if case in ("disabled", "unsupported", "legacy"):
        assert not re.search(r"m=video [1-9]", ok), ok
    if "m=video " in offer and case not in ("busy-rtp", "busy-rtcp", "disabled", "unsupported", "legacy"):
        size = sizes.get("720p" if case == "soak-hd" else case, "640x480")
        profile = case if case in ("main", "high") else "baseline"
        preset = "veryfast" if profile != "baseline" else "ultrafast"
        _, video, pt = media(ok)
        if case == "direct":
            section = ok.split("m=video ", 1)[1].split("\nm=", 1)[0].splitlines()
            assert "a=recvonly" in section, section
        if case == "mode0":
            assert pt == "113"
        bitrate = {"480p": "1200k", "720p": "2500k", "soak-hd": "2500k", "1080p": "4500k"}.get(case, "1200k")
        pattern = f"testsrc2=size={size}:rate=15"
        if case == "doorphone":
            pattern += (",drawbox=x=0:y=0:w=iw:h=74:color=black@0.8:t=fill"
                        r",drawtext=font=DejaVuSans:fontsize=28:fontcolor=white:x=16:y=20:"
                        r"text='Intercom   %{pts\:hms}   #%{n}'")
        if case in ("loopback", "doorphone"):
            box_y = 82 if case == "doorphone" else 0
            pattern += f",drawbox=0:{box_y}:128:128:white:t=fill:enable='lt(mod(t,1),0.2)'"
        command += [
            "-re", "-f", "lavfi", "-i", pattern,
            "-t", "2" if case == "drop" else duration, "-map", "1:v", "-c:v", "libx264",
            "-profile:v", profile, "-preset", preset, "-tune", "zerolatency", "-g", "15",
            "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
            *(["-x264-params", "slice-max-size=1000", "-rtpflags", "h264_mode0"] if case == "mode0" else []),
            "-payload_type", pt, "-f", "rtp", f"rtp://{host}:{video}?localrtpport=4400",
        ]
    command += ["-t", duration, "-map", "0:a", "-c:a", "pcm_alaw", "-f", "rtp",
                f"rtp://{host}:{audio}?localrtpport=4000"]
    # Asterisk can remove rejected video using an immediate re-INVITE.
    if case.startswith("busy") and "m=video 0 " not in ok:
        update = receive(caller, "INVITE")
        assert "m=video 0 " in update
        answer(caller, update, offer.replace("m=video 4400", "m=video 0"))
        receive(caller, "ACK")
    if case in ("loopback", "doorphone"):
        # FFmpeg otherwise preloads about half a second independently per input.
        for index in reversed([i for i, option in enumerate(command) if option == "-re"]):
            command[index + 1:index + 1] = ["-readrate_initial_burst", "0.001"]
    if case == "doorphone":
        if play_intercom(caller, command):
            request(caller, "BYE", remote, to, cid, seq=2)
            receive(caller, "SIP/2.0 200")
        return
    if case == "second":
        second_call()
    if case in ("loss", "delay"):
        command[command.index("-payload_type") + 4] = "rtp://127.0.0.1:4600?localrtpport=4410"
        with impair(host, video, 50 if case == "loss" else 0, .12 if case == "delay" else 0):
            subprocess.run(command, check=True, timeout=12, stdout=subprocess.DEVNULL)
    elif case == "loopback":
        from return_audio import check_tone

        command[-1] = command[-1].replace("localrtpport=4000", "localrtpport=4004")
        with udp(4000) as listener, subprocess.Popen(command, stdout=subprocess.DEVNULL) as sender:
            check_tone(listener)
            assert sender.wait(timeout=12) == 0
    else:
        subprocess.run(command, check=True, timeout=int(duration) + 10, stdout=subprocess.DEVNULL)
    request(caller, "BYE", remote, to, cid, seq=2)
    receive(caller, "SIP/2.0 200")


def play_intercom(caller, command):
    """Stop the generator immediately when the resident hangs up."""
    import select
    with subprocess.Popen(command, stdout=subprocess.DEVNULL) as sender:
        try:
            while sender.poll() is None:
                if select.select([caller], [], [], .2)[0]:
                    msg = caller.recv(16384).decode()
                    if msg.startswith("BYE "):
                        answer(caller, msg)
                        return False
                    if msg.startswith("OPTIONS "):
                        answer(caller, msg)
            if sender.returncode:
                raise RuntimeError(f"FFmpeg exited {sender.returncode}")
            return True
        finally:
            if sender.poll() is None:
                sender.kill()


def main():
    for _ in range(60):
        try:
            control = socket.create_connection(("gateway", 9000), timeout=3)
            break
        except OSError:
            time.sleep(.2)
    else:
        raise RuntimeError("Gateway failed to register")

    control.settimeout(1900)
    with control, control.makefile() as cases, udp(6001) as caller:
        request(caller, "REGISTER", f"sip:{PBX}", f"<sip:1001@{PBX}>", uuid.uuid4().hex)
        receive(caller, "SIP/2.0 200")
        for line in cases:
            case = line.strip()
            print(case)
            if case == "PASS":
                break
            make_call(caller, case)
        else:
            raise RuntimeError("Receiver checks failed. Inspect gateway logs.")


if __name__ == "__main__":
    main()
