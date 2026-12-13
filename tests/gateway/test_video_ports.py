"""Run inside the gateway image. Only the container loopback is used."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import os
import select
import signal
import socket
import subprocess
import time
import unittest
from unittest.mock import patch

from src.config import load
from src.sip_video import VideoPorts, select_video, start_receiver


@contextmanager
def receiver(pool):
    msg = ("INVITE sip:1002@lab SIP/2.0\nContent-Type: application/sdp\n\n"
           "v=0\nc=IN IP4 127.0.0.1\nt=0 0\nm=video 4400 RTP/AVP 99\n"
           "a=rtpmap:99 H264/90000\na=fmtp:99 packetization-mode=1\na=sendonly\n")
    video = replace(load().video, rtp_port_range=(4200, 4203), width=160, height=120, fps=15)
    port = pool.acquire()
    assert port is not None
    proc = start_receiver(select_video(msg), video, port)
    assert proc is not None
    try:
        yield port, proc.stdout
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
        pool.release(port)


@contextmanager
def camera(color, port):
    command = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi",
        "-i", f"color={color}:s=160x120:r=15", "-t", "15", "-c:v", "libx264",
        "-preset", "ultrafast", "-tune", "zerolatency", "-g", "5",
        "-payload_type", "99", "-f", "rtp", f"rtp://127.0.0.1:{port}?localrtpport=4400",
    ]
    with subprocess.Popen(command, stdout=subprocess.DEVNULL) as proc:
        try:
            yield proc
        finally:
            proc.kill()


def read_frame(pipe):
    frame = bytearray()
    deadline = time.monotonic() + 4
    while len(frame) < 28800:
        if not select.select([pipe], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError("No complete YUV420P frame")
        chunk = os.read(pipe.fileno(), 28800 - len(frame))
        if not chunk:
            raise EOFError("Decoder stopped")
        frame.extend(chunk)
    return frame


class TestPorts(unittest.TestCase):
    def test_complete_pairs_and_quarantine(self):
        pool = VideoPorts((4200, 4204))
        self.assertEqual(pool.acquire(), 4200)
        self.assertEqual(pool.acquire(), 4202)
        self.assertIsNone(pool.acquire())
        pool.release(4200)
        self.assertIsNone(pool.acquire())
        with patch("src.sip_video.time.monotonic", return_value=time.monotonic() + 31):
            self.assertEqual(pool.acquire(), 4200)
            self.assertIsNone(pool.acquire())

    def test_busy_rtp_or_rtcp(self):
        for busy in (4200, 4201):
            with self.subTest(busy=busy), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind(("0.0.0.0", busy))
                self.assertEqual(VideoPorts((4200, 4203)).acquire(), 4202)
                self.assertIsNone(VideoPorts((4200, 4201)).acquire())

    def test_continuous_previous_stream(self):
        self.check_previous_stream(paused=False)

    def test_previous_stream_resumes_after_answer(self):
        self.check_previous_stream(paused=True)

    def check_previous_stream(self, paused):
        pool = VideoPorts((4200, 4203))
        with ExitStack() as stack:
            with receiver(pool) as (port, first):
                previous = stack.enter_context(camera("red", port))
                red = read_frame(first)
                self.assertGreater(red[24000], red[19200])
                if paused:
                    previous.send_signal(signal.SIGSTOP)
            with receiver(pool) as (new_port, second):
                self.assertNotEqual(port, new_port)
                if paused:
                    time.sleep(.2)
                    previous.send_signal(signal.SIGCONT)
                self.assertFalse(select.select([second], [], [], .6)[0])
                self.assertIsNone(previous.poll())
                # Both pairs have now been selected. Even after the cooldown,
                # ongoing traffic on the first pair must prevent reuse.
                with patch("src.sip_video.time.monotonic", return_value=time.monotonic() + 31):
                    self.assertIsNone(pool.acquire())
                stack.close()
                with camera("blue", new_port):
                    blue = read_frame(second)
                    self.assertGreater(blue[19200], blue[24000])
