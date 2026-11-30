"""Local game location, independent of process discovery and ticket storage."""
import json
import os
import threading
from collections import deque
from pathlib import Path
from ipc_files import atomic_json

DEFAULT_DISCOVERY_ROOT=Path('C:/prineohk')
CONFIG_NAME='game_settings.json'

def _reparse(path):
    info=path.lstat()
    return path.is_symlink() or bool(getattr(info,'st_file_attributes',0)&0x400)

def validate_executable(value):
    """A manually selected game must have its paired options in the same folder."""
    if not isinstance(value,(str,Path)) or not str(value).strip():
        raise ValueError('Prineo.exe 경로를 설정해 주세요.')
    path=Path(value)
    if not path.is_absolute() or path.name.casefold()!='prineo.exe':
        raise ValueError('게임의 Prineo.exe를 선택해 주세요.')
    try:
        path=path.resolve(strict=True)
        if not path.is_file():raise ValueError('선택한 Prineo.exe를 찾을 수 없습니다.')
        if not (path.parent/'system_options.txt').is_file():
            raise ValueError('Prineo.exe와 system_options.txt가 함께 있는 게임 폴더를 선택해 주세요.')
    except (OSError,RuntimeError) as error:
        raise ValueError('선택한 게임 경로에 접근할 수 없습니다. 경로를 다시 설정해 주세요.') from error
    return path

def discover_executable(root=DEFAULT_DISCOVERY_ROOT,*,max_depth=4,max_directories=128,max_entries=2048):
    """Search this one bounded tree, without following symlinks or junctions."""
    root=Path(root)
    try:
        if not root.is_absolute() or not root.is_dir() or _reparse(root):return None
        resolved=root.resolve(strict=True)
        if os.path.normcase(str(root.absolute()))!=os.path.normcase(str(resolved)):return None
    except (OSError,ValueError,RuntimeError):return None
    def candidate(directory):
        try:
            for path in (directory,directory/'Prineo.exe',directory/'system_options.txt'):
                if _reparse(path):return None
                path.resolve(strict=True).relative_to(resolved)
            return validate_executable(directory/'Prineo.exe')
        except (OSError,ValueError,RuntimeError):return None
    for directory in (root/'game',root):
        found=candidate(directory)
        if found is not None:return found
    queue=deque([(root,0)]);visited=0
    while queue and visited<max_directories:
        directory,depth=queue.popleft();visited+=1
        if directory!=root:
            found=candidate(directory)
            if found is not None:return found
        if depth>=max_depth or visited>=max_directories:continue
        children=[]
        try:
            with os.scandir(directory) as entries:
                for index,entry in enumerate(entries):
                    if index>=max_entries:break
                    if not entry.is_dir(follow_symlinks=False):continue
                    child=Path(entry.path)
                    if _reparse(child):continue
                    child.resolve(strict=True).relative_to(resolved)
                    children.append(child)
        except (OSError,ValueError,RuntimeError):continue
        budget=max_directories-visited-len(queue)
        queue.extend((child,depth+1) for child in sorted(children,key=lambda p:(p.name.casefold(),p.name))[:max(0,budget)])
    return None

def read_selection(root):
    """Read only the ignored local configuration; never invoke discovery."""
    path=Path(root)/'data'/CONFIG_NAME
    try:
        if path.stat().st_size>65536:return None
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data,dict) or not isinstance(data.get('game_exe'),str):return None
        return data
    except (OSError,ValueError,TypeError):return None

class GameSettings:
    def __init__(self,root,*,auto_discover=False,discovery_root=DEFAULT_DISCOVERY_ROOT):
        self.root=Path(root);self.path=self.root/'data'/CONFIG_NAME
        self._lock=threading.RLock();self._selection='';self._source='';self._save_error=False
        data=read_selection(root)
        if data is not None:
            self._selection=data['game_exe'];self._source=data.get('source','saved')
        elif auto_discover and not self.path.exists():
            found=discover_executable(discovery_root)
            self._selection=str(found) if found is not None else '';self._source='auto'
            try:self._save(self._selection,self._source)
            except OSError:self._save_error=True
    def _save(self,path,source):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(self.path,dict(version=1,initialized=True,game_exe=path,source=source),ensure_ascii=False,indent=2)
    @property
    def executable(self):
        with self._lock:return self._selection
    def set_executable(self,value):
        path=validate_executable(value)
        with self._lock:
            self._save(str(path),'manual')
            self._selection=str(path);self._source='manual';self._save_error=False
        return path
    def input_directory(self):
        try:return validate_executable(self.executable).parent
        except ValueError:return None
    def status(self):
        selected=self.executable
        try:path=validate_executable(selected)
        except ValueError as error:
            return dict(valid=False,path=selected,message=str(error))
        message='게임 경로 설정됨 · 이 폴더의 BMP 출력을 자동으로 확인합니다.'
        if self._save_error:message='게임 경로를 찾았지만 설정을 저장하지 못했습니다. 경로를 다시 설정해 주세요.'
        return dict(valid=True,path=str(path),message=message)
