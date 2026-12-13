"""Check an existing session and fixed destination without starting a call."""
from __future__ import annotations

import asyncio

from pyrogram import Client
from pyrogram.errors import PeerIdInvalid

from .config import load


async def amain() -> None:
    cfg = load().telegram
    if not (cfg.session_dir / f"{cfg.session_name}.session").is_file():
        raise SystemExit("Missing session. Run python -m src.auth first.")
    client = Client(cfg.session_name, api_id=cfg.api_id, api_hash=cfg.api_hash,
                    workdir=str(cfg.session_dir), no_updates=True)
    try:
        if not await client.connect():
            raise SystemExit("Session is not authorized. Run python -m src.auth.")
        me = await client.get_me()
        if me.is_bot:
            raise SystemExit("Use a regular gateway account.")
        print("Gateway user session OK")
        target = cfg.forward_user_id
        if not target:
            raise SystemExit("Set TG_FORWARD_USER_ID for the fixed recipient check.")
        if target == me.id:
            raise SystemExit("Recipient must differ from the gateway account.")
        try:
            user = await client.get_users(target)
        except (PeerIdInvalid, KeyError):
            # A fresh session may lack the access hash for an existing chat.
            async for dialog in client.get_dialogs(limit=100):
                if dialog.chat.id == target:
                    break
            else:
                raise SystemExit("Recipient unknown. Open a chat between the accounts first.")
            user = await client.get_users(target)
        if user.is_bot or user.is_deleted:
            raise SystemExit("Recipient must be an active user.")
        print("Recipient resolved. Call permissions and media still require a live test.")
    finally:
        if client.is_connected:
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(amain())
