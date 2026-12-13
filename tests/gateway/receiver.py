"""Offline integration harness. Only the two Telegram interfaces are mocked."""
import asyncio
from contextlib import ExitStack
from dataclasses import replace
import logging
import os
import time
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import ntgcalls
from src.config import load
from src.telegram_signaling import CallDiscardedError, IncomingTgCall
from .cameras import sources
from src.gateway import Gateway, TelegramSignaling, State


SUITE = os.getenv("LAB_SUITE", "standard")


def metrics():
    stat = Path("/sys/fs/cgroup/cpu.stat")
    cpu = int(stat.read_text().split()[1]) if stat.exists() else 0
    mem = Path("/sys/fs/cgroup/memory.current")
    rss = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return (time.monotonic(), cpu, int(mem.read_text()) if mem.exists() else 0,
            rss, len(os.listdir("/proc/self/fd")), len(os.listdir("/proc/self/task")))


async def main():
    logging.basicConfig(level=logging.INFO)
    cfg = load()
    cfg = replace(cfg, video=replace(cfg.video, rtp_port_range=(4200, 4299)))
    sig = MagicMock(spec=TelegramSignaling)
    sig.resolve_target.return_value = (123456, None)
    sig.get_dh_config.return_value = (3, bytes(256), bytes(256))
    sig.confirm_call.return_value = ([], ["9.0.0"], False)
    sig.wait_established.return_value = SimpleNamespace(
        g_a_or_b=b"", key_fingerprint=1, connections=[], p2p_allowed=False,
        protocol=SimpleNamespace(library_versions=["9.0.0"]),
    )
    media = MagicMock()
    for name in ("create_p2p_call", "set_stream_sources", "init_exchange", "connect_p2p", "stop"):
        setattr(media, name, AsyncMock())
    media.exchange_keys = AsyncMock(return_value=SimpleNamespace(g_a_or_b=b"", key_fingerprint=1))
    frames = []
    timestamps = []
    audio = 0
    count = 0
    first_audio = first_video = last_video = 0

    async def consume(uid, device, data, meta):
        nonlocal audio, count, first_audio, first_video, last_video
        if device == ntgcalls.StreamDevice.CAMERA:
            count += 1
            last_video = time.monotonic()
            first_video = first_video or last_video
            if len(frames) < 15:
                frames.append((len(data), hash(bytes(data))))
                timestamps.append(meta.absolute_capture_timestamp_ms)
        elif any(data):
            first_audio = first_audio or time.monotonic()
            audio += 1

    media.send_external_frame = consume
    with patch("src.gateway.TelegramSignaling", return_value=sig), patch.object(
            ntgcalls, "NTgCalls", return_value=media):
        gw = Gateway(cfg)
        task = asyncio.create_task(gw.run())

        async def run_cases(reader, writer):
            nonlocal audio, count, first_audio, first_video, last_video
            try:
                cases = [
                    ("video", 0), ("audio", 0), ("disabled", 0), ("unsupported", 0), ("legacy", 0),
                    ("busy-rtp", 4200), ("busy-rtcp", 4201), ("decline", 0), ("drop", 0),
                    ("cancel", 0), ("timeout", 0), ("kill", 0), ("resize", 0),
                ]
                cameras = {}
                if SUITE == "cameras":
                    cameras = await sources(cfg.video)
                    cases = [(f"camera-{name}", 0) for name in cameras]
                    cases.extend([("reverse-audio", 0), ("reverse-mjpeg", 0)])
                elif SUITE == "soak-hd":
                    cases = [("soak-hd", 0)]
                elif SUITE == "soak":
                    cases = [("soak", 0)]
                elif SUITE == "repeat":
                    cases = [("repeat", 0)] * 100
                elif SUITE == "bench":
                    cases = [("720p", 0), ("1080p", 0)]
                elif SUITE == "matrix":
                    cases = [(name, 0) for name in (
                        "direct", "second", "main", "high", "mode0", "delay", "loss",
                        "480p", "720p", "1080p",
                    )]
                for number, (case, busy) in enumerate(cases, 1):
                    # Mock histories otherwise keep bound callbacks and all past media alive.
                    media.reset_mock()
                    sig.reset_mock()
                    count = first_audio = first_video = last_video = 0
                    start = metrics()
                    sample = start[0]
                    peak = 0
                    gw._cfg = cfg
                    if case.endswith("p") and case[:-1].isdigit():
                        width = {"480p": 640, "720p": 1280, "1080p": 1920}[case]
                        gw._cfg = replace(cfg, video=replace(cfg.video, width=width, height=int(case[:-1])))
                    if case == "soak-hd":
                        gw._cfg = replace(cfg, video=replace(cfg.video, width=1280, height=720))
                    if case == "resize":
                        gw._cfg = replace(cfg, video=replace(cfg.video, width=320, height=240, fps=12))
                    reverse = case.startswith("reverse-")
                    if SUITE == "cameras":
                        source = case.split("-", 1)[1]
                        video = cameras.get(source, replace(cfg.video, rtp_port_range=None))
                        gw._cfg = replace(cfg, video=video)
                        if reverse:
                            dest = f"sip:1001@{writer.get_extra_info('peername')[0]}:6001"
                            gw._cfg = replace(gw._cfg, telegram=replace(cfg.telegram, inbound_routes={"123456": dest}))
                    if case == "legacy":
                        gw._cfg = replace(cfg, video=replace(cfg.video, rtp_port_range=None))
                    # The SIP account holds the decoder settings from registration.
                    # Keep both ends of the raw frame pipe on the exact same config.
                    gw._sip._acc._video = gw._cfg.video

                    async def no_answer(timeout):
                        await asyncio.sleep(.2 if case == "timeout" else timeout)
                        raise CallDiscardedError("timeout waiting for answer")

                    sig.wait_accepted.side_effect = {
                        "cancel": no_answer, "timeout": no_answer, "decline": CallDiscardedError,
                    }.get(case)
                    frames.clear()
                    timestamps.clear()
                    audio = 0
                    with ExitStack() as blockers:
                        if busy:
                            for port in range(busy, 4300, 2):
                                blocker = blockers.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                                blocker.bind(("0.0.0.0", port))
                        start = metrics()
                        writer.write((case + "\n").encode())
                        await writer.drain()
                        if reverse:
                            await gw._on_tg_incoming(IncomingTgCall(11, 12, 123456, bytes(256), False))
                            await asyncio.wait_for(gw._incoming_task, 5)
                            assert gw._state == State.BRIDGED
                            sig.accept_call.assert_awaited_once()
                            await asyncio.sleep(5)
                            await gw._on_tg_remote_hangup()
                        if case == "drop":
                            # Video ends at 2 s. Require ongoing PCM after the
                            # decoder has stopped delivering frames.
                            async with asyncio.timeout(6):
                                while not last_video or time.monotonic() - last_video < 1:
                                    await asyncio.sleep(.05)
                            before = audio
                            await asyncio.sleep(.5)
                            assert audio > before and gw._state == State.BRIDGED
                        if case == "kill":
                            while len(frames) < 15:
                                await asyncio.sleep(.02)
                            gw._tg_media._video_proc.kill()
                            before = audio
                            await asyncio.sleep(.4)
                            assert audio > before and gw._state == State.BRIDGED
                        while (not reverse and not sig.request_call.called) or gw._state != State.IDLE:
                            await asyncio.sleep(.05)
                            if SUITE in ("matrix", "bench"):
                                peak = max(peak, metrics()[2])
                            if time.monotonic() - sample >= 60:
                                sample = time.monotonic()
                                print("sample", count, audio, metrics())
                                assert sample - last_video < 3
                    unanswered = case in ("cancel", "timeout", "decline")
                    enabled = gw._cfg.video.enabled or SUITE in ("matrix", "bench") or unanswered or case in (
                        "video", "drop", "kill", "resize", "soak", "soak-hd", "repeat",
                    )
                    end = metrics()
                    if SUITE in ("matrix", "bench"):
                        print("peak", case, peak, "bytes", "elapsed", round(end[0] - start[0], 2))
                        assert count >= 25 and end[0] - last_video < 2, count
                        if case.endswith("p") and case[:-1].isdigit():
                            assert 85 <= count <= 106, count
                    if enabled and not unanswered:
                        print("stats", number, count, round(1000 * (first_video - start[0])),
                              round(1000 * (first_video - first_audio)),
                              round((end[1]-start[1]) / (end[0]-start[0]) / 10000, 1), end)
                    if case in ("soak", "soak-hd"):
                        assert count > 25000 and audio > 160000 and end[0] - last_video < 3
                    print(case, "frames", len(frames), "audio", audio)
                    if reverse:
                        sig.request_call.assert_not_called()
                    else:
                        assert sig.request_call.call_args.kwargs["video"] == enabled
                    if unanswered:
                        assert not frames and audio == 0
                    elif enabled:
                        assert len(frames) == 15 and frames[0] != frames[-1], (case, count)
                        assert all(f[0] == gw._cfg.video.width * gw._cfg.video.height * 3 // 2 for f in frames)
                        assert all(x < y for x, y in zip(timestamps, timestamps[1:]))
                        elapsed = timestamps[-1] - timestamps[0]
                        assert abs(elapsed - 14000 / gw._cfg.video.fps) < 280, (case, elapsed)
                        if case == "resize":
                            assert 24 <= count <= 37, count
                    else:
                        assert not frames
                    if not unanswered:
                        assert audio > 0
                    for port in range(4200, 4300):
                        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
                            check.bind(("0.0.0.0", port))
                writer.write(b"PASS\n")
                await writer.drain()
            finally:
                writer.close()
                done.set()

        done = asyncio.Event()
        try:
            async with asyncio.timeout({"soak": 1950, "soak-hd": 1950, "repeat": 500}.get(SUITE, 100)):
                while not gw._sip._acc or not gw._sip._acc.getInfo().regIsActive:
                    if task.done():
                        await task
                        raise RuntimeError("gateway exited")
                    await asyncio.sleep(.1)
                async with await asyncio.start_server(run_cases, "0.0.0.0", 9000):
                    await done.wait()
        finally:
            task.cancel()
            await task


asyncio.run(main())
