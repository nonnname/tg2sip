"""Audio and RFC 4733 across Asterisk. No Telegram client or physical phone."""
import asyncio
import math
import multiprocessing as mp
import struct
import time

import pjsua2 as pj

from probe.commands import gateway as make_gateway, bridge, config, message
from src.config import SipConfig
from src.sip_agent import SipAgent, SipCall


def wait(condition):
    deadline = time.monotonic() + 10
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("SIP probe timed out")
        time.sleep(.02)


def start(user, port, incoming):
    cfg = SipConfig(user, "", "asterisk", "asterisk", "", "udp", port,
                    (port + 100, port + 150), {"PCMA/8000": 200})
    agent = SipAgent(cfg, incoming)
    agent.start()
    wait(lambda: agent._acc.getInfo().regIsActive)
    return agent


def gateway(ready):
    calls = []
    agent = start("1002", 5100, lambda _, call: calls.append(call))
    ready.set()
    tone = struct.pack("<160h", *(int(8000 * math.sin(i * math.pi / 8)) for i in range(160)))
    port = agent.make_bridge_port(8000, 20, lambda _: None, lambda _: tone)
    for index in range(3):
        wait(lambda: len(calls) > index)
        call = calls[index]
        call.accept()
        wait(lambda: call.getInfo().state == pj.PJSIP_INV_STATE_CONFIRMED)
        audio = call.getAudioMedia(0)
        port.startTransmit(audio)
        time.sleep(.8)
        if index == 0:
            async def inject():
                g = make_gateway(config())
                await bridge(g, call, 1, 10)
                await message(g, text="2")
                await asyncio.sleep(.7)
                await message(g, mid=2, pts=21, text="1")
                await message(g, mid=2, pts=21, text="1")
            asyncio.run(inject())
        elif index == 1:
            call.send_dtmf("1234567890")
        wait(lambda: not call.isActive())
    calls.clear()
    del audio, port, call
    agent.stop()


class Doorphone(SipCall):
    def onDtmfDigit(self, prm):
        self.events.append((prm.method, prm.digit))


def caller():
    agent = start("1001", 5400, lambda *_: None)
    frames = []

    def capture(data):
        if data and max(memoryview(data).cast("h")) > 1000:
            frames.append(time.monotonic())

    port = agent.make_bridge_port(8000, 20, capture, bytes)
    for index in range(3):
        call = Doorphone(agent._acc)
        call.events = []
        call.makeCall("sip:1002@asterisk", pj.CallOpParam(True))
        wait(lambda: call.getInfo().state == pj.PJSIP_INV_STATE_CONFIRMED)
        audio = call.getAudioMedia(0)
        audio.startTransmit(port)
        frames.clear()
        wait(lambda: len(frames) >= 10)
        if index == 0:
            wait(lambda: len(call.events) >= 3)
            frames.clear()
            wait(lambda: len(frames) >= 20)
            assert call.events == [(pj.PJSUA_DTMF_METHOD_RFC2833, c) for c in "255"]
            print("PASS single, repeated digits and decoded audio before and after")
        elif index == 1:
            wait(lambda: call.events)
            assert len(call.events) < 10
        else:
            time.sleep(2)
            assert not call.events
            print("PASS hangup mid-sequence and clean next call")
        call.end()
        wait(lambda: not call.isActive())
        time.sleep(.4)
    del audio, port, call
    agent.stop()


if __name__ == "__main__":
    ready = mp.Event()
    child = mp.Process(target=gateway, args=(ready,))
    child.start()
    try:
        assert ready.wait(15)
        caller()
        child.join(15)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
