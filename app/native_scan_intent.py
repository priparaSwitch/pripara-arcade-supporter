"""Read-only, compatible proof of native Entrance or Coordinate reader intent.

This reconstructs a currently active native controller's intended link. It does
not claim that a past StartDecode succeeded or fabricate an observed message.
No message, ticket, input, process-memory write or injection is performed here.
"""
from __future__ import annotations
import ctypes as C
import ctypes.wintypes as W
import hashlib,json,struct,time
from collections import OrderedDict
from pathlib import Path
from native_reader_compat import CONTROL_SPANS,compatible_layout

# The SDK identity is an integrity constant, not a profile identifier or key.
# Game executable identities are deliberately not an acceptance condition.
SDK_SHA256='3959ced4f2b035e4149c606da4fd39c55d383fa8c4b239bd99c5255dfaa3dfb8'
SCENE_ROOT_RVA=0x1200fa8
_CHECKS=('code_verified','scene_owner_matches','controller_owner_matches','active_friend_input','no_completion','sdk_link_result','pause_paths_verified','game_identity_stable')
_ENTRANCE_CHECKS=('code_verified','entrance_chain_matches','entrance_ready','nested_scene_type_verified','active_login_input','alternate_input_inactive','sdk_link_result','pause_paths_verified','game_identity_stable')

class _UnsupportedScene(ValueError):pass

def _u32(data,offset=0):return struct.unpack_from('<I',data,offset)[0]
def _layout(data):
    if len(data)<256 or data[:2]!=b'MZ':raise ValueError('Invalid PE')
    pe=_u32(data,60)
    if not 64<=pe<=4096 or pe+24>len(data) or data[pe:pe+4]!=b'PE\0\0' or struct.unpack_from('<H',data,pe+4)[0]!=0x14c:raise ValueError('Unsupported PE')
    optional=pe+24;header=struct.unpack_from('<H',data,pe+20)[0]
    if header<224 or optional+header>len(data) or data[optional:optional+2]!=b'\x0b\x01' or _u32(data,optional+92)<6:raise ValueError('Not PE32')
    count=struct.unpack_from('<H',data,pe+6)[0];base=_u32(data,optional+28);size=_u32(data,optional+56)
    if not 0<count<=96 or not 0x1000<size<=0x10000000:raise ValueError('Invalid image extent')
    sections=[]
    for index in range(count):
        offset=optional+header+index*40
        if offset+40>len(data):raise ValueError('Truncated section table')
        name=data[offset:offset+8].rstrip(b'\0').decode('ascii');virtual,rva,length,raw=struct.unpack_from('<IIII',data,offset+8)
        if raw+length>len(data) or rva<0x1000 or rva+max(virtual,length)>size:raise ValueError('Invalid section extent')
        if any(rva<s['rva']+max(s['virtual'],s['length']) and s['rva']<rva+max(virtual,length) for s in sections):raise ValueError('Overlapping image sections')
        if length and any(s['length'] and raw<s['raw']+s['length'] and s['raw']<raw+length for s in sections):raise ValueError('Overlapping file sections')
        sections.append(dict(name=name,rva=rva,length=length,virtual=virtual,raw=raw,flags=_u32(data,offset+36)))
    def from_rva(rva,length):
        section=next((s for s in sections if s['rva']<=rva and rva+length<=s['rva']+s['length']),None)
        if section is None:raise ValueError('Unmapped file range')
        position=section['raw']+rva-section['rva'];return data[position:position+length]
    relocation_rva,relocation_size=struct.unpack_from('<II',data,optional+96+5*8);relocations=[];relocation_addresses=set()
    if relocation_size:
        table=from_rva(relocation_rva,relocation_size);position=0
        while position<len(table):
            if position+8>len(table):raise ValueError('Truncated relocation block')
            page,block=struct.unpack_from('<II',table,position)
            if block<8 or block%2 or position+block>len(table):raise ValueError('Invalid relocation block')
            for entry in struct.unpack_from('<'+'H'*((block-8)//2),table,position+8):
                kind=entry>>12
                if kind==3:
                    address=page+(entry&0xfff)
                    if address+4>size or address in relocation_addresses:raise ValueError('Invalid relocation extent')
                    relocations.append(address);relocation_addresses.add(address)
                elif kind!=0:raise ValueError('Unsupported relocation type')
            position+=block
    return dict(base=base,size=size,sections=sections,relocations=relocations,from_rva=from_rva)

def _normalized_read(memory,module,layout,rva,length):
    result=bytearray(memory.read(module+rva,length));delta=module-layout['base']
    if delta:
        for address in layout['relocations']:
            if rva<=address and address+4<=rva+length:
                offset=address-rva;struct.pack_into('<I',result,offset,(_u32(result,offset)-delta)&0xffffffff)
            elif address<rva+length and address+4>rva:raise ValueError('Partial relocation range')
    return bytes(result)

class _ReadOnlyMemory:
    def __init__(self,identity):
        self.k=C.WinDLL('kernel32',use_last_error=True);k=self.k;self.handle=None
        k.OpenProcess.argtypes=[W.DWORD,W.BOOL,W.DWORD];k.OpenProcess.restype=W.HANDLE;k.CloseHandle.argtypes=[W.HANDLE]
        k.ReadProcessMemory.argtypes=[W.HANDLE,C.c_void_p,C.c_void_p,C.c_size_t,C.POINTER(C.c_size_t)];k.ReadProcessMemory.restype=W.BOOL
        k.CreateToolhelp32Snapshot.argtypes=[W.DWORD,W.DWORD];k.CreateToolhelp32Snapshot.restype=W.HANDLE
        class Module(C.Structure):
            _fields_=[('size',W.DWORD),('module',W.DWORD),('pid',W.DWORD),('global_usage',W.DWORD),('usage',W.DWORD),('base',C.c_void_p),('image_size',W.DWORD),('handle',W.HMODULE),('name',W.WCHAR*256),('path',W.WCHAR*260)]
        k.Module32FirstW.argtypes=[W.HANDLE,C.POINTER(Module)];k.Module32NextW.argtypes=[W.HANDLE,C.POINTER(Module)]
        self.handle=k.OpenProcess(0x1010,False,identity['pid'])
        if not self.handle:raise OSError('Game read access unavailable')
        snapshot=k.CreateToolhelp32Snapshot(0x18,identity['pid']);self.modules={}
        try:
            if snapshot in (None,C.c_void_p(-1).value):raise OSError('Module snapshot unavailable')
            entry=Module();entry.size=C.sizeof(entry);more=k.Module32FirstW(snapshot,C.byref(entry))
            while more:
                self.modules[entry.name.casefold()]=dict(base=int(entry.base),size=entry.image_size,path=Path(entry.path));more=k.Module32NextW(snapshot,C.byref(entry))
            expected=str(Path(identity['path']).resolve()).casefold()
            games=[module for module in self.modules.values() if str(module['path'].resolve()).casefold()==expected]
            if len(games)!=1:raise ValueError('Game module identity mismatch')
            game=games[0]
            self.base=game['base'];self.size=game['size']
        except Exception:self.close();raise
        finally:
            if snapshot not in (None,C.c_void_p(-1).value):k.CloseHandle(snapshot)
    def read(self,address,length):
        if not 0x10000<=address<=0xffffffff or not 0<length<=0x1000000 or address+length>0x100000000:raise ValueError('Invalid bounded read')
        output=bytearray()
        for offset in range(0,length,65536):
            count=min(65536,length-offset);buffer=C.create_string_buffer(count);got=C.c_size_t()
            if not self.k.ReadProcessMemory(self.handle,address+offset,buffer,count,C.byref(got)) or got.value!=count:raise OSError('Game read failed')
            output.extend(buffer.raw)
        return bytes(output)
    def close(self):
        if self.handle:self.k.CloseHandle(self.handle);self.handle=None

class NativeScanIntent:
    def __init__(self,*,memory_factory=None,identity_query=None):
        self.memory_factory=memory_factory or _ReadOnlyMemory;self.identity_query=identity_query;self._inspector=None;self._verified_code=OrderedDict();self._code_reason='code_unverified'
    def _identity(self,win,hwnd):
        pid=win.window_pid(hwnd)
        if self.identity_query is not None:return self.identity_query(pid)
        query=getattr(win,'query_process',None)
        if query:return query(pid)
        if self._inspector is None:
            from reader_service import ProcessInspector
            self._inspector=ProcessInspector()
        return self._inspector.inspect(pid)
    @staticmethod
    def _same(left,right):return isinstance(left,dict) and isinstance(right,dict) and all(left.get(k) is not None and left.get(k)==right.get(k) for k in ('pid','created','path'))
    def _code_verified(self,memory,identity):
        sdk=memory.modules.get('qrreader.dll')
        if not sdk:self._code_reason='reader_sdk_missing';return False
        game_path=Path(identity['path']);sdk_path=Path(sdk['path']);game_stat=game_path.stat();sdk_stat=sdk_path.stat()
        key=(identity['pid'],identity['created'],memory.base,memory.size,str(game_path.resolve()),game_stat.st_size,game_stat.st_mtime_ns,
             sdk['base'],sdk['size'],str(sdk_path.resolve()),sdk_stat.st_size,sdk_stat.st_mtime_ns)
        now=time.monotonic();cached=self._verified_code.pop(key,None)
        if cached is not None and 0<=now-cached[0]<(5 if cached[1] else 1):
            self._verified_code[key]=cached;self._code_reason=cached[2];return cached[1]
        result=self._verify_code_bytes(memory,identity)
        self._verified_code[key]=(time.monotonic(),result,self._code_reason)
        while len(self._verified_code)>8:self._verified_code.popitem(last=False)
        return result
    def _verify_code_bytes(self,memory,identity):
        self._code_reason='game_layout_incompatible'
        try:
            path=Path(identity['path'])
            if not 4096<=path.stat().st_size<=128*1024*1024:return False
            raw=path.read_bytes();layout=_layout(raw)
            if layout['size']!=memory.size or not compatible_layout(layout):return False
            self._code_reason='loaded_reader_code_changed'
            for _,rva,length,_ in CONTROL_SPANS:
                original=layout['from_rva'](rva,length)
                if _normalized_read(memory,memory.base,layout,rva,length)!=original:return False
            sdk=memory.modules.get('qrreader.dll')
            if not sdk:self._code_reason='reader_sdk_missing';return False
            self._code_reason='reader_sdk_incompatible'
            if not 4096<=sdk['path'].stat().st_size<=16*1024*1024:return False
            sdk_raw=sdk['path'].read_bytes()
            if hashlib.sha256(sdk_raw).hexdigest()!=SDK_SHA256:return False
            sdk_layout=_layout(sdk_raw)
            if sdk_layout['size']!=sdk['size']:return False
            self._code_reason='loaded_reader_sdk_changed'
            for rva,length in ((0x7bf0,0x260),(0x8b60,0x40)):
                if _normalized_read(memory,sdk['base'],sdk_layout,rva,length)!=sdk_layout['from_rva'](rva,length):return False
            self._code_reason='reader_sdk_dispatch_changed'
            for rva,target in ((0xd763b4,0x7db0),(0xd763b8,0x7cd0),(0xd763c4,0x7c60),(0xd763c8,0x7bf0)):
                if _u32(memory.read(memory.base+rva,4))!=sdk['base']+target:return False
            self._code_reason='compatible';return True
        except (OSError,ValueError,TypeError,KeyError,StopIteration,struct.error,OverflowError):return False
    @staticmethod
    def _state(memory):
        base=memory.base;size=memory.size
        def u(address):return _u32(memory.read(address,4))
        def byte(address):return memory.read(address,1)[0]
        if memory.read(base,2)!=b'MZ':raise ValueError('Invalid mapped image')
        def scene_type(address):
            vtable=u(address)
            if not base+4<=vtable<base+size-4:raise ValueError('Invalid scene vtable')
            locator=u(vtable-4)
            if not base<=locator<base+size-16:raise ValueError('Invalid scene locator')
            descriptor=u(locator+12)
            if not base<=descriptor<base+size-168:raise ValueError('Invalid scene descriptor')
            return memory.read(descriptor+8,160).split(b'\0',1)[0]
        manager=u(base+SCENE_ROOT_RVA);scene=u(manager+0x40);kind=scene_type(scene)
        if kind==b'.?AVSceneEntrance@@':
            nested=u(scene+0x40);nested_type=scene_type(nested)
            if nested_type not in (b'.?AVSceneEntrance2nd@@',b'.?AVSceneEntrance3rd@@'):raise _UnsupportedScene('Unsupported entrance implementation')
            # Entrance is a facade. Coordinate offsets must never be read from
            # it. Both logical modes target physical SDK reader 1; therefore
            # an active alternate mode prevents recovery of the main mode.
            return dict(kind='entrance',manager=manager,scene=scene,controller=nested,
                        nested_type=nested_type.decode('ascii'),ready=u(scene+0x38),
                        active=byte(nested+0x80),alternate=byte(nested+0x81),
                        linked=byte(base+0x120648d),callback=u(base+0x120649c))
        if kind!=b'.?AVSceneCoordinate@@':raise _UnsupportedScene('Unsupported scene')
        controller=u(scene+0x54);resource=u(scene+0x48)
        return dict(kind='coordinate',manager=manager,scene=scene,controller=controller,owner=u(controller),resource=resource,
                    phase=u(scene+0x64),mode=u(controller+4),once=byte(controller+0x150),step=u(controller+0x154),
                    complete=byte(controller+0x148),done=byte(controller+0x149),modal=byte(resource+0x31c),
                    linked=byte(base+0x120648d),callback=u(base+0x120649c))
    def inspect(self,win,game_hwnd):
        failure=dict(verified=False,source='native_coordinate_scan_intent',reason='native_intent_unverified')
        memory=None
        try:
            identity=self._identity(win,game_hwnd)
            if not identity or not identity.get('path') or not isinstance(identity.get('created'),str):return dict(failure,reason='game_process_unavailable')
            if win.game_window()!=game_hwnd or win.window_pid(game_hwnd)!=identity['pid']:return dict(failure,reason='game_window_changed')
            memory=self.memory_factory(identity)
            # Compatibility is established before reading version-dependent
            # manager, scene and controller fields from process memory.
            if not self._code_verified(memory,identity):return dict(failure,reason=self._code_reason)
            before=self._state(memory)
            linked=before['linked']==1 and 0xc000<=before['callback']<=0xffff
            if before['kind']=='entrance':
                active=before['ready']==2 and before['active']==1 and before['alternate']==0
                checks=_ENTRANCE_CHECKS;source='native_entrance_scan_intent'
            else:
                active=before['owner']==before['scene'] and before['phase']==4 and before['mode']==1 and before['once']==1 and before['step']==0 and before['complete']==0 and before['done']==0 and before['modal']==0
                checks=_CHECKS;source='native_coordinate_scan_intent'
            if not active or not linked:return dict(failure,reason='native_request_inactive')
            time.sleep(.01);after=self._state(memory);current=self._identity(win,game_hwnd)
            if before!=after or not self._same(identity,current) or win.game_window()!=game_hwnd or win.window_pid(game_hwnd)!=identity['pid']:return dict(failure,reason='native_request_changed')
            checks={key:True for key in checks}
            signature=hashlib.sha256(json.dumps(dict(state=after,pid=identity['pid'],created=identity['created'],base=memory.base),sort_keys=True).encode()).hexdigest()
            return dict(verified=True,source=source,game_hwnd=game_hwnd,game_pid=identity['pid'],game_created=identity['created'],
                        module_base=memory.base,scene=after['scene'],controller=after['controller'],state_signature=signature,checks=checks,
                        historical_start_success_claimed=False,observed_message_claimed=False,tickets_armed=False,memory_writes=False)
        except _UnsupportedScene:return dict(failure,reason='native_scene_unsupported')
        except (OSError,ValueError,TypeError,KeyError,StopIteration,struct.error,OverflowError):return failure
        finally:
            if memory is not None:memory.close()
