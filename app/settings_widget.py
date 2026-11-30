"""Game location controls; no game files are edited or launched here."""
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QPushButton,QFileDialog

class SettingsWidget(QWidget):
    changed=Signal(str)
    def __init__(self,settings,parent=None):
        super().__init__(parent);self.settings=settings
        layout=QVBoxLayout(self);layout.setContentsMargins(24,24,24,24);layout.setSpacing(14)
        title=QLabel('게임 경로');title.setObjectName('gameSettingsTitle');layout.addWidget(title)
        row=QHBoxLayout();row.addWidget(QLabel('Prineo.exe'))
        self.path_edit=QLineEdit();self.path_edit.setObjectName('gameExecutablePath');self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText('Prineo.exe 경로를 설정해 주세요.');row.addWidget(self.path_edit,1)
        self.choose_button=QPushButton('경로설정');self.choose_button.setObjectName('chooseGameExecutable')
        self.choose_button.clicked.connect(self.choose_path);row.addWidget(self.choose_button);layout.addLayout(row)
        self.status_label=QLabel();self.status_label.setObjectName('gamePathStatus');self.status_label.setWordWrap(True);layout.addWidget(self.status_label)
        help_label=QLabel('Prineo.exe와 system_options.txt가 함께 있는 게임 폴더를 선택해 주세요.\n선택한 폴더의 BMP를 확인하며, 기존 티켓 보관 위치는 유지합니다.')
        help_label.setWordWrap(True);layout.addWidget(help_label);layout.addStretch(1)
        self.refresh()
    def refresh(self):
        state=self.settings.status();self.path_edit.setText(state['path']);self.path_edit.setToolTip(state['path'])
        self.status_label.setText(state['message']);self.status_label.setProperty('valid',state['valid'])
    def choose_path(self):
        current=self.settings.executable
        initial=str(Path(current).parent) if current else ''
        path,_=QFileDialog.getOpenFileName(self,'Prineo.exe 경로 설정',initial,'Prineo.exe (Prineo.exe);;실행 파일 (*.exe)')
        if path:self.set_path(path)
    def set_path(self,path):
        try:selected=self.settings.set_executable(path)
        except (OSError,ValueError) as error:
            self.status_label.setText(str(error) if isinstance(error,ValueError) else '설정을 저장하지 못했습니다. 저장 폴더의 권한을 확인해 주세요.')
            self.status_label.setProperty('valid',False);return False
        self.refresh();self.changed.emit(str(selected));return True
