# Offline SIP video tests

With Docker Compose v2 or later, Linux containers and Python 3.10+ on the host, run the same suites as [GitHub Actions](../.github/workflows/sip-video.yml) from the repository root. On Windows substitute `py -3` for `python3`.

```sh
python3 tests/run_lab.py unit control standard matrix loopback cameras
```

The runner uses a unique Compose project and removes its containers, network and local image tags when it exits. Images and packages require internet access at build time. Test calls stay on an internal network. No production session or login is mounted. Run one or more suites by name.

| Suite | Coverage |
| --- | --- |
| `unit` | SDP, configuration, late audio callbacks, external input selection, simulated recipient resolution, real NTgCalls camera initialization, RTP port rotation and isolation between calls |
| `control` | Two test SIP users without the gateway |
| `standard` | Incoming video, audio fallback, occupied RTP and RTCP ports, cancellation, timeouts, decoder failure, resizing and port reuse |
| `matrix` | Direct INVITE, concurrent call rejected with 486, H.264 Main and High, mode 0 with PT 113, video delayed 120 ms, every 50th video RTP packet dropped, 480p/720p/1080p |
| `loopback` | Local WebRTC peer, flash and tone markers, return PCMA tone |
| `manual` | Offline rehearsal of the 30-second doorphone generator with a local WebRTC peer |
| `cameras` | SIP calls with RTSP/TCP, HTTP MJPEG and a custom command, plus two simulated Telegram calls to SIP with and without MJPEG |
| `repeat` | 100 two-second calls on one gateway |
| `soak` | 30 minutes at 640×480, 15 fps |
| `soak-hd` | 30 minutes at 1280×720, 15 fps |

The repeat and endurance suites collect frames locally. Resource measurements require cgroup v2. To check a single path, run a smaller selection such as `python3 tests/run_lab.py unit loopback`.

## Local WebRTC

```mermaid
flowchart LR
  A[SIP test client] <-->|PCMA| B[Asterisk]
  A -->|H.264 RTP| B
  B -->|H.264 RTP| C[Gateway FFmpeg]
  B <-->|PCMA| D[PJSIP audio]
  C --> E[Video queue and pump]
  E --> F[NTgCalls]
  D <-->|PCM| F
  F <-->|Local WebRTC| G[Second NTgCalls peer]
```

Two NTgCalls instances exchange signaling in memory and use a fresh ephemeral shared key for each test. The loop exercises the production SIP receiver, WebRTC codecs and both media directions without MTProto login, Telegram infrastructure or a phone. An incoming 440 Hz beep coincides with a white patch each second. The remote callback compares the two arrival times. A 500 Hz tone goes back to the SIP endpoint.

## Interpreting results

The runner prints `PASS` for each successful suite. The standard suite deliberately occupies UDP ports and kills a decoder. Audio-only fallback and exit code -9 are expected in those cases. The suite checks that audio continues when video stops.

The camera suite resolves Docker service names to IPv4 addresses before starting FFmpeg. The bundled static FFmpeg crashed on an RTSP hostname in the lab. If a camera fails by name, try a numeric address. Production URLs pass through unchanged.

## Isolation and diagnostics

The test PBX accepts passwordless registrations. Keep the offline network internal and avoid publishing ports. The runner prints recent container logs on failure and removes its Compose project on exit. Use `python3 tests/run_lab.py control` to check the PBX and FFmpeg independently of the gateway.
