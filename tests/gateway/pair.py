"""Offline local WebRTC loop with two actual NTgCalls endpoints."""
import asyncio
from array import array
from dataclasses import replace
import logging
import math
import os
import struct
import time
import zlib
import ntgcalls as n
from src.audio_bridge import JitterBuffer
from src.config import load
from src.telegram_media import TelegramMedia, _media


class Peer(TelegramMedia):
    def __init__(self, video):
        super().__init__(JitterBuffer(48000), asyncio.get_running_loop(), video=video)
        self.pictures = []
        self.sound = 0
        self.first_sound = self.first_picture = None
        self.flashes = []
        self.beeps = []

    def _playback_media(self):
        return _media(microphone=self._audio_external(), camera=n.VideoDescription(
            media_source=n.MediaSource.EXTERNAL, width=320, height=240, fps=15,
            input="", keep_open=False))

    def _on_frames(self, chat_id, mode, device, frames):
        if mode == n.StreamMode.PLAYBACK:
            for frame in frames:
                if device == n.StreamDevice.CAMERA:
                    if not self.pictures:
                        self.first_picture = time.monotonic()
                    data = bytes(frame.data)
                    self.pictures.append(zlib.crc32(data))
                    now = time.monotonic()
                    offset = (46 * 320 if os.getenv("LAB_SUITE") == "manual" else 0) + 4
                    if sum(data[offset:offset+20]) > 220 * 20 and (not self.flashes or now - self.flashes[-1] > .7):
                        self.flashes.append(now)
                elif any(frame.data):
                    self.first_sound = self.first_sound or time.monotonic()
                    self.sound += 1
                    now = time.monotonic()
                    if max(array("h", bytes(frame.data))) > 900 and (not self.beeps or now - self.beeps[-1] > .7):
                        self.beeps.append(now)


async def main():
    logging.basicConfig(level=logging.INFO)
    cfg = replace(load().video, enabled=True, width=320, height=240)
    left, right = Peer(cfg), Peer(None)
    left.set_signaling_sender(right.feed_signaling)
    right.set_signaling_sender(left.feed_signaling)
    key = os.urandom(256)
    tone = struct.pack("<480h", *(int(8000*math.sin(i*math.pi/48)) for i in range(480)))
    try:
        for i, peer in enumerate((left, right)):
            await peer.create_call(i+1)
            await peer._ntg.skip_exchange(i+1, key, i == 0)
        for i, peer in enumerate((left, right)):
            await peer.connect(i+1, [], n.NTgCalls.get_protocol().library_versions, True)
            peer.start_tx_pump()
        left._video_task = asyncio.create_task(left._video_pump())
        for i in range(600):
            left.push_capture(tone)
            right.push_capture(tone)
            if i % 7 == 0:
                left._enqueue_video(bytes([40 + i % 170]) * (320*240) + bytes([128]) * (320*120))
            await asyncio.sleep(.01)
        print("received", left.sound, right.sound, len(right.pictures), len(set(right.pictures)))
        assert min(left.sound, right.sound, len(set(right.pictures))) > 5
    finally:
        await left.stop()
        await right.stop()


if __name__ == "__main__":
    asyncio.run(main())
