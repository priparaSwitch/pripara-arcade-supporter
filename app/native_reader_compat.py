"""Structural compatibility of the native reader controller, without an EXE hash.

These identities cover only the reviewed control paths whose field offsets are
read during lost-link recovery. They contain no original code bytes or keys.
Header/resource/Print/End changes outside these paths do not change compatibility.
"""
import hashlib
import struct
import time
from collections import OrderedDict
from pathlib import Path

# (purpose, RVA, byte length, digest after HIGHLOW operands become image RVAs)
CONTROL_SPANS=(
    ('coordinate_reader_controller',0x1c64b0,5024,'8593ca5828de44b539451b82460f5317c5c55c10414d434871978532cb865999'),
    ('coordinate_reader_constructor',0x1c8bf0,400,'1ec75775d01ec4ec6530b5ded2d2e1a5d7ab8bfd5cc8e04edc20a7dae1573f7e'),
    ('coordinate_scene_lifecycle',0x1d92c0,5408,'e4f5cb7f2ca577295ece8765b90446c1bfcfa00ecb26c48a8981127bd13d660c'),
    ('native_qr_transport_wrappers',0x404000,272,'69a0d01d93b1da3f63f76b40022fd3c2abdf29d5edd36256854f355529be9dd4'),
    ('native_qr_callback_initialization',0x404330,176,'f02a56662ef20225dbb3c0b041411306beb4e8eaa0ecfd26d91492f6a4fa2f18'),
    ('entrance_native_lifecycle',0x32f4e0,33312,'a07faa242d44b2b3bc028b314d2b8574e108ed60469cc688d43a0c5abbcb5284'),
    ('entrance_alternate_link_stub',0x4fd6a0,3,'e598d0c3ba86d917b177d7adde0556aa99bc355543c57aee0a3e50b684dd7e99'),
)
# Relocation positions are bound independently of operand values. Otherwise a
# newly invented relocation could disguise a changed instruction operand.
RELOCATION_DIGESTS=(
    'ee0d61083d55c6af352fbacfce3a036c6e2ab0d79e798eae00eabdbc8b9e82f3',
    'b158d4ec646672e342e81994c88fe62bd0c85c559fac4cf953d1be082aef7e8b',
    '9f80488af85e01c9dfbe5b9c189fddeff33450277e5ad5f2931e6102753caaf6',
    '34852f0b4eaf1ce5aac34b433e60436fb44f97107448d76b1da5d20afe16d41c',
    '64d192f5a8b474b8e07958282fdc8c3a640542b7b82c0474ff2a6bc711cad9b1',
    '73c023b7b0cbeeb5356cb9f21cdf44ac1a68d2b21afef4bba0683f4e2fb4ee65',
    'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
)
STATE_RANGES=((0x1200fa8,4),(0x120648d,0x13))
IAT_RANGES=((0xd763b4,0x18),)
_FILE_CACHE=OrderedDict()


def canonical_span(data,layout,rva):
    """Canonicalize exactly covered absolute operands; reject cut relocations."""
    result=bytearray(data);end=rva+len(result)
    for address in layout['relocations']:
        if rva<=address and address+4<=end:
            offset=address-rva
            value=struct.unpack_from('<I',result,offset)[0]
            struct.pack_into('<I',result,offset,(value-layout['base'])&0xffffffff)
        elif address<end and address+4>rva:raise ValueError('Partial compatibility relocation')
    return bytes(result)


def compatible_layout(layout):
    """Bind fixed field RVAs to reviewed executable code and writable state."""
    if not 0x10000<=layout['base']<0x100000000 or layout['base']%0x10000:
        return False
    for (_,rva,length,digest),relocation_digest in zip(CONTROL_SPANS,RELOCATION_DIGESTS):
        sections=[s for s in layout['sections'] if s['rva']<=rva and rva+length<=s['rva']+s['length']]
        if len(sections)!=1 or sections[0]['flags']&0x20000000==0:return False
        original=layout['from_rva'](rva,length)
        if hashlib.sha256(canonical_span(original,layout,rva)).hexdigest()!=digest:return False
        offsets=sorted(a-rva for a in layout['relocations'] if rva<=a<rva+length)
        if hashlib.sha256(b''.join(struct.pack('<I',x) for x in offsets)).hexdigest()!=relocation_digest:return False
    for rva,length in STATE_RANGES:
        sections=[s for s in layout['sections'] if s['rva']<=rva and rva+length<=s['rva']+max(s['length'],s.get('virtual',s['length']))]
        if len(sections)!=1 or sections[0]['flags']&0x80000000==0 or sections[0]['flags']&0x20000000:
            return False
    for rva,length in IAT_RANGES:
        sections=[s for s in layout['sections'] if s['rva']<=rva and rva+length<=s['rva']+s['length']]
        if len(sections)!=1 or sections[0]['flags']&0x40000000==0 or sections[0]['flags']&0x20000000:
            return False
    return True


def compatible_game_file(path):
    """Bounded static recognition for discovery; this is not an active QR request."""
    try:
        path=Path(path).resolve();info=path.stat()
        if not 4096<=info.st_size<=128*1024*1024:return False
        key=(str(path).casefold(),info.st_size,info.st_mtime_ns)
        now=time.monotonic();cached=_FILE_CACHE.pop(key,None)
        if cached is not None and 0<=now-cached[0]<(4 if cached[1] else 1):
            _FILE_CACHE[key]=cached;return cached[1]
        # Imported lazily: the parser has no OS/DLL side effects and also uses
        # this compatibility module during the separate loaded-code proof.
        from native_scan_intent import _layout
        result=compatible_layout(_layout(path.read_bytes()))
        _FILE_CACHE[key]=(now,result)
        while len(_FILE_CACHE)>16:_FILE_CACHE.popitem(last=False)
        return result
    except (OSError,ValueError,TypeError,StopIteration,struct.error,OverflowError):
        return False
