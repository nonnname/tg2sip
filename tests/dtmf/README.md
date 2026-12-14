# Telegram command / SIP DTMF probe

From the QA checkout root with Docker Compose and a sibling feature checkout:

```sh
git worktree add --detach ../dtmf origin/feature/telegram-dtmf
export FEATURE_DIR=../dtmf
docker compose -f compose.dtmf.yml up --build --exit-code-from probe
docker compose -f compose.dtmf.yml down
```

The runtime network is internal. Do not mount Telegram sessions or production
configuration. The probe loads the example config with synthetic data, injects
Pyrogram raw updates and simulates Telegram state and call establishment.
Two PJSUA2 processes register with the lab Asterisk. The caller checks received
RTP events and decoded audio, interrupts a sequence and calls back to check for
stray digits. Success requires three PASS lines and exit status 0.

For a separate live Telegram check use a dedicated gateway account and a
test PBX with only a software caller. Enable the example commands and prompt and
route the test extension to your Telegram account. Answer, wait a couple of
seconds, then reply to the optional prompt with 2 followed by 1 in separate
messages. Check the caller's DTMF events for 2 then 55. Repeat with /gate and
/open. Try a second account and repeat after hangup. Neither should
produce digits. Never connect this test to an access controller.
