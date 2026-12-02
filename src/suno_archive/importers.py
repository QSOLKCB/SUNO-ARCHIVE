"""Local audio inspection; container names are not codec or fidelity claims."""
import json
import shutil
import subprocess
from pathlib import Path

# No playlist, concat, image sequence or network demuxers.
FORMATS = "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2,flac,ogg,matroska,webm,aac,aiff"

def inspect_media(path: Path) -> dict:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        raise ValueError("ffprobe is required for media import; install FFmpeg locally")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file",
             "-format_whitelist", FORMATS, "-enable_drefs", "0",
             "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, timeout=60, check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("ffprobe timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("ffprobe rejected the media") from exc
    data = json.loads(result.stdout)
    if not any(s.get("codec_type") == "audio" and s.get("codec_name") not in
               (None, "unknown") for s in data.get("streams", [])):
        raise ValueError("no recognized audio stream")
    # The staging filename is transient and is not provenance.
    data.get("format", {}).pop("filename", None)
    return data
