"""Check real external sources against the production FFmpeg build."""
import asyncio
import socket
from dataclasses import replace


async def sources(video):
    """Return external camera settings for full calls on the isolated network."""
    for _ in range(60):
        try:
            _, stream = await asyncio.open_connection("camera", 8080)
            stream.close()
            await stream.wait_closed()
            break
        except OSError:
            await asyncio.sleep(.2)
    else:
        raise TimeoutError("Camera publisher did not start")
    # The upstream static FFmpeg can crash resolving container hostnames.
    # Resolve only the lab endpoints here. Production URLs are unchanged.
    rtsp_ip = socket.gethostbyname("rtsp")
    camera_ip = socket.gethostbyname("camera")
    command = (
        "exec /usr/local/bin/ffmpeg -loglevel error -re -f lavfi -i testsrc2=size=640x480:rate=15 "
        "-f rawvideo -pix_fmt yuv420p pipe:1"
    )
    external = replace(video, rtp_port_range=None, enabled=True)
    return {
        "rtsp": replace(external, source_url=f"rtsp://{rtsp_ip}:8554/camera", input_args="-rtsp_transport tcp"),
        "mjpeg": replace(external, source_url=f"http://{camera_ip}:8080/live.mjpg"),
        "command": replace(external, source_url="rtsp://unreachable.invalid/ignored", source_cmd=command),
    }
