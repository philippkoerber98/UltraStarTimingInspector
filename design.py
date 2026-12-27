"""Shared controls and theme for the Windows desktop UI."""
from PySide6.QtCore import Qt, QPointF, QSize, QRectF
from PySide6.QtGui import QPainter,QPen,QColor,QPixmap,QIcon,QPolygonF,QPalette,QFontDatabase,QFont
from PySide6.QtWidgets import QPushButton,QLabel,QHBoxLayout,QFrame,QDoubleSpinBox,QApplication
from functools import lru_cache

CSS = """
QWidget {font: 14px "Segoe UI"; color:#E9EEF6;}
QMainWindow,QDialog,QMessageBox {background:#11151D;}
QFrame#card,QFrame#footer {background:#191F2A;border:1px solid #2B3443;border-radius:10px;}
QLabel {background:transparent;}
QLabel#title {font-size:21px;font-weight:650;}
QLabel#quiet {color:#ACB9CB;font-size:13px;}
QLabel#heading {font-weight:600;font-size:15px;}
QLabel#accent {color:#66E3C6;font-weight:600;}
QPushButton, QComboBox, QAbstractSpinBox, QLineEdit, QToolButton {
 background:#202838;border:1px solid #344155;border-radius:6px;min-height:32px;padding:0 10px;}
QLineEdit,QAbstractSpinBox {background:#101620;selection-background-color:#33685F;}
QAbstractSpinBox QLineEdit {border:0;min-height:20px;padding:0;}
QComboBox {padding-right:17px;}
QPushButton:hover,QComboBox:hover,QToolButton:hover {background:#303C50;border-color:#51637A;}
QPushButton:pressed {background:#35465C;}
QPushButton:focus,QLineEdit:focus,QAbstractSpinBox:focus,QComboBox:focus {border:1px solid #66DCC3;}
QPushButton#primary {background:#63E2C2;color:#0C2623;border:1px solid #63E2C2;font-weight:650;padding:0 15px;}
QPushButton#primary:hover {background:#8DECD4;}
QPushButton#primary:pressed {background:#4EC8A9;}
QPushButton:checked {background:#17443F;border-color:#418478;color:#87F4D6;}
QPushButton:disabled,QPushButton#primary:disabled,QToolButton:disabled,QComboBox:disabled,QAbstractSpinBox:disabled {background:#1B212B;color:#798598;border-color:#2B3340;}
QPushButton#icon {padding:0;min-width:32px;}
QPushButton#play {background:#63E2C2;border:0;border-radius:20px;min-height:40px;min-width:40px;padding:0;}
QPushButton#play:hover {background:#89F5D7;}
QPushButton#play:disabled {background:#546275;}
QToolButton::menu-indicator {image:none;}
QToolButton#rowFolder {min-height:0;padding:0;}
QComboBox#statusFilter {padding-right:34px;}
QComboBox#statusFilter::drop-down {width:30px;border:0;}
QComboBox#statusFilter::down-arrow {image:none;}
QMenu,QComboBox QAbstractItemView {background:#202836;color:#EAF0F7;border:1px solid #404D62;padding:5px;selection-background-color:#304657;}
QMenu::item {padding:8px 18px;border-radius:4px;}
QMenu::item:selected {background:#2C4853;}
QMenu::separator {height:1px;background:#414B5A;margin:5px;}
QMenu::item:disabled {color:#818D9E;}
QTableWidget,QTextEdit,QGraphicsView {background:#161C26;alternate-background-color:#19212C;border:1px solid #303948;border-radius:8px;outline:none;selection-background-color:#244843;selection-color:#F4FFFD;}
QTableWidget::item {padding:0 8px;border:0;}
QTableWidget::item:hover {background:#253446;}
QTableView::indicator {width:15px;height:15px;border-radius:3px;border:1px solid #72859C;background:#111824;}
QTableView::indicator:checked {background:#63E2C2;border-color:#63E2C2;}
QTableView::indicator:hover {border-color:#9BEBD8;}
QHeaderView {background:#202836;border:none;}
QHeaderView::section {padding:8px 7px;background:#202836;color:#BCCBDD;border:none;border-bottom:1px solid #354153;font-weight:600;}
QScrollBar:vertical {background:#131923;width:12px;margin:0;}
QScrollBar:horizontal {background:#131923;height:12px;margin:0;}
QScrollBar::handle {background:#435065;border-radius:5px;min-width:24px;min-height:24px;}
QScrollBar::add-line,QScrollBar::sub-line {height:0;width:0;}
QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
QSlider::groove:horizontal {height:5px;background:#324054;border-radius:2px;}
QSlider::sub-page:horizontal {background:#64DABD;border-radius:2px;}
QSlider::handle:horizontal {background:#81F7D9;width:14px;margin:-5px 0;border-radius:7px;}
QProgressBar {background:#293546;border:0;border-radius:3px;}
QProgressBar::chunk {background:#63E2C2;border-radius:3px;}
QToolTip {color:#F0F6FF;background:#26344A;padding:5px;border:1px solid #506079;}
"""

_fonts_ready=False

def theme(widget):
    global _fonts_ready
    if not _fonts_ready:
        from pathlib import Path
        import os
        fonts=Path(os.environ.get("WINDIR",r"C:\Windows")) / "Fonts"
        for name in ("segoeui.ttf","segoeuib.ttf","seguisb.ttf","seguisym.ttf"):
            if (fonts/name).exists():
                QFontDatabase.addApplicationFont(str(fonts/name))
        QApplication.instance().setFont(QFont("Segoe UI",10))
        _fonts_ready=True
    widget.setStyleSheet(CSS)
    widget.setWindowIcon(icon("wave","#63E2C2"))

@lru_cache(maxsize=60)
def icon(key,tint="#DCE6F5"):
    pix=QPixmap(48,48)
    pix.fill(Qt.transparent)
    pix.setDevicePixelRatio(2)
    p=QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    color=QColor(tint)
    p.setPen(QPen(color,1.9,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
    def path(*coords):
        p.drawPolyline(QPolygonF([QPointF(*pt) for pt in coords]))
    if key=='play':
        p.setBrush(color);p.drawPolygon(QPolygonF([QPointF(8,5),QPointF(19,12),QPointF(8,19)]))
    elif key in ('pause','stop'):
        if key=='stop':p.fillRect(5,5,14,14,color)
        else:
            for x in (6,14):p.fillRect(x,5,4,14,color)
    elif key=='wave':
        for x,h in enumerate((3,7,10,5,8,2)):p.drawLine(2+x*4,12-h,2+x*4,12+h)
    elif key=='folder':
        p.setBrush(QColor(color.red(),color.green(),color.blue(),42))
        p.drawPolygon(QPolygonF([QPointF(2,19),QPointF(2,5),QPointF(9,5),QPointF(11,8),
                                 QPointF(21,8),QPointF(21,19)]))
        path((2,19),(2,5),(9,5),(11,8),(21,8),(21,19),(2,19))
        p.drawLine(3,10,20,10)
    elif key=='export':
        path((12,3),(12,14));path((8,10),(12,14),(16,10))
        path((5,14),(5,20),(19,20),(19,14))
    elif key in ('undo','redo'):
        if key=='redo':p.translate(24,0);p.scale(-1,1)
        path((9,4),(4,9),(9,14));path((4,9),(15,9));p.drawArc(10,9,10,10,-90*16,180*16);path((15,19),(10,19))
    elif key in ('plus','minus','in','out','search'):
        z=key in ('in','out','search')
        c=10 if z else 12
        if z:
            p.drawEllipse(QPointF(10,10),7,7);path((15,15),(21,21))
        if key!='search':
            h=3 if z else 6
            p.drawLine(c-h,c,c+h,c)
            if key in ('plus','in'):p.drawLine(c,c-h,c,c+h)
    elif key=='loop':
        path((4,12),(4,7),(19,7),(16,4));path((19,7),(16,10))
        path((20,12),(20,17),(5,17),(8,20));path((5,17),(8,14))
    elif key=='more':
        p.setBrush(color)
        for x in (5,12,19):p.drawEllipse(QPointF(x,12),1,1)
    elif key=='edit':
        path((4,20),(5,15),(16,4),(20,8),(9,19),(4,20));path((14,6),(18,10))
    elif key=='check':path((4,12),(10,18),(20,6))
    elif key=='back':path((14,5),(7,12),(14,19))
    elif key=='down':path((6,9),(12,15),(18,9))
    p.end()
    return QIcon(pix)

def label(text,role="quiet"):
    lab=QLabel(text)
    lab.setTextFormat(Qt.PlainText)
    lab.setObjectName(role)
    return lab

def row(parent,space=8):
    box=QHBoxLayout()
    box.setSpacing(space)
    parent.addLayout(box)
    return box

def button(box,text,action,key=None,tip="",role=""):
    b=QPushButton(text)
    b.setAutoDefault(False)
    b.setCursor(Qt.PointingHandCursor)
    b.setObjectName(role or ("icon" if not text else ""))
    if key:
        b.setIcon(icon(key,"#102B27" if role in ("primary","play") else "#DCE6F5"))
        b.setIconSize(QSize(19,19))
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(text or tip)
    # Discard clicked(bool) so it cannot replace a captured time or step.
    b.clicked.connect(lambda checked=False: action())
    if box is not None:box.addWidget(b)
    return b

class Number(QDoubleSpinBox):
    def textFromValue(self,value):
        text=super().textFromValue(value)
        sep=self.locale().decimalPoint()
        return text.rstrip("0").rstrip(sep) if sep in text else text
    def wheelEvent(self,event):
        if self.hasFocus():super().wheelEvent(event)
        else:event.ignore()

