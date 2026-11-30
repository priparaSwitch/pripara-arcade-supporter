"""Ticket capture worker; browsing and generation live in separate widgets."""
import json,sqlite3,threading,time
from pathlib import Path
from PySide6.QtCore import QThread,Signal
from ticket_capture import TicketCapture,DEFAULT_INPUT,DEFAULT_OUTPUT
from game_settings import read_selection,validate_executable

def settings(root,game_settings=None):
    input_dir,output_dir=DEFAULT_INPUT,DEFAULT_OUTPUT
    try:
        data=json.loads((Path(root)/'ticket_settings.json').read_text(encoding='utf-8-sig'))
        if isinstance(data,dict):
            if isinstance(data.get('input_dir'),str) and data['input_dir'].strip():input_dir=Path(data['input_dir'])
            if isinstance(data.get('output_dir'),str) and data['output_dir'].strip():output_dir=Path(data['output_dir'])
    except (OSError,ValueError,TypeError):pass
    if game_settings is not None:input_dir=game_settings.input_directory()
    else:
        selected=read_selection(root)
        if selected is not None:
            try:input_dir=validate_executable(selected['game_exe']).parent
            except ValueError:input_dir=None
    return input_dir,output_dir

class TicketWorker(QThread):
    saved=Signal(dict);status=Signal(dict)
    def __init__(self,root,*,game_settings=None):
        super().__init__();self.root=Path(root);self.game_settings=game_settings;self.stop_event=threading.Event()
    def run(self):
        capture=None;current=None;last_status=0
        try:
            while not self.stop_event.is_set():
                desired=settings(self.root,self.game_settings)
                if desired[0] is None:
                    if capture:capture.close();capture=None
                    current=None
                    if time.monotonic()-last_status>1:
                        self.status.emit({'running':False,'input_dir':'','output_dir':str(desired[1]),'error':'환경설정에서 Prineo.exe 경로를 확인해 주세요.'})
                        last_status=time.monotonic()
                    self.stop_event.wait(.25);continue
                if current!=desired or capture is None:
                    if capture:capture.close();capture=None
                    current=None
                    try:capture=TicketCapture(*desired);current=desired
                    except (OSError,ValueError,sqlite3.Error) as error:
                        self.status.emit({'running':False,'input_dir':str(desired[0]),'output_dir':str(desired[1]),'error':str(error)})
                        self.stop_event.wait(2);continue
                for entry in capture.poll(stop_requested=self.stop_event.is_set):self.saved.emit(entry)
                if time.monotonic()-last_status>1:
                    self.status.emit({'running':capture.input_dir.is_dir(),'input_dir':str(current[0]),'output_dir':str(current[1]),'saved':capture.saved_count,'pending':len(capture.pending),'error':capture.last_error})
                    last_status=time.monotonic()
                self.stop_event.wait(.25)
        except Exception as error:self.status.emit({'running':False,'error':str(error)})
        finally:
            if capture:capture.close()
    def stop(self):self.stop_event.set();return self.wait(10000)
