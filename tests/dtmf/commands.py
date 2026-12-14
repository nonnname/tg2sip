"""Inject raw Pyrogram updates without a Telegram session or network access."""
import asyncio
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pjsua2 as pj
import yaml
from pyrogram import enums
from pyrogram.raw import types

from src.config import load
from src.gateway import Gateway, State
from src.sip_agent import SipCall


def config(prompt=""):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.yaml"
        raw = yaml.safe_load(Path("/app/config.example.yaml").read_text())
        tg = raw["telegram"]
        with patch.dict(os.environ, CONFIG_PATH=str(path), SESSION_DIR=tmp,
                        TG_API_ID="1", TG_API_HASH="test", SIP_USERNAME="test",
                        SIP_PASSWORD="unused", SIP_DOMAIN="asterisk"):
            tg.pop("dtmf_commands", None)
            path.write_text(yaml.safe_dump(raw))
            assert not load().telegram.dtmf_commands
            for bad in [None, [], {"/x": 1}, {"/x": True}, {"x": "1"},
                        {"12": "1"}, {"１": "1"}, {" 1": "1"},
                        {"/x": ""}, {"/x": "1,2"}, {"/x": "1"*32}, {1: "2"}]:
                tg["dtmf_commands"] = bad
                path.write_text(yaml.safe_dump(raw))
                try:
                    load()
                except ValueError:
                    continue
                raise AssertionError("invalid configuration accepted")
            tg["dtmf_commands"] = {"/open": "55", "/gate": "2", "1": "55", "2": "2"}
            for bad in [None, 1, [], "x"*4097]:
                tg["dtmf_prompt"] = bad
                path.write_text(yaml.safe_dump(raw))
                try:
                    load()
                except ValueError:
                    continue
                raise AssertionError("invalid prompt accepted")
            if prompt:
                tg["dtmf_prompt"] = prompt
            else:
                tg.pop("dtmf_prompt")
            path.write_text(yaml.safe_dump(raw))
            return load()


def gateway(cfg):
    # The SIP probe already owns the process-wide PJSUA endpoint.
    with patch("src.gateway.SipAgent"):
        g = Gateway(cfg)
        g._tg_sig._client.send_message = AsyncMock()
        return g


async def message(g, mid=1, uid=1, text="/open", pts=20, **fields):
    data = dict(id=mid, peer_id=types.PeerUser(user_id=uid),
                message=text, date=int(time.time()))
    data.update(fields)
    update = types.UpdateNewMessage(message=types.Message(**data), pts=pts, pts_count=1)
    await g._tg_sig._on_update(None, update, {}, {})


async def bridge(g, call, uid, pts):
    g._sip_call = call
    g._tg_media = SimpleNamespace(connected_since=time.time()-3, stop=AsyncMock())
    g._active_uid = uid
    g._state = State.BRIDGED
    boundary = SimpleNamespace(pts=pts, date=int(time.time())-2)
    g._tg_sig._client.invoke = AsyncMock(return_value=boundary)
    g._arm_commands()
    if g._command_task:
        await g._command_task


async def prompts():
    text = "1 — Door\n2 — Gate"
    cfg = config(text + "\n")
    g = gateway(cfg)
    send = g._tg_sig._client.send_message
    call = Mock()
    call.confirmed.return_value = False
    await bridge(g, call, 1, 10)
    send.assert_not_awaited()
    call.confirmed.return_value = True
    g._arm_commands()
    await asyncio.sleep(0)
    assert g._boundary is not None
    await g._teardown()
    send.assert_not_awaited()

    send.return_value = SimpleNamespace(id=12)
    await bridge(g, Mock(), 2, 20)
    g._arm_commands()
    send.assert_awaited_once_with(2, text, parse_mode=enums.ParseMode.DISABLED,
                                  disable_web_page_preview=True)
    await message(g, uid=1, text="1", pts=21)
    await message(g, uid=2, text="1", pts=19)
    await message(g, uid=2, text="1", pts=21, reply_to=types.MessageReplyHeader(reply_to_msg_id=9))
    for fields in (dict(reply_to_peer_id=types.PeerChannel(channel_id=1)),
                   dict(reply_to_scheduled=True)):
        await message(g, uid=2, text="1", pts=21,
                      reply_to=types.MessageReplyHeader(reply_to_msg_id=12, **fields))
    g._sip_call.send_dtmf.assert_not_called()
    await message(g, mid=13, uid=2, text="1", pts=22,
                  reply_to=types.MessageReplyHeader(reply_to_msg_id=12))
    g._sip_call.send_dtmf.assert_called_once_with("55")
    await g._teardown()
    send.side_effect = RuntimeError()
    await bridge(g, Mock(), 2, 30)
    await message(g, mid=14, uid=2, text="1", pts=31,
                  reply_to=types.MessageReplyHeader(reply_to_msg_id=12))
    await message(g, mid=15, uid=2, text="2", pts=32)
    g._sip_call.send_dtmf.assert_called_once_with("2")
    await g._teardown()
    cfg.telegram.dtmf_commands.clear()
    g = gateway(cfg)
    await bridge(g, Mock(), 1, 40)
    g._tg_sig._client.send_message.assert_not_awaited()


async def checks():
    await prompts()
    cfg = config()
    g = gateway(cfg)
    call = Mock()
    g._state = State.SIP_RINGING
    await message(g)
    call.confirmed.return_value = False
    await bridge(g, call, 1, 10)
    await message(g)
    assert not g._command_task
    call.confirmed.return_value = True
    g._loop = asyncio.get_running_loop()
    args = (g._generation,) if hasattr(g, "_generation") else ()
    g._tg_media.connected_since = None
    g._on_sip_state(*args, "CONFIRMED")
    await asyncio.sleep(0)
    assert not g._command_task
    g._tg_media.connected_since = time.time()-3
    g._on_tg_conn_state_threadsafe(*args, "CONNECTED")
    await asyncio.sleep(0)
    await g._command_task
    g._tg_sig._client.send_message.assert_not_awaited()
    for bad in [dict(out=True), dict(uid=2), dict(from_id=types.PeerUser(user_id=2)),
                dict(peer_id=types.PeerChat(chat_id=1)), dict(edit_date=1),
                dict(fwd_from=True), dict(from_scheduled=True), dict(via_bot_id=1),
                dict(text="/unknown"), dict(text="55"), dict(text="/open "),
                dict(text="0"), dict(text="1 "), dict(text="12"),
                dict(date=int(time.time())-20), dict(pts=10)]:
        await message(g, **bad)
    g._tg_media.connected_since = None
    await message(g)
    g._tg_media.connected_since = time.time()
    await message(g, date=int(time.time())-1)
    call.send_dtmf.assert_not_called()
    g._tg_media.connected_since -= 2
    await message(g)
    await message(g)
    call.send_dtmf.assert_called_once_with("55")

    async def stopping():
        call.end.assert_called_once()
        await message(g, mid=2)

    g._tg_media.stop = stopping
    await g._teardown()
    await message(g, mid=2)
    call.send_dtmf.assert_called_once()
    for uid in (1, 2):
        call = Mock()
        await bridge(g, call, uid, 30)
        await message(g, mid=2, uid=uid, pts=29)
        await message(g, mid=3, uid=3-uid, pts=31)
        await message(g, mid=4, uid=uid, pts=32, text="/gate")
        call.send_dtmf.assert_called_once_with("2")
        await g._teardown()

    for pending in (False, True):
        call = Mock()
        g._state = State.BRIDGED
        g._active_uid = 1
        g._sip_call = call
        g._tg_media = SimpleNamespace(connected_since=time.time()-3, stop=AsyncMock())
        started = asyncio.Event()

        async def state():
            started.set()
            if pending:
                await asyncio.Future()
            raise RuntimeError()

        g._tg_sig.command_boundary = state
        g._on_sip_state(*args, "CONFIRMED")
        await asyncio.wait_for(started.wait(), 2)
        task = g._command_task
        await message(g)
        await g._teardown()
        assert task.done()
        call.send_dtmf.assert_not_called()

    cfg.telegram.dtmf_commands.clear()
    g = gateway(cfg)
    assert g._tg_sig._on_command is None
    await bridge(g, Mock(), 1, 10)
    await message(g)
    assert not g._command_task
    g._sip_call.send_dtmf.assert_not_called()
    audio = SimpleNamespace(type=pj.PJMEDIA_TYPE_AUDIO, status=pj.PJSUA_CALL_MEDIA_ACTIVE)
    call.getInfo.return_value = SimpleNamespace(state=pj.PJSIP_INV_STATE_CONFIRMED, media=[audio])
    call.dialDtmf.side_effect = pj.Error()
    SipCall.send_dtmf(call, "2")
    call.dialDtmf.assert_called_once()
    call.end.assert_called_once()  # only from the preceding teardown
    print("PASS configuration, authorization, freshness, teardown and SIP error")


if __name__ == "__main__":
    asyncio.run(checks())
