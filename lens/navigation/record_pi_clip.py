#!/usr/bin/env python3
"""Record the loopback Hey GIG camera endpoint as a Lens Studio Video Texture."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


MAX_JPEG_BYTES = 2 * 1024 * 1024
MAX_CLIP_BYTES = 10_000_000
FPS = 12
TOKEN_PATH = Path.home() / ".local" / "share" / "hey-gig" / "companion-token"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_token(path):
    with path.open() as file:
        metadata = os.fstat(file.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
            raise ValueError("Use a private token file with chmod 600.")
        token = file.read(4097).strip()
    if not 24 <= len(token) <= 4096 or any(not 33 <= ord(char) <= 126 for char in token):
        raise ValueError("The token file does not contain a valid access token.")
    return token


def frame_reader(port, camera, token):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(f"http://127.0.0.1:{port}/frame/{camera}",
                      headers={"Authorization": "Bearer " + token})

    def read():
        try:
            with opener.open(request, timeout=2) as response:
                jpeg = response.read(MAX_JPEG_BYTES + 1)
        except HTTPError as error:
            message = {
                401: "The companion access token was rejected.",
                404: "No fresh Pi frames. Check that the Pi camera is live in the companion.",
                423: "Camera preview is paused. No clip was saved.",
            }.get(error.code, f"The camera endpoint returned HTTP {error.code}.")
            raise ValueError(message) from None
        except (URLError, TimeoutError):
            raise ValueError("Could not reach the local Hey GIG camera endpoint.") from None
        if not 4 <= len(jpeg) <= MAX_JPEG_BYTES or not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
            raise ValueError("The endpoint did not return a complete JPEG frame.")
        return jpeg

    return read


def encode(output, duration, port, camera, token_file, input_file=None):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("Install FFmpeg before recording a Lens Studio clip.")
    output = output.expanduser()
    if output.suffix.lower() != ".mp4" or output.exists():
        raise ValueError("Choose a new .mp4 output path.")
    source = (["-i", str(input_file.expanduser())] if input_file else
              ["-f", "image2pipe", "-framerate", str(FPS), "-vcodec", "mjpeg", "-i", "pipe:0"])
    read_frame = None if input_file else frame_reader(port, camera, read_token(token_file))
    codec_args = [
        "-map", "0:v:0", "-t", str(duration), "-an",
        "-vf", "scale=960:544:force_original_aspect_ratio=decrease:force_divisible_by=2,"
               "pad=960:544:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=12",
        "-c:v", "libx264", "-maxrate", "1M", "-bufsize", "2M", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", "-f", "mp4",
    ]
    with tempfile.TemporaryDirectory(prefix=".hey-gig-clip-", dir=output.parent) as work:
        staging = Path(work) / "clip.mp4"
        command = [ffmpeg, "-nostdin", "-v", "error", *source, *codec_args, str(staging)]
        if read_frame:
            start = time.monotonic()
            first_digest = None
            changed = False
            with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
                try:
                    for frame_number in range(duration * FPS):
                        wait = start + frame_number / FPS - time.monotonic()
                        if wait > 0:
                            time.sleep(wait)
                        jpeg = read_frame()
                        digest = hashlib.blake2s(jpeg).digest()
                        if first_digest is None:
                            first_digest = digest
                        changed |= digest != first_digest
                        encoder.stdin.write(jpeg)
                    encoder.stdin.close()
                    if encoder.wait(timeout=15):
                        raise ValueError("FFmpeg could not encode the Pi clip.")
                    if not changed:
                        raise ValueError("The feed never changed. No clip was saved.")
                except BaseException:
                    encoder.kill()
                    raise
        else:
            subprocess.run(command, check=True, timeout=60)
        if not 0 < staging.stat().st_size < MAX_CLIP_BYTES:
            raise ValueError("The encoded clip exceeds Lens Studio's 10 MB limit or is empty.")
        staging.chmod(0o600)
        # The atomic link refuses to replace a file created during recording.
        os.link(staging, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new MP4 destination e.g. ~/Movies/heygig-pi.mp4")
    parser.add_argument("--input", type=Path, help="Convert an existing clip instead of recording the Pi")
    parser.add_argument("--seconds", type=int, choices=range(1, 31), default=15, metavar="1–30")
    parser.add_argument("--port", type=int, default=18765, help="Local companion port, default 18765")
    parser.add_argument("--camera", choices=("reading", "scene"), default="reading")
    parser.add_argument("--token-file", type=Path, default=TOKEN_PATH)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Enter a valid TCP port.")
    try:
        output = encode(args.output, args.seconds, args.port, args.camera, args.token_file, args.input)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Saved local Lens Studio clip to {output}.")


if __name__ == "__main__":
    main()
