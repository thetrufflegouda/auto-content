"""Check the local media tools using a synthetic captioned export."""

import subprocess
import sys

from .media_tools import media_program
from .render import _ass_filter, _ass_script, _dialogue


def check_media_tools() -> None:
    style = "Style: Lyrics,Arial,16,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,2,0,0,2,1"
    captions = _ass_script(96, 64, style) + [_dialogue(0, 10, "Setup check")]
    graph = f"[0:v:0]{_ass_filter(captions)}[picture]".encode("ascii")
    options = {"capture_output": True, "check": True, "timeout": 12}
    subprocess.run([media_program("ffprobe"), "-version"], **options)
    export = subprocess.run([
        media_program("ffmpeg"), "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=black:s=96x64:r=30",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-/filter_complex", "pipe:0", "-map", "[picture]", "-map", "1:a:0",
        "-t", "0.1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-f", "mp4", "-movflags", "frag_keyframe+empty_moov", "pipe:1",
    ], input=graph, **options)
    if export.stdout[4:8] != b"ftyp":
        raise RuntimeError("FFmpeg produced no MP4 data.")


def main() -> int:
    try:
        check_media_tools()
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        print("Install a complete FFmpeg 8.x build with FFprobe, libass and libx264 on PATH, then retry setup.", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr.decode("utf-8", errors="replace").strip()[-800:], file=sys.stderr)
        return 1
    print("FFmpeg caption and MP4 export check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
