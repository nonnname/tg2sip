"""Exercise SIP -> tg2sip -> real WebRTC -> local remote, with audio back."""
import asyncio
from dataclasses import replace
import logging
import math
import os
import struct
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import ntgcalls
from src.config import load
from src.gateway import Gateway, State, TelegramSignaling
from src.telegram_media import TelegramMedia
from .pair import Peer


async def main():
    logging.basicConfig(level=logging.INFO)
    cfg = load()
    cfg = replace(cfg, video=replace(cfg.video, rtp_port_range=(4200, 4299), width=320, height=240))
    remote = Peer(None)
    sig = MagicMock(spec=TelegramSignaling)
    sig.resolve_target.return_value = (1, None)
    sig.get_dh_config.return_value = (0, b"", b"")
    versions = ntgcalls.NTgCalls.get_protocol().library_versions
    sig.confirm_call.return_value = ([], versions, True)
    sig.send_signaling_out.side_effect = remote.feed_signaling
    key = os.urandom(256)

    class LocalCall(TelegramMedia):
        async def init_exchange(self, user_id, *args):
            await self._ntg.skip_exchange(user_id, key, True)
            remote.set_signaling_sender(self.feed_signaling)
            return b""

        async def exchange_keys(self, *args):
            await remote.connect(2, [], versions, True)
            remote.start_tx_pump()
            return SimpleNamespace(g_a_or_b=b"", key_fingerprint=0)

    with patch("src.gateway.TelegramSignaling", return_value=sig), patch(
            "src.gateway.TelegramMedia", LocalCall):
        gateway = Gateway(cfg)
        task = asyncio.create_task(gateway.run())
        done = asyncio.Event()

        async def run(reader, writer):
            tone = struct.pack("<480h", *(int(8000*math.sin(i*math.pi/48)) for i in range(480)))
            try:
                started = time.monotonic()
                writer.write(b"doorphone\n" if os.getenv("LAB_SUITE") == "manual" else b"loopback\n")
                await writer.drain()
                while not sig.request_call.called or gateway._state != State.IDLE:
                    if gateway._state == State.BRIDGED:
                        remote.push_capture(tone)
                    await asyncio.sleep(.01)
                print("RTC", remote.sound, len(remote.pictures), len(set(remote.pictures)))
                assert remote.sound > 100 and len(set(remote.pictures)) >= 15
                print("First picture after trigger (ms)", round(1000*(remote.first_picture-started)))
                print("First picture minus first sound (ms)",
                      round(1000*(remote.first_picture-remote.first_sound)))
                offsets = [round(1000 * (flash - min(remote.beeps, key=lambda x: abs(x-flash))))
                           for flash in remote.flashes if flash - started > .6 and remote.beeps]
                print("RTC flash minus beep ms", offsets)
                assert len(offsets) >= 5
                writer.write(b"PASS\n")
                await writer.drain()
            finally:
                writer.close()
                done.set()

        try:
            async with asyncio.timeout(80):
                await remote.create_call(2)
                await remote._ntg.skip_exchange(2, key, False)
                while not gateway._sip._acc or not gateway._sip._acc.getInfo().regIsActive:
                    await asyncio.sleep(.1)
                async with await asyncio.start_server(run, "0.0.0.0", 9000):
                    await done.wait()
        finally:
            task.cancel()
            await task
            await remote.stop()


asyncio.run(main())
