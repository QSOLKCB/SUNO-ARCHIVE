"""Strict bounded classic-ZIP reader; names are metadata, never extraction paths."""
import hashlib
import re
import shutil
import stat
import struct
import time
import unicodedata
import zipfile
import zlib

MAX_INPUT=2*1024**3
MAX_CENTRAL=4*1024**2
MAX_ENTRIES=2000
MAX_MEMBER=512*1024**2
MAX_EXPANDED=4*1024**3
MAX_RATIO=200
CHUNK=65536

def safe_name(name):
    if (not isinstance(name,str) or not name or len(name.encode("utf-8"))>1024
            or any(ord(c)<32 or ord(c)==127 for c in name)
            or "\\" in name or ":" in name or "?" in name or "#" in name or name.startswith("/")
            or re.search(r"(?i)(?:cookie|token|authorization|credential|password|signature)[=]",name)):
        raise ValueError("unsafe entry name")
    if "//" in name: raise ValueError("ambiguous entry separator")
    parts=name.rstrip("/").split("/")
    if len(parts)>8 or any(p in ("",".","..") or p.endswith((" ",".")) for p in parts):
        raise ValueError("unsafe entry path")
    return "/".join(unicodedata.normalize("NFC",unicodedata.normalize("NFC",p).casefold()) for p in parts)

def preflight(stream,size):
    # Strict single-disk classic ZIP with no comments, prefixes or data descriptors.
    # The EOCD bound is checked BEFORE ZipFile allocates the central directory.
    if not 22<=size<=MAX_INPUT: raise ValueError("ZIP input limit")
    stream.seek(size-22)
    sig,disk,cdisk,on_disk,count,central,offset,comment=struct.unpack("<4s4H2IH",stream.read(22))
    if (sig!=b"PK\x05\x06" or disk or cdisk or on_disk!=count or comment or
            not 1<=count<=MAX_ENTRIES or not 0<central<=MAX_CENTRAL or
            offset+central!=size-22):
        raise ValueError("unsupported ZIP end record or central-directory limit")
    # Count actual central entries and verify lengths independently of declared count.
    stream.seek(offset);actual=0
    while stream.tell()<offset+central:
        header=stream.read(46)
        if len(header)!=46 or header[:4]!=b"PK\x01\x02": raise ValueError("invalid central entry")
        n,x,c=struct.unpack_from("<HHH",header,28)
        if not 1<=n<=1024 or x>4096 or c>4096 or stream.tell()+n+x+c>offset+central:
            raise ValueError("central entry bounds")
        stream.seek(n+x+c,1);actual+=1
        if actual>MAX_ENTRIES: raise ValueError("ZIP entry count limit")
    if actual!=count: raise ValueError("ZIP entry count mismatch")
    stream.seek(0)
    return offset,count

def local_extent(stream,info,central_offset):
    stream.seek(info.header_offset)
    header=stream.read(30)
    if len(header)!=30 or header[:4]!=b"PK\x03\x04": raise ValueError("invalid local ZIP header")
    _sig,_ver,flags,method,_t,_d,crc,compressed,expanded,n,x=struct.unpack("<4s5H3I2H",header)
    if (flags!=info.flag_bits or method!=info.compress_type or crc!=info.CRC
            or compressed!=info.compress_size or expanded!=info.file_size or n>1024 or x>4096):
        raise ValueError("ZIP local/central mismatch")
    raw=stream.read(n)
    try: name=raw.decode("utf-8" if flags&0x800 else "cp437")
    except UnicodeError: raise ValueError("ZIP filename encoding") from None
    if name!=info.orig_filename or name!=info.filename: raise ValueError("ZIP filename mismatch")
    stream.seek(x,1);start=stream.tell();end=start+compressed
    if start>central_offset or end>central_offset: raise ValueError("ZIP local extent outside data area")
    return start,end

def extract_one(stream,info,start,target,deadline):
    stream.seek(start);remaining=info.compress_size;total=0;crc=0;h=hashlib.sha256()
    dec=zlib.decompressobj(-15) if info.compress_type==zipfile.ZIP_DEFLATED else None
    def emit(out,data):
        nonlocal total,crc
        total+=len(data)
        if total>info.file_size or total>MAX_MEMBER: raise ValueError("ZIP expanded member limit")
        if out.write(data)!=len(data): raise OSError("short ZIP staging write")
        h.update(data);crc=zlib.crc32(data,crc)
    with target.open("xb") as out:
        while remaining:
            if time.monotonic()>deadline: raise ValueError("ZIP expansion deadline")
            raw=stream.read(min(CHUNK,remaining))
            if not raw: raise ValueError("truncated compressed data")
            remaining-=len(raw)
            if dec is None: emit(out,raw);continue
            while True:
                if time.monotonic()>deadline: raise ValueError("ZIP expansion deadline")
                data=dec.decompress(raw,CHUNK)
                emit(out,data);raw=dec.unconsumed_tail
                if dec.unused_data: raise ValueError("trailing deflate data")
                # A full output buffer can leave decoded bytes inside zlib even
                # after it consumes the last input byte. Drain with the same cap.
                if not raw and (dec.eof or len(data)<CHUNK): break
        if dec is not None and not dec.eof: raise ValueError("incomplete deflate stream")
        if total!=info.file_size or crc!=info.CRC: raise ValueError("ZIP member size or CRC mismatch")
        out.flush()
        import os
        os.fsync(out.fileno())
    return h.hexdigest(),total

def inspect_zip(path,size,stage):
    deadline=time.monotonic()+300
    with path.open("rb") as stream:
        offset,count=preflight(stream,size)
        with zipfile.ZipFile(stream) as archive:
            infos=archive.infolist()
            if len(infos)!=count: raise ValueError("ZIP entry count mismatch")
            keys={};prefixes={};extents=[];expanded=0;members=[]
            for i,info in enumerate(infos):
                name=info.orig_filename
                key=safe_name(name)
                if key in keys: raise ValueError("duplicate or normalized ZIP path")
                raw_parts=name.rstrip("/").split("/")
                normalized=key.split("/")
                for j in range(1,len(raw_parts)+1):
                    prefix="/".join(normalized[:j]);original="/".join(raw_parts[:j])
                    if prefix in prefixes and prefixes[prefix]!=original:
                        raise ValueError("normalized ZIP ancestor collision")
                    prefixes[prefix]=original
                is_dir=info.is_dir();mode=stat.S_IFMT(info.external_attr>>16)
                if (info.flag_bits & ~0x800 or info.compress_type not in (0,8)
                        or mode not in (0,stat.S_IFDIR if is_dir else stat.S_IFREG)
                        or (not is_dir and info.external_attr&0x10)
                        or info.file_size>MAX_MEMBER or info.file_size>MAX_RATIO*max(1,info.compress_size)):
                    raise ValueError("unsupported ZIP entry type, flags or limits")
                if is_dir and (info.file_size or info.compress_size or info.CRC): raise ValueError("nonempty directory entry")
                if not is_dir and not info.file_size: raise ValueError("empty ZIP member")
                keys[key]=is_dir;expanded+=info.file_size
                if expanded>MAX_EXPANDED: raise ValueError("ZIP aggregate expanded limit")
                start,end=local_extent(stream,info,offset)
                extents.append((info.header_offset,end))
                if not is_dir: members.append((i,info,start))
            if shutil.disk_usage(stage).free<expanded+16*1024**2:
                raise OSError("insufficient ZIP staging space")
            for key in keys:
                parts=key.split("/")
                if any(keys.get("/".join(parts[:j])) is False for j in range(1,len(parts))):
                    raise ValueError("ZIP file/directory conflict")
            cursor=0
            for start,end in sorted(extents):
                if start!=cursor or end<=start: raise ValueError("ZIP overlapping or unaccounted local data")
                cursor=end
            if cursor!=offset: raise ValueError("ZIP unaccounted data before central directory")
            output=[]
            for i,info,start in members:
                target=stage/("member-"+str(i))
                digest,length=extract_one(stream,info,start,target,deadline)
                output.append((info.filename,target,digest,length,info.CRC))
            return output
