"""Durable ticket capture and verified, handle-bound source BMP cleanup."""
import hashlib,io,json,os,sqlite3,stat as statlib,time,uuid
from contextlib import ExitStack
from datetime import datetime,timedelta
from pathlib import Path
from PIL import Image,UnidentifiedImageError
from ipc_files import read_bytes

DEFAULT_INPUT=Path(r'C:\prineohk\game')
DEFAULT_OUTPUT=Path(r'C:\prineohk\TicketData\MyTicket')
SPLIT_Y=508
IGNORED_BMPS=frozenset(('template.bmp','test_qr.bmp'))
def signature(stat):return json.dumps([stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns])
def _identity(stat):return [stat.st_dev,stat.st_ino]
def _absolute(path):return Path(os.path.abspath(path))
def _canonical(path):return os.path.normcase(str(_absolute(path))).casefold()
def _no_reparse(path):
    for part in (path,*path.parents):
        value=part.lstat()
        if statlib.S_ISLNK(value.st_mode) or getattr(value,'st_file_attributes',0)&0x400:
            raise OSError('연결된 경로는 티켓 원본 정리에 사용하지 않습니다.')

class _PinnedFile:
    """Deny writes/renames and dispose only the same verified NTFS handle."""
    def __init__(self,path,*,delete=False,durable=False):
        self.path=_absolute(path);self.stream=None;self.handle=None;self.delete_access=delete
        _no_reparse(self.path)
        if os.name=='nt':
            import ctypes as C,ctypes.wintypes as W,msvcrt
            self.C=C;self.k=C.WinDLL('kernel32',use_last_error=True)
            self.k.CreateFileW.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE]
            self.k.CreateFileW.restype=W.HANDLE;self.k.CloseHandle.argtypes=[W.HANDLE]
            self.k.GetFinalPathNameByHandleW.argtypes=[W.HANDLE,W.LPWSTR,W.DWORD,W.DWORD]
            self.k.GetFinalPathNameByHandleW.restype=W.DWORD
            self.k.SetFileInformationByHandle.argtypes=[W.HANDLE,C.c_int,C.c_void_p,W.DWORD]
            self.k.SetFileInformationByHandle.restype=W.BOOL
            access=0x80000000|(0x10000 if delete else 0)|(0x40000000 if durable else 0)
            handle=self.k.CreateFileW(str(self.path),access,1,None,3,0x80|0x200000,None)
            if handle==C.c_void_p(-1).value:raise C.WinError(C.get_last_error())
            try:fd=msvcrt.open_osfhandle(handle,os.O_BINARY|(os.O_RDWR if durable else os.O_RDONLY))
            except BaseException:self.k.CloseHandle(handle);raise
            self.handle=handle
            try:self.stream=os.fdopen(fd,'r+b' if durable else 'rb')
            except BaseException:os.close(fd);raise
        else:
            fd=os.open(self.path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0));self.stream=os.fdopen(fd,'rb')
        try:
            self.stat=os.fstat(self.stream.fileno())
            if not statlib.S_ISREG(self.stat.st_mode) or getattr(self.stat,'st_file_attributes',0)&0x400:
                raise OSError('일반 파일만 티켓으로 수집합니다.')
            if not self.stat.st_ino:raise OSError('티켓 파일 식별 정보를 확인하지 못했습니다.')
            if self.final_path()!=_canonical(self.path):raise OSError('티켓 파일의 실제 경로가 바뀌었습니다.')
        except BaseException:self.close();raise
    def __enter__(self):return self
    def __exit__(self,*args):self.close()
    def final_path(self):
        if os.name!='nt':return _canonical(self.path)
        C=self.C;buffer=C.create_unicode_buffer(32768)
        count=self.k.GetFinalPathNameByHandleW(self.handle,buffer,len(buffer),0)
        if not 0<count<len(buffer):raise OSError('티켓 파일의 실제 경로를 확인하지 못했습니다.')
        value=buffer.value
        if value.startswith('\\\\?\\UNC\\'):value='\\\\'+value[8:]
        elif value.startswith('\\\\?\\'):value=value[4:]
        return _canonical(value)
    def read(self):self.stream.seek(0);return self.stream.read()
    def matches(self,snapshot):
        current=os.fstat(self.stream.fileno())
        return (_identity(current)==_identity(snapshot) and signature(current)==signature(snapshot)
                and self.final_path()==_canonical(self.path))
    def flush(self):self.stream.flush();os.fsync(self.stream.fileno())
    def delete(self):
        if os.name!='nt' or not self.delete_access:raise OSError('원본 정리는 Windows의 확인된 파일 핸들이 필요합니다.')
        if not self.matches(self.stat):raise OSError('티켓 원본이 변경되어 정리하지 않았습니다.')
        disposition=self.C.c_ubyte(1)
        if not self.k.SetFileInformationByHandle(self.handle,4,self.C.byref(disposition),1):raise self.C.WinError(self.C.get_last_error())
    def close(self):
        if self.stream:self.stream.close();self.stream=None;self.handle=None

def png_bytes(image):
    out=io.BytesIO();image.save(out,'PNG');return out.getvalue()
def publish_new(path,data):
    """Publish a flushed PNG atomically without replacing an existing ticket."""
    path=Path(path)
    if path.exists():
        if read_bytes(path)==data:return
        raise FileExistsError('기존 티켓 파일을 덮어쓰지 않습니다: '+path.name)
    temporary=path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('xb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        if os.name=='nt':
            import ctypes as C,ctypes.wintypes as W
            kernel=C.WinDLL('kernel32',use_last_error=True)
            kernel.MoveFileExW.argtypes=[W.LPCWSTR,W.LPCWSTR,W.DWORD];kernel.MoveFileExW.restype=W.BOOL
            if not kernel.MoveFileExW(str(temporary),str(path),8):raise C.WinError(C.get_last_error())
        else:
            os.link(temporary,path);temporary.unlink();directory=os.open(path.parent,os.O_RDONLY)
            try:os.fsync(directory)
            finally:os.close(directory)
    except FileExistsError:
        if read_bytes(path)!=data:raise
    finally:temporary.unlink(missing_ok=True)
def split_ticket(image):
    rotated=image.convert('RGB').transpose(Image.Transpose.ROTATE_90)
    if rotated.height<=SPLIT_Y:raise ValueError(f'회전한 이미지 높이가 {SPLIT_Y}픽셀보다 작거나 같습니다: {rotated.width}×{rotated.height}')
    return rotated,rotated.crop((0,0,rotated.width,SPLIT_Y)),rotated.crop((0,SPLIT_Y,rotated.width,rotated.height))

class TicketCapture:
    def __init__(self,input_dir=DEFAULT_INPUT,output_dir=DEFAULT_OUTPUT,settle=.75):
        self.input_dir=_absolute(input_dir);self.output_dir=_absolute(output_dir);self.settle=settle
        self.output_dir.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.output_dir/'.ticket_capture.sqlite3',timeout=5)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS sources (path TEXT PRIMARY KEY,signature TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS captures (id TEXT PRIMARY KEY,path TEXT,stamp TEXT UNIQUE,state TEXT,details TEXT)')
        self.pending={};self.errors={};self.saved_count=0;self.last_error=None;self._cleanup_next={};self._poll_now=None
        initialized=self.db.execute("SELECT value FROM meta WHERE key='initialized'").fetchone()
        previous=self.db.execute("SELECT value FROM meta WHERE key='active_input_root'").fetchone();current=self._key(self.input_dir)
        if not initialized or (previous is not None and previous[0]!=current):
            # A legacy initialized DB without the marker keeps unseen prints on
            # upgrade; first launch/new input watches only future BMP changes.
            for path,value in self._scan():self.db.execute('INSERT OR REPLACE INTO sources VALUES (?,?)',(self._key(path),signature(value)))
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('initialized','1')")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('active_input_root',?)",(current,));self.db.commit()
        self.known=dict(self.db.execute('SELECT path,signature FROM sources'))
    @staticmethod
    def _key(path):return _canonical(path)
    def _input_path(self,path):
        path=_absolute(path)
        if (self._key(path.parent)!=self._key(self.input_dir) or path.suffix.casefold()!='.bmp' or path.name.casefold() in IGNORED_BMPS):
            raise ValueError('수집 대상 BMP가 아닙니다.')
        _no_reparse(path);return path
    def _scan(self):
        try:
            if not self.input_dir.is_dir():return []
            _no_reparse(self.input_dir);paths=list(self.input_dir.iterdir())
        except OSError:return []
        result=[]
        for path in paths:
            try:
                self._input_path(path);value=path.lstat()
                if statlib.S_ISREG(value.st_mode):result.append((path,value))
            except (OSError,ValueError):continue
        return result
    def _remember(self,path,sig):
        key=self._key(path);self.known[key]=sig;self.pending.pop(key,None);self.errors.pop(key,None)
    def _files(self,stamp):
        if not isinstance(stamp,str) or len(stamp)!=17 or any(c not in '0123456789-_' for c in stamp):raise ValueError('티켓 출력 이름이 올바르지 않습니다.')
        return [self.output_dir/f'myticket_{stamp}{suffix}.png' for suffix in ('','_tomo','_my')]
    @staticmethod
    def _images(blob):
        if len(blob)<14 or blob[:2]!=b'BM':raise ValueError('BMP 쓰기 완료 대기 중')
        declared=int.from_bytes(blob[2:6],'little')
        if declared and len(blob)<declared:raise ValueError('BMP 쓰기 완료 대기 중')
        with Image.open(io.BytesIO(blob)) as image:image.load();return split_ticket(image)
    def _verified_outputs(self,stack,stamp,images,details):
        files=self._files(stamp);recorded=details.get('outputs');rows=[]
        if recorded is not None and (not isinstance(recorded,list) or len(recorded)!=3):raise ValueError('티켓 출력 검증 정보가 올바르지 않습니다.')
        for index,(destination,expected) in enumerate(zip(files,images)):
            pin=stack.enter_context(_PinnedFile(destination,durable=True));data=pin.read()
            if recorded is not None:
                row=recorded[index]
                if row.get('name')!=destination.name or row.get('sha256')!=hashlib.sha256(data).hexdigest() or row.get('bytes')!=len(data):
                    raise ValueError('저장된 티켓이 변경되어 원본을 보관합니다.')
            with Image.open(io.BytesIO(data)) as image:
                if image.format!='PNG':raise ValueError('PNG 티켓을 확인하지 못했습니다.')
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load();actual=image.convert('RGB')
                if actual.size!=expected.size or actual.tobytes()!=expected.tobytes():raise ValueError('티켓 이미지가 원본과 달라 BMP를 보관합니다.')
            pin.flush();rows.append(dict(name=destination.name,sha256=hashlib.sha256(data).hexdigest(),bytes=len(data),size=list(expected.size)))
        return files,rows
    def _store_details(self,identity,details):
        with self.db:self.db.execute('UPDATE captures SET details=? WHERE id=? AND state=?',(json.dumps(details),identity,'complete'))
    def _delete_complete(self,pin,identity,details):
        try:
            if self.db.execute('SELECT state FROM captures WHERE id=?',(identity,)).fetchone()!=('complete',):raise ValueError('티켓 수집 완료 기록을 확인하지 못했습니다.')
            self._input_path(pin.path)
            if not pin.matches(pin.stat) or hashlib.sha256(pin.read()).hexdigest()!=details['source_sha256']:raise OSError('원본 BMP가 변경되어 정리하지 않았습니다.')
            pin.delete();details['source_cleanup']={'state':'deleted'};self._store_details(identity,details);self._cleanup_next.pop(identity,None)
            if self.last_error=='티켓은 저장됐으며 원본 BMP 정리를 다시 시도합니다: '+pin.path.name:self.last_error=None
            return True
        except (OSError,ValueError,sqlite3.Error) as error:
            details['source_cleanup']={'state':'pending','error_type':type(error).__name__}
            try:self._store_details(identity,details)
            except sqlite3.Error:pass
            self._cleanup_next[identity]=(self._poll_now if self._poll_now is not None else time.monotonic())+1
            self.last_error='티켓은 저장됐으며 원본 BMP 정리를 다시 시도합니다: '+pin.path.name;return False
    def import_ready(self,path,stat):
        path=self._input_path(path);sig=signature(stat)
        with _PinnedFile(path,delete=True) as source:
            if not source.matches(stat):raise OSError('BMP 파일이 아직 갱신 중입니다.')
            blob=source.read();images=self._images(blob)
            if not source.matches(stat):raise OSError('BMP 파일이 아직 갱신 중입니다.')
            source_hash=hashlib.sha256(blob).hexdigest();identity=hashlib.sha256((self._key(path)+'\0'+sig+'\0'+source_hash).encode()).hexdigest()
            job=self.db.execute('SELECT stamp,state,details FROM captures WHERE id=?',(identity,)).fetchone()
            if job:
                stamp,state,encoded=job;details=json.loads(encoded)
                if details.get('source_file_identity') not in (None,_identity(source.stat)):raise OSError('같은 이름의 다른 원본 파일은 정리하지 않습니다.')
            else:
                state='pending';moment=datetime.fromtimestamp(max(stat.st_ctime,stat.st_mtime))
                with self.db:
                    while True:
                        stamp=moment.strftime('%Y-%m-%d_%H%M%S');occupied=self.db.execute('SELECT 1 FROM captures WHERE stamp=?',(stamp,)).fetchone()
                        if not occupied and not any(file.exists() for file in self._files(stamp)):break
                        moment+=timedelta(seconds=1)
                    details={'source':str(path),'source_sha256':source_hash,'source_signature':sig,'source_file_identity':_identity(source.stat),
                             'size':list(images[0].size),'split_y':SPLIT_Y,'source_cleanup':{'state':'pending'}}
                    self.db.execute('INSERT INTO captures VALUES (?,?,?,?,?)',(identity,self._key(path),stamp,'pending',json.dumps(details)))
            files=self._files(stamp)
            if state!='complete':
                for image,destination in zip(images,files):publish_new(destination,png_bytes(image))
            with ExitStack() as outputs:
                files,verified=self._verified_outputs(outputs,stamp,images,details);details['outputs']=verified;details['source_file_identity']=_identity(source.stat)
                with self.db:
                    self.db.execute("UPDATE captures SET state='complete',details=? WHERE id=?",(json.dumps(details),identity))
                    self.db.execute('INSERT OR REPLACE INTO sources VALUES (?,?)',(self._key(path),sig))
                self._remember(path,sig);self.last_error=None
                if state!='complete':self.saved_count+=1
                deleted=self._delete_complete(source,identity,details)
            if state=='complete':return None
            return {'source':str(path),'full':str(files[0]),'tomo':str(files[1]),'my':str(files[2]),'stamp':stamp,'size':list(images[0].size),'split_y':SPLIT_Y,'source_deleted':deleted}
    def _retry_cleanup(self,now,stop_requested):
        attempted=0
        for identity,key,stamp,encoded in self.db.execute("SELECT id,path,stamp,details FROM captures WHERE state='complete'").fetchall():
            if stop_requested() or attempted>=4:break
            if now<self._cleanup_next.get(identity,0):continue
            details=None;path=None
            try:
                details=json.loads(encoded);cleanup=details.get('source_cleanup',{}).get('state')
                if cleanup in ('deleted','absent','replaced','modified'):continue
                path=Path(details['source']);self._input_path(path)
                if self._key(path)!=key or not details.get('source_signature') or not details.get('source_sha256'):continue
                attempted+=1
                with _PinnedFile(path,delete=True) as source:
                    if details.get('source_file_identity') not in (None,_identity(source.stat)):
                        details['source_cleanup']={'state':'replaced'};self._store_details(identity,details);continue
                    if signature(source.stat)!=details['source_signature']:
                        details['source_cleanup']={'state':'modified'};self._store_details(identity,details);continue
                    blob=source.read()
                    if hashlib.sha256(blob).hexdigest()!=details['source_sha256']:
                        details['source_cleanup']={'state':'modified'};self._store_details(identity,details);continue
                    images=self._images(blob)
                    with ExitStack() as outputs:
                        _,verified=self._verified_outputs(outputs,stamp,images,details);details['outputs']=verified;details['source_file_identity']=_identity(source.stat)
                        with self.db:
                            self.db.execute('UPDATE captures SET details=? WHERE id=? AND state=?',(json.dumps(details),identity,'complete'))
                            self.db.execute('INSERT OR REPLACE INTO sources VALUES (?,?)',(key,details['source_signature']))
                        self._remember(path,details['source_signature']);self._delete_complete(source,identity,details)
            except FileNotFoundError:
                if path is not None and not path.exists() and isinstance(details,dict):
                    details['source_cleanup']={'state':'absent'}
                    try:self._store_details(identity,details)
                    except sqlite3.Error:pass
                else:self._cleanup_next[identity]=now+1
            except (OSError,ValueError,KeyError,TypeError,UnidentifiedImageError,sqlite3.Error):self._cleanup_next[identity]=now+1
    def poll(self,now=None,stop_requested=lambda:False):
        now=time.monotonic() if now is None else now;self._poll_now=now;self._retry_cleanup(now,stop_requested)
        scanned=self._scan();found={self._key(path) for path,_ in scanned};events=[]
        for path,stat in scanned:
            if stop_requested():break
            key=self._key(path);sig=signature(stat)
            if self.known.get(key)==sig:continue
            pending=self.pending.get(key)
            if not pending or pending['sig']!=sig:
                self.pending[key]={'sig':sig,'stable_since':now,'next_try':now};continue
            if now-pending['stable_since']<self.settle or now<pending['next_try']:continue
            try:
                event=self.import_ready(path,stat)
                if event is not None:events.append(event)
            except (OSError,ValueError,UnidentifiedImageError,sqlite3.Error) as error:
                self.last_error=path.name+': '+str(error);self.errors[key]=self.last_error;pending['next_try']=now+1
            if len(events)>=4:break
        for key in list(self.pending):
            if key not in found:self.pending.pop(key,None)
        return events
    def close(self):self.db.close()
