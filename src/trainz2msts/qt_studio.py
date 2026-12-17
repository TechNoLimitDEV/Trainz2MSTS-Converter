"""Qt 6 desktop front end for the Trainz2MSTS worker (development preview)."""
from __future__ import annotations

import codecs
import os
import queue
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QProcess, QProcessEnvironment, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QPlainTextEdit, QProgressBar, QSpinBox, QVBoxLayout, QWidget,
)
from . import __version__
from .launcher import _load_releases, _install_release, _data_directory, _safe_tag, _version_key, REQUIRED_CONVERTER_ASSETS

RELEASES = "https://github.com/TechNoLimitDEV/Trainz2MSTS-Converter/releases"
STYLE = """
QWidget { background:#10141e; color:#e4e9f2; font-size:14px; }
QFrame#rail { background:#151b27; border-right:1px solid #293345; }
QFrame#panel { background:#181f2c; border:1px solid #2b3546; border-radius:14px; }
QLabel { background:transparent; }
QLabel#brand { font-size:23px; font-weight:700; color:#f4f7ff; }
QLabel#hero { font-size:29px; font-weight:700; }
QLabel#section { font-size:17px; font-weight:600; }
QLabel#muted { color:#a0aec2; font-size:13px; }
QLabel#notice { color:#ffcb83; font-size:13px; }
QLabel#accent { color:#68e0ce; font-weight:600; }
QPushButton { background:#253044; border:1px solid #3b4960; border-radius:8px; padding:9px 14px; font-weight:600; }
QPushButton:hover { background:#354760; }
QPushButton#primary { background:#60dbc7; color:#0a2528; border:none; font-weight:700; padding:13px; }
QPushButton#primary:hover { background:#92eee0; }
QPushButton:disabled { background:#222a38; color:#78869b; border-color:#303b4e; }
QLineEdit,QComboBox,QSpinBox,QPlainTextEdit { background:#101722; border:1px solid #354258; border-radius:8px; padding:8px; selection-background-color:#326b77; }
QLineEdit:focus,QComboBox:focus,QSpinBox:focus { border:1px solid #60dbc7; }
QComboBox QAbstractItemView { background:#1b2635; selection-background-color:#326b77; }
QProgressBar { background:#101722; border:none; border-radius:5px; height:10px; text-align:center; }
QProgressBar::chunk { background:#60dbc7; border-radius:5px; }
"""

def label(text, name=""):
    w = QLabel(text)
    w.setObjectName(name)
    return w

def panel():
    w = QFrame()
    w.setObjectName("panel")
    layout = QVBoxLayout(w)
    layout.setContentsMargins(20, 17, 20, 17)
    layout.setSpacing(10)
    return w, layout

def button(text, fn, primary=False):
    w = QPushButton(text)
    if primary:
        w.setObjectName("primary")
    w.clicked.connect(fn)
    return w


class Window(QMainWindow):
    def __init__(self, preview=False):
        super().__init__()
        self.preview = preview
        self.setWindowTitle("Trainz2MSTS · Studio")
        self.resize(1320, 920)
        self.setMinimumSize(1060, 850)
        self.setAcceptDrops(True)
        self.events = queue.Queue()
        self.releases = {}
        self.busy = False
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_log)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.pending_text = ""
        root = QWidget()
        self.setCentralWidget(root)
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(245)
        side = QVBoxLayout(rail)
        side.setContentsMargins(20, 26, 20, 22)
        side.setSpacing(15)
        side.addWidget(label("Trainz2MSTS", "brand"))
        side.addWidget(label("CONVERTER  /  STUDIO", "muted"))
        side.addSpacing(15)
        side.addWidget(label("01   Конвертация", "accent"))
        side.addWidget(label("02   Версии и обновления", "muted"))
        side.addSpacing(14)
        side.addWidget(button("Релизы GitHub", lambda: QDesktopServices.openUrl(QUrl(RELEASES))))
        side.addWidget(button("Папка версий", self.open_versions))
        side.addStretch()
        side.addWidget(label("БЕСПЛАТНЫЙ ПРОЕКТ", "accent"))
        side.addWidget(label("TechNoLimitDEV", "muted"))
        side.addWidget(label("Qt 6  ·  " + __version__, "muted"))
        row.addWidget(rail)
        body = QVBoxLayout()
        body.setContentsMargins(30, 25, 30, 22)
        body.setSpacing(15)
        row.addLayout(body, 1)
        body.addWidget(label("Конвертация маршрута", "hero"))
        body.addWidget(label("Trainz  /  CDP или ZIP  →  MSTS / Open Rails", "muted"))

        p, lay = panel()
        lay.addWidget(label("01   Источник и назначение", "section"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.source = QLineEdit()
        self.source.setMinimumHeight(38)
        self.source.setPlaceholderText("Выберите CDP или ZIP до 5 ГБ — можно перетащить файл")
        self.source.textChanged.connect(self.source_changed)
        self.output = QLineEdit()
        self.output.setMinimumHeight(38)
        self.output.setPlaceholderText("Новая или пустая папка / JSON")
        grid.addWidget(label("Исходный файл"), 0, 0, 1, 2)
        grid.addWidget(self.source, 1, 0)
        browse_source = button("Обзор…", self.browse_source)
        browse_source.setMinimumHeight(38)
        grid.addWidget(browse_source, 1, 1)
        grid.addWidget(label("Результат"), 2, 0, 1, 2)
        grid.addWidget(self.output, 3, 0)
        browse_output = button("Обзор…", self.browse_output)
        browse_output.setMinimumHeight(38)
        grid.addWidget(browse_output, 3, 1)
        lay.addLayout(grid)
        self.input_hint = label("CDP: выбранный asset. ZIP: пакетная обработка всех подходящих assets.", "muted")
        self.input_hint.setWordWrap(True)
        lay.addWidget(self.input_hint)
        body.addWidget(p)

        p, lay = panel()
        lay.addWidget(label("02   Параметры и возможности", "section"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.task = QComboBox()
        for title, code in [("Экспорт рельефа GND 21 · экспериментальный","convert"),("Инвентаризация CDP / ZIP","inspect"),("Извлечь исходные ресурсы","extract"),("Проверить рельеф GND 21","terrain")]:
            self.task.addItem(title, code)
        self.task.currentIndexChanged.connect(self.source_changed)
        self.asset = QSpinBox()
        self.asset.setRange(0, 999999)
        self.overlap = QComboBox()
        self.overlap.addItems(["2", "1"])
        grid.addWidget(label("Операция"),0,0)
        grid.addWidget(label("Asset"),0,1)
        grid.addWidget(label("Смещение GND"),0,2)
        grid.addWidget(self.task,1,0)
        grid.addWidget(self.asset,1,1)
        grid.addWidget(self.overlap,1,2)
        grid.setColumnStretch(0, 4)
        lay.addLayout(grid)
        state = label("Рельеф: экспериментальный   ·   Пути / стрелки: не готовы   ·   Сигнализация / пульт: не готовы", "notice")
        state.setWordWrap(True)
        lay.addWidget(state)
        body.addWidget(p)

        p, lay = panel()
        lay.addWidget(label("03   Движок и версии", "section"))
        versions = QHBoxLayout()
        self.version = QComboBox()
        self.version.addItem("Локальная версия из исходников", "")
        self.refresh = button("Проверить версии", self.fetch_versions)
        self.install = button("Установить", self.install_version)
        self.update = button("Обновления", lambda: QDesktopServices.openUrl(QUrl(RELEASES)))
        versions.addWidget(self.version,1)
        for w in (self.refresh,self.install,self.update): versions.addWidget(w)
        lay.addLayout(versions)
        lay.addWidget(label("Версии загружаются из GitHub Releases. Qt-самообновление пока не подключено.", "muted"))
        body.addWidget(p)

        p, lay = panel()
        line = QHBoxLayout()
        line.addWidget(label("04   Журнал и прогресс", "section"))
        line.addStretch()
        self.status = label("Готов к работе", "accent")
        line.addWidget(self.status)
        lay.addLayout(line)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(90)
        self.log.document().setMaximumBlockCount(4000)
        self.log.setPlaceholderText("Здесь будут сообщения движка, предупреждения и отчёт о потерях.")
        self.log.setFont(QFont("Consolas" if sys.platform == "win32" else "DejaVu Sans Mono",10))
        lay.addWidget(self.log,1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        lay.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.run = button("Начать обработку", self.start, True)
        buttons.addWidget(self.run,1)
        lay.addLayout(buttons)
        body.addWidget(p,1)
        footer = label("Сохраняйте авторство исходного маршрута. Соблюдайте лицензии ресурсов. Проект бесплатный.", "muted")
        footer.setWordWrap(True)
        body.addWidget(footer)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)
        self.source_changed()
        if not preview:
            QTimer.singleShot(0,self.fetch_versions)

    def open_versions(self):
        path = _data_directory() / "versions"
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def source_changed(self,*_):
        zipped = Path(self.source.text()).suffix.lower() == ".zip"
        self.asset.setEnabled(not zipped and self.task.currentData() != "inspect" and not self.busy)
        self.overlap.setEnabled(self.task.currentData() == "convert" and not self.busy)

    def set_source(self,path):
        self.source.setText(path)
        p = Path(path)
        suffix = "-OpenRails" if self.task.currentData() in ("convert","extract") else "-report.json"
        if not self.output.text():
            self.output.setText(str(p.with_name(p.stem + suffix)))

    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls() and len(event.mimeData().urls()) == 1:
            if Path(event.mimeData().urls()[0].toLocalFile()).suffix.lower() in (".cdp",".zip"):
                event.acceptProposedAction()

    def dropEvent(self,event):
        if not self.busy:
            self.set_source(event.mimeData().urls()[0].toLocalFile())

    def browse_source(self):
        p,_ = QFileDialog.getOpenFileName(self,"Исходный пакет","","Trainz (*.cdp *.zip);;Все файлы (*)")
        if p: self.set_source(p)

    def browse_output(self):
        if self.task.currentData() in ("convert","extract"):
            p = QFileDialog.getExistingDirectory(self,"Родительский каталог")
            if p: self.output.setText(str(Path(p)/(Path(self.source.text()).stem+"-export")))
        else:
            p,_ = QFileDialog.getSaveFileName(self,"JSON-отчёт","","JSON (*.json)")
            if p: self.output.setText(p)

    def set_busy(self,busy,status):
        self.busy = busy
        self.status.setText(status)
        for w in (self.run,self.refresh,self.install,self.version,self.source,self.output,self.task):
            w.setEnabled(not busy)
        self.source_changed()
        self.progress.setRange(0,0) if busy else self.progress.setRange(0,100)

    def background(self, kind, fn):
        if self.busy: return
        self.set_busy(True,"Выполняется…")
        def work():
            try: self.events.put((kind,fn()))
            except Exception as exc: self.events.put(("error",str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def fetch_versions(self):
        self.background("releases", _load_releases)

    def install_version(self):
        r = self.releases.get(self.version.currentData())
        if r: self.background("installed",lambda: _install_release(r))
        else: self.status.setText("Выберите опубликованную версию")

    def poll(self):
        while not self.events.empty():
            kind,value = self.events.get_nowait()
            self.set_busy(False,"Готов к работе")
            if kind == "releases":
                self.releases = {r.tag:r for r in value if all(n in r.assets for n in (*REQUIRED_CONVERTER_ASSETS,"SHA256SUMS.txt"))}
                self.version.clear()
                self.version.addItem("Локальная версия из исходников","")
                for tag in sorted(self.releases,key=_version_key,reverse=True):
                    self.version.addItem(tag + (" · beta" if self.releases[tag].prerelease else ""),tag)
                self.log.appendPlainText(f"Доступных версий: {len(self.releases)}")
            elif kind == "installed": self.log.appendPlainText(f"Установлено: {value}")
            elif kind == "error": self.log.appendPlainText("Ошибка: "+value)

    def start(self):
        if self.busy: return
        source = Path(self.source.text()).expanduser()
        if not self.source.text() or not source.is_file() or source.suffix.lower() not in (".cdp",".zip"):
            QMessageBox.warning(self,"Источник","Выберите существующий CDP или ZIP."); return
        if source.suffix.lower()==".zip" and source.stat().st_size>5_000_000_000:
            QMessageBox.warning(self,"Размер","ZIP превышает 5 ГБ."); return
        if not self.output.text().strip():
            QMessageBox.warning(self,"Результат","Укажите путь результата."); return
        output = Path(self.output.text()).expanduser().resolve()
        source = source.resolve()
        if output == source:
            QMessageBox.warning(self,"Результат","Нельзя перезаписывать исходный файл."); return
        op = self.task.currentData()
        tag = self.version.currentData()
        args = [op,str(source)]
        if op in ("convert","extract"): args.append(str(output))
        else: args += ["--json",str(output)]
        if op != "inspect": args += ["--asset",str(self.asset.value())]
        if op == "convert": args += ["--gnd-overlap-offset",self.overlap.currentText()]
        if tag:
            exe = _data_directory()/"versions"/_safe_tag(tag)/"Trainz2MSTS-Worker.exe"
            if not exe.is_file():
                QMessageBox.warning(self,"Версия","Сначала установите выбранную версию."); return
            program = str(exe)
        elif getattr(sys,"frozen",False):
            QMessageBox.warning(self,"Версия","Выберите и установите версию движка."); return
        else:
            program = sys.executable
            args = ["-u","-m","trainz2msts.cli"]+args
        self.log.clear()
        self.pending_text = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.set_busy(True,"Обработка…")
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING","utf-8")
        env.insert("PYTHONUNBUFFERED","1")
        self.process.setProcessEnvironment(env)
        self.process.start(program,args)

    def read_log(self):
        text = self.decoder.decode(bytes(self.process.readAllStandardOutput()))
        self.pending_text += text
        lines = self.pending_text.split("\n")
        self.pending_text = lines.pop()
        for line in lines:
            self.log.appendPlainText(line.rstrip())
            match = re.search(r"\[(?:EXPORT |GND |ZIP )?(\d+)/(\d+)\]",line)
            if match:
                self.progress.setRange(0,int(match[2]))
                self.progress.setValue(int(match[1]))

    def finished(self,code,status):
        self.read_log()
        self.pending_text += self.decoder.decode(b"", final=True)
        if self.pending_text: self.log.appendPlainText(self.pending_text)
        self.set_busy(False,"Завершено" if code==0 and status==QProcess.ExitStatus.NormalExit else "Ошибка")
        self.progress.setValue(100 if code==0 else 0)

    def process_error(self,error):
        self.log.appendPlainText(self.process.errorString())
        self.set_busy(False,"Ошибка запуска")

    def closeEvent(self,event):
        if self.busy:
            QMessageBox.information(self,"Обработка","Дождитесь завершения операции перед закрытием.")
            event.ignore()
        else: event.accept()


def main():
    app=QApplication(sys.argv)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    else:
        font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if font_path.is_file():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if families:
            app.setFont(QFont(families[0], 10))
    app.setStyleSheet(STYLE)
    preview="--screenshot" in sys.argv
    w=Window(preview=preview)
    w.show()
    if preview:
        path=sys.argv[sys.argv.index("--screenshot")+1]
        def capture():
            w.grab().save(path)
            app.quit()
        QTimer.singleShot(500,capture)
    return app.exec()

if __name__=="__main__":
    raise SystemExit(main())
