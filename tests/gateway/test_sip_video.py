"""Run in the gateway image with the offline lab environment."""
import asyncio
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import yaml
from pyrogram.raw import functions, types

from src.audio_bridge import JitterBuffer
from src.check_telegram import amain as check_telegram
from src.config import load
from src.gateway import Gateway, State
from src.sip_video import select_video
from src.telegram_media import TelegramMedia
from src.telegram_signaling import IncomingTgCall, TelegramSignaling


OFFER = """INVITE sip:1002@lab SIP/2.0
Content-Type: application/sdp

v=0
o=- 1 1 IN IP4 192.0.2.1
s=-
c=IN IP4 192.0.2.1
t=0 0
m=audio 4000 RTP/AVP 8
a=sendrecv
m=video 4400 RTP/AVP 96 113
a=rtpmap:96 VP8/90000
a=rtpmap:113 H264/90000
a=fmtp:113 packetization-mode=1;profile-level-id=42c01f;sprop-parameter-sets=YWJj,ZA==
a=sendonly
"""


class TestVideo(unittest.TestCase):
    def test_select_and_answer(self):
        offer = select_video(OFFER.replace("\n", "\r\n"))
        self.assertEqual(offer.payload, 113)
        local = ("v=0\r\nm=audio 4002 RTP/AVP 8\r\nc=IN IP4 192.0.2.8\r\n"
                 "m=video 0 RTP/AVP 96\r\n")
        answer = offer.answer(local, 4200)
        self.assertTrue(answer.startswith(local.split("m=video")[0]))
        self.assertIn("m=video 4200 RTP/AVP 113\r\nc=IN IP4 192.0.2.8", answer)
        self.assertIn("a=recvonly", answer)
        self.assertNotIn("sprop", answer)
        self.assertIn("sprop-parameter-sets=YWJj,ZA==", offer.receiver(4200))
        self.assertNotIn("192.0.2.1", offer.receiver(4200))
        with self.assertRaises(ValueError):
            offer.answer(local.split("m=video")[0], 4200)

    def test_local_video_address(self):
        offer = select_video(OFFER)
        local = ("v=0\r\nc=IN IP4 0.0.0.0\r\nm=audio 0 RTP/AVP 8\r\nc=IN IP4 192.0.2.1\r\n"
                 "m=audio 4000 RTP/AVP 8\r\nc=IN IP4 192.0.2.2\r\nm=video 0 RTP/AVP 96\r\n")
        offer = replace(offer, index=3)
        self.assertIn("4200 RTP/AVP 113\r\nc=IN IP4 192.0.2.2", offer.answer(local, 4200))
        for value in ("0.0.0.0", "224.0.0.1", "255.255.255.255", "invalid"):
            with self.assertRaises(ValueError):
                offer.answer(local.replace("192.0.2.2", value), 4200)
        inherited = local.replace("c=IN IP4 192.0.2.2\r\n", "").replace("0.0.0.0", "192.0.2.3")
        self.assertIn("4200 RTP/AVP 113\r\nc=IN IP4 192.0.2.3", offer.answer(inherited, 4200))

    def test_media_address_and_direction_override(self):
        # The origin can be a placeholder while the media address is usable.
        msg = OFFER.replace("192.0.2.1", "0.0.0.0", 1)
        self.assertEqual(select_video(msg).payload, 113)
        hold = msg.replace("c=IN IP4 192.0.2.1", "c=IN IP4 0.0.0.0")
        self.assertIsNone(select_video(hold))
        video = hold.replace("a=sendonly", "c=IN IP4 192.0.2.9\na=sendonly")
        video = video.replace("t=0 0", "t=0 0\na=inactive")
        self.assertEqual(select_video(video).mode, 1)
        for addr in ("224.0.0.1", "0.0.0.0", "bad"):
            self.assertIsNone(select_video(video.replace("192.0.2.9", addr)))

    def test_audio_port_shutdown(self):
        from src.sip_agent import BridgeAudioPort, pj
        # Simulate both an explicitly closed port and SWIG releasing its attributes.
        for port in (SimpleNamespace(_closed=True), SimpleNamespace()):
            frame = SimpleNamespace(size=960)
            BridgeAudioPort.onFrameReceived(port, frame)
            BridgeAudioPort.onFrameRequested(port, frame)
            self.assertEqual((frame.size, frame.type), (0, pj.PJMEDIA_FRAME_TYPE_NONE))

    def test_declined_sections(self):
        for old, new in [
            ("H264", "VP9"), ("sendonly", "inactive"), ("sendonly", "recvonly"),
            ("4400", "0"), ("RTP/AVP", "RTP/SAVP"), ("mode=1", "mode=2"),
            ("42c01f", "bogus"), ("113 H264", "114 H264"),
            ("application/sdp", "text/plain"), ("YWJj", "file:///bad"),
        ]:
            with self.subTest(change=new):
                self.assertIsNone(select_video(OFFER.replace(old, new)))
        self.assertIsNone(select_video(OFFER.split("m=video")[0]))

    def test_config(self):
        config = yaml.safe_load(Path(os.environ["CONFIG_PATH"]).read_text())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            with patch.dict(os.environ, CONFIG_PATH=str(path), VIDEO_SOURCE_CMD="fixture",
                            VIDEO_SOURCE_URL="rtsp://camera.invalid/video"):
                path.write_text(yaml.safe_dump(config))
                self.assertEqual(load().video.source_cmd, "fixture")
                for invalid in ("sipp", "", None, 1):
                    config["video"]["source"] = invalid
                    path.write_text(yaml.safe_dump(config))
                    with self.assertRaisesRegex(ValueError, "video.source"):
                        load()
                config["video"].update(source="SIP")
                path.write_text(yaml.safe_dump(config))
                self.assertEqual(load().video.rtp_port_range, (4200, 4299))
                config["video"]["rtp_port"] = 6200
                path.write_text(yaml.safe_dump(config))
                with self.assertRaisesRegex(ValueError, "rtp_port_range"):
                    load()
                del config["video"]["rtp_port"]
                for bounds in ([6200, 6201], [6200, 6300], [65534, 65535]):
                    config["video"]["rtp_port_range"] = bounds
                    path.write_text(yaml.safe_dump(config))
                    video = load().video
                    self.assertEqual(video.rtp_port_range, tuple(bounds))
                    self.assertFalse(video.enabled or video.source_url or video.source_cmd)
                for bounds in ([4000, 4100], [4100, 4199], [3900, 4200], [1022, 1031],
                               [4201, 4209], [4200, 4200], [4200, 4100], [4200, 65536],
                               [4200], [4200, 4201, 4202], ["4200", 4299], None):
                    with self.subTest(bounds=bounds):
                        config["video"]["rtp_port_range"] = bounds
                        path.write_text(yaml.safe_dump(config))
                        with self.assertRaisesRegex(ValueError, "video.rtp_port_range"):
                            load()


class TestCancellation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        cfg = load()
        with patch("src.telegram_signaling.Client"), patch("src.gateway.SipAgent"):
            self.gw = Gateway(cfg)
        self.sig = self.gw._tg_sig
        self.protocol = cfg.telegram.call_protocol
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.gw._state = State.SIP_RINGING
        self.gw._sip_call = MagicMock()

        async def invoke(query):
            if isinstance(query, functions.phone.RequestCall):
                self.started.set()
                await self.release.wait()
                return SimpleNamespace(phone_call=SimpleNamespace(id=73, access_hash=42))

        self.sig._client.invoke = AsyncMock(side_effect=invoke)

    async def start_request(self):
        self.gw._sip_setup = asyncio.create_task(self.sig.request_call(None, b"", self.protocol))
        await asyncio.wait_for(self.started.wait(), 1)

    async def test_cancel_before_request(self):
        async def resolve(_):
            self.started.set()
            await self.release.wait()

        self.sig.resolve_target = resolve
        self.gw._sip_setup = asyncio.create_task(self.gw._spawn_tg_call("1001", "1002"))
        await asyncio.wait_for(self.started.wait(), 1)
        await self.gw._teardown()
        self.sig._client.invoke.assert_not_awaited()
        self.assertEqual(self.gw._state, State.IDLE)

    async def test_cancel_during_rpc(self):
        await self.start_request()
        teardown = asyncio.create_task(self.gw._teardown())
        await asyncio.sleep(0)
        self.assertEqual(self.gw._state, State.TEARDOWN)
        self.release.set()
        await asyncio.wait_for(teardown, 1)
        self.assertTrue(self.gw._sip_setup.cancelled())
        self.assertEqual(self.sig._client.invoke.await_count, 2)
        discard = self.sig._client.invoke.await_args.args[0]
        self.assertIsInstance(discard, functions.phone.DiscardCall)
        self.assertEqual(discard.peer.id, 73)
        self.assertIsNone(self.sig._call_id)
        self.assertEqual(self.gw._state, State.IDLE)

    async def test_cancel_without_rpc_response(self):
        await self.start_request()
        with patch("src.telegram_signaling._CANCEL_GRACE_S", .01):
            await asyncio.wait_for(self.gw._teardown(), 1)
        self.assertEqual(self.gw._state, State.IDLE)
        self.assertIsNone(self.sig._request_done)
        self.sig.bind_incoming(IncomingTgCall(88, 123, 123456, b"", False))
        self.release.set()
        await asyncio.wait_for(asyncio.gather(*self.sig._late_discards), 1)
        self.assertEqual(self.sig._client.invoke.await_args.args[0].peer.id, 73)
        self.assertEqual(self.sig._call_id, 88)
        self.assertEqual(self.sig._access_hash, 123)
        await self.sig.discard_call()

    async def test_cancel_reverse_before_answer(self):
        gw = self.gw
        gw._loop = asyncio.get_running_loop()
        gw._state = State.TG_RINGING
        gw._generation = 1
        with patch("src.gateway.SIP_ANSWER_TIMEOUT_S", .05):
            gw._incoming_task = asyncio.create_task(gw._dial_sip("sip:1001@lab"))
            await asyncio.sleep(0)
            callback = gw._sip.make_call.call_args.kwargs["on_state"]
            await gw._on_tg_remote_hangup()
            self.assertTrue(gw._incoming_task.cancelled())
            gw._generation += 1
            gw._state = State.BRIDGED
            callback("DISCONNECTED")
            await asyncio.sleep(.08)
            self.assertEqual(gw._state, State.BRIDGED)

    async def test_early_accept_during_cancel(self):
        await self.start_request()
        accepted = MagicMock(spec=types.PhoneCallAccepted, id=73, g_b=b"answer")
        update = types.UpdatePhoneCall(phone_call=accepted)
        dispatch = asyncio.create_task(self.sig._on_update(None, update, {}, {}))
        teardown = asyncio.create_task(self.gw._teardown())
        await asyncio.sleep(0)
        self.release.set()
        await asyncio.wait_for(asyncio.gather(dispatch, teardown), 1)
        self.assertEqual(self.gw._state, State.IDLE)
        self.assertIsNone(self.sig._call_id)
        self.assertEqual(self.sig._client.invoke.await_count, 2)
        self.assertIsInstance(self.sig._client.invoke.await_args.args[0], functions.phone.DiscardCall)

    async def test_late_disconnect_and_accept(self):
        await self.gw._teardown(self.gw._generation - 1)
        self.assertEqual(self.gw._state, State.SIP_RINGING)
        await self.start_request()

        def accepted(uid):
            call = MagicMock(spec=types.PhoneCallAccepted, id=uid, g_b=b"answer")
            return types.UpdatePhoneCall(phone_call=call)

        stale = asyncio.create_task(self.sig._on_update(None, accepted(72), {}, {}))
        await asyncio.sleep(0)
        self.release.set()
        await self.gw._sip_setup
        await stale
        self.assertFalse(self.sig._accepted.done())
        await self.sig._on_update(None, accepted(73), {}, {})
        self.assertEqual(await self.sig.wait_accepted(.1), b"answer")
        await self.gw._teardown()


class TestCapture(unittest.IsolatedAsyncioTestCase):
    async def test_offline_recipient_check(self):
        client = MagicMock()
        client.connect = AsyncMock(return_value=True)
        client.disconnect = AsyncMock()
        client.get_me = AsyncMock(return_value=MagicMock(is_bot=False, id=1))
        client.get_users = AsyncMock(return_value=MagicMock(is_bot=False, is_deleted=False))
        with patch("src.check_telegram.Client", return_value=client), patch.object(
                Path, "is_file", return_value=True):
            await check_telegram()
        client.get_users.assert_awaited_once_with(123456)
        client.disconnect.assert_awaited_once()
        client.send_message.assert_not_called()

    async def test_external_inputs(self):
        video = replace(load().video, enabled=True, source_url="rtsp://camera.local/test")
        with patch("ntgcalls.NTgCalls"):
            media = TelegramMedia(JitterBuffer(48000), asyncio.get_running_loop(), video=video)
            self.assertIn(video.source_url, media._ffmpeg_args())
            media._video = replace(video, source_url="http://camera.local/mjpeg")
            self.assertIn("-reconnect", media._ffmpeg_args())
            media._video = replace(video, source_cmd="fixture")
            self.assertEqual(media._ffmpeg_args(), ["sh", "-c", "fixture"])

    async def test_video_outage_and_recovery(self):
        video = replace(load().video, enabled=True, rtp_port_range=(4200, 4299))
        with patch("ntgcalls.NTgCalls"):
            media = TelegramMedia(JitterBuffer(48000), asyncio.get_running_loop(), video=video)
        media._user_id = 1
        media._ntg.send_external_frame = AsyncMock()
        media._video_queue.get = AsyncMock(side_effect=[TimeoutError(), b"frame", None])
        with self.assertLogs("src.telegram_media", level="INFO") as logs:
            await media._video_pump()
        self.assertEqual(len([s for s in logs.output if "no decoded frames" in s]), 1)
        self.assertTrue(any("frames resumed" in s for s in logs.output))
        media._ntg.send_external_frame.assert_awaited_once()

    async def test_real_ntgcalls_setup(self):
        # Exercise the actual NTgCalls camera constructor without a Telegram session.
        video = replace(load().video, enabled=True, rtp_port_range=(4200, 4299))
        media = TelegramMedia(JitterBuffer(48000), asyncio.get_running_loop(), video=video)
        try:
            await media.create_call(123456)
        finally:
            await media.stop()
