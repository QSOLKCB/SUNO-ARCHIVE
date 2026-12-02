"""Strict bounded MP3/RIFF-WAV subset and full audio decode, without transcoding."""
import json
import shutil
import struct
import subprocess

from .delivery import MAX_MEDIA, FORMATS
from .integrity import open_regular

def wav_structure(stream, size):
    head = stream.read(12)
    if len(head) != 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE":
        raise ValueError("not a supported RIFF/WAVE container")
    if int.from_bytes(head[4:8], "little") + 8 != size:
        raise ValueError("RIFF length mismatch")
    chunks = 0
    fmt = data = False
    while stream.tell() < size:
        header = stream.read(8)
        if len(header) != 8 or chunks >= 100000:
            raise ValueError("invalid WAV chunk table")
        chunks += 1
        kind, length = struct.unpack("<4sI", header)
        end = stream.tell() + length + length % 2
        if end > size:
            raise ValueError("truncated WAV chunk")
        if kind == b"fmt ":
            if fmt or length < 16:
                raise ValueError("invalid WAV format chunk")
            fmt = True
        elif kind == b"data":
            if data or not fmt or not length:
                raise ValueError("invalid WAV audio chunk")
            data = True
        stream.seek(end)
    if not fmt or not data:
        raise ValueError("missing WAV audio")

def mp3_structure(stream, size):
    # Strict MPEG Layer III framing, optional ID3v2 at start and ID3v1 at end.
    # Reject free-format, unknown trailing tags and partial frames conservatively.
    head = stream.read(10)
    if head[:3] == b"ID3":
        if (len(head) != 10 or head[3] not in (2, 3, 4)
                or any(b & 128 for b in head[6:10])):
            raise ValueError("invalid ID3 header")
        length = 0
        for b in head[6:10]:
            length = (length << 7) | b
        start = 10 + length + (10 if head[3] == 4 and head[5] & 16 else 0)
        if start >= size:
            raise ValueError("ID3 without audio frames")
    else:
        start = 0
    end = size
    if size >= 128:
        stream.seek(size - 128)
        if stream.read(3) == b"TAG":
            end -= 128
    stream.seek(start)
    frames = 0
    rates = (44100, 48000, 32000)
    mpeg1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
    mpeg2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
    while stream.tell() < end:
        pos = stream.tell()
        raw = stream.read(4)
        if len(raw) != 4 or frames >= 4000000:
            raise ValueError("invalid MP3 frame count")
        bits = int.from_bytes(raw, "big")
        version = (bits >> 19) & 3
        layer = (bits >> 17) & 3
        bitrate = (bits >> 12) & 15
        rate = (bits >> 10) & 3
        if (bits >> 21 != 0x7ff or version == 1 or layer != 1
                or bitrate in (0, 15) or rate == 3):
            raise ValueError("invalid MP3 frame header")
        hz = rates[rate] // (1 if version == 3 else 2 if version == 2 else 4)
        length = ((144000 * mpeg1[bitrate] if version == 3 else
                   72000 * mpeg2[bitrate]) // hz) + ((bits >> 9) & 1)
        if length < 4 or pos + length > end:
            raise ValueError("truncated MP3 frame")
        stream.seek(pos + length)
        frames += 1
    if not frames or stream.tell() != end:
        raise ValueError("no complete MP3 audio")

def validate_media(path, format_, size):
    if format_ not in FORMATS or type(size) is not int or not 0 < size <= MAX_MEDIA:
        raise ValueError("unsupported media format or size")
    with open_regular(path) as stream:
        stream.seek(0, 2)
        if stream.tell() != size:
            raise ValueError("media length mismatch")
        stream.seek(0)
        (wav_structure if format_ == "wav" else mp3_structure)(stream, size)
    ffprobe, ffmpeg = shutil.which("ffprobe"), shutil.which("ffmpeg")
    if not ffprobe or not ffmpeg:
        raise ValueError("FFmpeg and ffprobe required")
    common = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist", format_]
    try:
        probe = subprocess.run(
            [ffprobe, *common, "-show_entries",
             "format=format_name:stream=codec_type,codec_name,sample_rate,channels:stream_disposition=attached_pic",
             "-of", "json", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=60, check=True)
        if len(probe.stdout) > 65536:
            raise ValueError("probe response too large")
        result = json.loads(probe.stdout)
        streams = result.get("streams", [])
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        if (result.get("format", {}).get("format_name") != format_ or len(audio) != 1
                or any(s.get("codec_type") != "audio" and
                       not (s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") == 1)
                       for s in streams)):
            raise ValueError("unexpected container or streams")
        codec = audio[0].get("codec_name")
        if (not isinstance(codec, str) or not codec or codec == "unknown"
                or (format_ == "mp3" and codec != "mp3")):
            raise ValueError("unexpected audio codec")
        subprocess.run([ffmpeg, *common, "-xerror", "-err_detect", "explode",
                        "-nostdin", "-i", str(path), "-map", "0:a:0", "-f", "null", "-"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=True)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
        raise ValueError("media probe or complete audio decode failed") from None
    # Allowlist only typed stream properties; never persist arbitrary tags or URLs here.
    return {"format": {"format_name": format_}, "streams": [{
        "codec_type": "audio", "codec_name": codec,
        "sample_rate": int(audio[0]["sample_rate"]), "channels": int(audio[0]["channels"])}]}
