"""Bounded native media validation for completed local handoffs (Linux/POSIX)."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

from .integrity import open_regular
from .media import wav_structure, mp3_structure

FORMATS=("mp3","wav","m4a","mp4")
MAX_MEDIA=512*1024*1024
MOV="mov,mp4,m4a,3gp,3g2,mj2"
WORKER=Path(__file__).with_name("media_worker.py")
MAX_OUTPUT=1024*1024

def iso_structure(stream,size):
    kinds=set(); count=0
    while stream.tell()<size:
        start=stream.tell(); header=stream.read(8)
        if len(header)!=8 or count>=100000: raise ValueError("invalid ISO media box")
        length,kind=struct.unpack(">I4s",header); head=8
        if length==1:
            extra=stream.read(8)
            if len(extra)!=8: raise ValueError("truncated extended box")
            length=int.from_bytes(extra,"big"); head=16
        if length<head or start+length>size or kind==b"moof":
            raise ValueError("unsupported or truncated ISO media box")
        if kind in (b"ftyp",b"moov") and kind in kinds:
            raise ValueError("duplicate ISO media box")
        kinds.add(kind);count+=1;stream.seek(start+length)
    if not {b"ftyp",b"moov",b"mdat"}<=kinds: raise ValueError("missing ISO media boxes")

def run_tool(tool,args,fd,timeout):
    exe=shutil.which(tool)
    if not exe: raise ValueError("FFmpeg and ffprobe required")
    with tempfile.TemporaryFile() as out:
        try:
            subprocess.run([sys.executable,"-I",str(WORKER),str(timeout),exe,*args],
                           pass_fds=(fd,),env={"PATH":os.defpath,"LANG":"C"},
                           stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.DEVNULL,
                           timeout=timeout,check=True)
        except (OSError,subprocess.SubprocessError):
            raise ValueError("bounded media validation failed") from None
        out.seek(0);data=out.read(MAX_OUTPUT+1)
        if len(data)>MAX_OUTPUT: raise ValueError("media tool output limit")
        return data

def tool_version(tool,fd):
    line=run_tool(tool,["-version"],fd,10).splitlines()[0].decode("ascii",errors="replace")
    match=re.match(r"^"+tool+r" version ([0-9A-Za-z.+_~-]{1,120})(?: |$)",line)
    if not match: raise ValueError("unrecognized media tool version")
    return match[1]

def validate_local(path,format_,size):
    if format_ not in FORMATS or type(size) is not int or not 0<size<=MAX_MEDIA:
        raise ValueError("unsupported media format or size")
    with open_regular(Path(path)) as stream:
        if os.fstat(stream.fileno()).st_size!=size: raise ValueError("media size mismatch")
        structure={"mp3":mp3_structure,"wav":wav_structure,"m4a":iso_structure,"mp4":iso_structure}
        structure[format_](stream,size)
        fd=stream.fileno();target="/proc/self/fd/"+str(fd)
        demux=MOV if format_ in ("m4a","mp4") else format_
        common=["-v","error","-max_alloc","134217728","-protocol_whitelist","file",
                "-format_whitelist",demux,"-threads","1"]
        if format_ in ("m4a","mp4"): common+=["-enable_drefs","0"]
        stream.seek(0)
        try:
            data=json.loads(run_tool("ffprobe",[*common,"-show_entries",
                "format=format_name,duration:stream=index,codec_type,codec_name,sample_rate,channels,width,height:stream_disposition=attached_pic",
                "-of","json",target],fd,120))
            streams=data["streams"]
            if not isinstance(streams,list) or not 1<=len(streams)<=8: raise ValueError("stream limit")
            audio=[s for s in streams if s["codec_type"]=="audio"]
            video=[s for s in streams if s["codec_type"]=="video" and not s.get("disposition",{}).get("attached_pic")]
            if (data["format"]["format_name"]!=demux or len(audio)!=1 or
                    any(s["codec_type"] not in ("audio","video") for s in streams) or
                    (format_=="mp4" and len(video)!=1) or (format_!="mp4" and video)):
                raise ValueError("unexpected media representation")
            safe=[]
            for s in streams:
                codec=s["codec_name"]
                if not isinstance(codec,str) or not re.fullmatch("[a-z0-9_]{1,64}",codec) or codec=="unknown":
                    raise ValueError("invalid codec")
                entry={"codec_type":s["codec_type"],"codec_name":codec}
                if s["codec_type"]=="audio":
                    rate,channels=int(s["sample_rate"]),int(s["channels"])
                    if not 1<=rate<=384000 or not 1<=channels<=32: raise ValueError("audio bounds")
                    entry.update(sample_rate=rate,channels=channels)
                    if format_=="mp3" and codec!="mp3": raise ValueError("MP3 codec mismatch")
                else:
                    width,height=int(s["width"]),int(s["height"])
                    if not 1<=width<=4096 or not 1<=height<=4096: raise ValueError("video bounds")
                    entry.update(width=width,height=height,attached_pic=bool(s.get("disposition",{}).get("attached_pic")))
                safe.append(entry)
            stream.seek(0)
            args=[*common,"-xerror","-err_detect","explode","-nostdin","-i",target,"-map","0:a:0"]
            if video: args+=["-map","0:v:"+str([s for s in streams if s["codec_type"]=="video"].index(video[0]))]
            args+=["-threads","1","-filter_threads","1","-abort_on","empty_output+empty_output_stream","-f","null","-"]
            run_tool("ffmpeg",args,fd,600)
            versions={tool:tool_version(tool,fd) for tool in ("ffprobe","ffmpeg")}
        except (KeyError,TypeError,ValueError,OverflowError):
            raise ValueError("media structure, probe or complete decode failed") from None
    duration=None
    try:
        candidate=float(data["format"].get("duration"))
        if math.isfinite(candidate) and candidate>0: duration=candidate
    except (ValueError,TypeError,OverflowError): pass
    safe.sort(key=lambda s:s["codec_type"]!="audio")
    return {"format":{"format_name":format_,"demuxer":demux,"duration":duration},
            "streams":safe,"validation":"bounded_full_decode_v1","tool_versions":versions}
