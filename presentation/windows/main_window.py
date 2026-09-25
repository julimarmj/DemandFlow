"""
DemandFlow - Janela Principal
Orquestra todas as views: Dashboard, Lista, Kanban, Calendário, Relatórios.
"""
import sys
import ctypes
import ctypes.wintypes
import json
import logging
from datetime import date, datetime
from pathlib import Path
import qtawesome as qta
from itertools import groupby
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QScrollArea, QSplitter, QLineEdit, QComboBox, QStatusBar,
    QSizePolicy, QApplication, QTextEdit,
    QDialog, QTabWidget, QCalendarWidget, QMessageBox, QGraphicsOpacityEffect,
    QGraphicsDropShadowEffect,
)
from PyQt6.QtCore import (
    QEvent, Qt, QTimer, pyqtSignal, QDate, QSettings, QThread, QLocale,
    QPropertyAnimation, QEasingCurve, QPoint, QRect, QVariantAnimation,
)
from PyQt6.QtGui import QBrush, QColor, QFont, QIcon, QTextCharFormat, QPainter, QPen, QCursor, QFontMetrics

from core.domain.entities import (
    Demand, Status, Priority, CATEGORIES, CommentType
)
from core.domain.entities import Reminder
from core.usecases.demand_usecases import DemandUseCases
from presentation.widgets.common_widgets import (
    DemandPreviewPanel, MilestoneCalendarItem, ReminderCalendarItem, StatCard, MiniBarChart, DemandListItem, KanbanCard, BadgeLabel,
    status_badge, priority_badge, _highlight_html, highlight_matches_in_text_edit, animate_splitter_panel, show_toast, NavLiftWrapper,
    CardLiftWrapper, apply_card_shadow, KANBAN_CARD_MIME,
)
from core.domain.text_match import fuzzy_word_match, strip_accents
from core.servicenow import extract_number as _servicenow_number
from presentation.styles.stylesheet import get_stylesheet
from presentation.dialogs.demand_form import DemandFormDialog
from presentation.dialogs.demand_detail import DemandDetailDialog
from presentation.dialogs.assistant_dialog import AssistantDialog
from presentation.widgets.calendar_delegate import IconCalendarWidget
from presentation.dialogs.worklog_dialog import WorkLogDialog
from presentation.dialogs.general_worklog_dialog import GeneralWorkLogDialog, EditWorkLogDialog
from presentation.widgets.worklog_gantt import WorklogGanttWidget
from presentation.widgets.capacity_grid import CapacityGridWidget
from presentation.widgets.spell_check import SpellCheckLineEdit
from infrastructure.services.file_service import DemandFileService
from infrastructure.services.updater import (
    UpdateChecker, UpdateDownloader, apply_update,
    save_pending_changelog, pop_pending_changelog,
)
from presentation.dialogs.whats_new_dialog import WhatsNewDialog
from version import __version__

_MONTHS_PT = [
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
]
_WEEKDAYS_PT = [
    "Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira",
    "Sexta-feira", "Sábado", "Domingo",
]


def _format_date_pt(d: date, with_weekday: bool = True) -> str:
    """Formata data em português, sem depender do locale do sistema operacional."""
    base = f"{d.day} de {_MONTHS_PT[d.month - 1]} de {d.year}"
    return f"{_WEEKDAYS_PT[d.weekday()]}, {base}" if with_weekday else base


# Busca de arquivo na Base de Conhecimento: nº mínimo de caracteres antes de
# vasculhar disco (1 letra bateria em quase tudo, sem ganho nenhum) e teto de
# resultados (buscas muito genéricas não podem deixar a lista gigante).
_KB_FILE_SEARCH_MIN_CHARS = 2
_KB_FILE_MATCH_CAP = 30


class _KBFileSearchWorker(QThread):
    """Procura, por nome, arquivos dentro das pastas das demandas concluídas
    — roda FORA da thread da UI porque é um rglob() por demanda (disco de
    verdade, OneDrive por trás) e isso só tende a ficar mais lento conforme
    o número de demandas concluídas cresce; sem isso a busca ia travar a
    tela a cada tecla digitada.

    Não usa DemandFileService.search_files/QFileIconProvider aqui de
    propósito — construir QIcon fora da thread principal do Qt não é seguro.
    Só devolve dados simples (str/int); o ícone (emoji, via ICON_MAP) é
    resolvido depois, na thread principal, ao montar a linha."""

    finished_search = pyqtSignal(str, list)  # query, [(demand_id, nome_arquivo, caminho), ...]

    def __init__(self, query: str, demands: list, file_service):
        super().__init__()  # sem parent — mesmo motivo dos outros workers desse app (ver file_preview.py)
        self._query = query
        self._demands = demands  # [(id, title), ...]
        self._fs = file_service

    def run(self):
        q = self._query.lower()
        results = []
        for demand_id, _title in self._demands:
            try:
                # _scan_demand_root_once (não find_demand_root): essa versão
                # não tem o retry de ~0,6s pra soluço de sincronização — numa
                # busca em massa como essa, cada demanda SEM pasta pagaria
                # esse retry à toa, e isso se multiplica pelo número de
                # demandas concluídas (era a causa real da busca ficando
                # lenta, não o tamanho dos arquivos em si).
                root = self._fs._scan_demand_root_once(demand_id)  # None se a demanda nunca teve pasta — não cria nada
                if root is None:
                    continue
                for p in root.rglob("*"):
                    if not p.is_file():
                        continue
                    if DemandFileService._is_hidden(p):
                        continue
                    if q in p.name.lower():
                        results.append((demand_id, p.name, str(p)))
                        if len(results) >= _KB_FILE_MATCH_CAP:
                            self.finished_search.emit(self._query, results)
                            return
            except OSError:
                continue
        self.finished_search.emit(self._query, results)


class _SnapOverlay(QWidget):
    """Ghost semi-transparente que mostra onde a janela vai encaixar ao soltar."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(59, 130, 246, 38))
        painter.setPen(QPen(QColor(59, 130, 246, 170), 2))
        painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 8, 8)


class _DemandFrame(QFrame):
    """Janela de demanda flutuante dentro de content_area, com arrastar, redimensionar, snap e maximizar."""
    closed    = pyqtSignal(int)
    minimized = pyqtSignal(int)

    _M = 4   # largura da zona de redimensionamento (px)
    _FRAME_RADIUS = 10   # raio dos cantos no estado flutuante normal (px)

    def __init__(self, demand_id: int, title: str, dlg, dark: bool, parent=None):
        super().__init__(parent)
        self.demand_id     = demand_id
        self._dlg          = dlg
        self._title        = title
        self._dark         = dark
        self._drag_pos     = None
        self._resize_dir   = 0          # 0=none 1=W 2=E 3=S 4=SW 5=SE
        self._resize_start = None       # (globalQPoint, x, y, w, h)
        self._maximized    = False
        self._pre_max      = None       # (x, y, w, h) antes de maximizar
        self._original_geom = None      # (x, y, w, h) na primeira exibição
        self._pre_minimize_geom = None  # QRect antes de minimizar (ver MainWindow._on_frame_minimized)
        self._geom_anim    = None       # QPropertyAnimation de geometria em andamento, se algum
        self._snap_rect    = None       # snap target durante arraste
        self._snap_overlay = None       # _SnapOverlay lazy-criado
        self._cursor_override = False   # se há um override cursor global ativo

        self._cursor_check_timer = QTimer(self)
        self._cursor_check_timer.setInterval(120)
        self._cursor_check_timer.timeout.connect(self._check_cursor_still_valid)

        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("demand_frame")
        self.setMouseTracking(True)

        # Cantos quadrados quando maximizada ou encaixada (snap) numa
        # metade/quarto da tela — só arredondada no estado flutuante normal
        # (ver _set_square_corners, chamado depois que self._bar existir).
        self._corners_square = False

        # Sombra mais forte que a dos cards comuns — é uma janela flutuante
        # por cima do resto da tela, não um card no fluxo normal da página,
        # então precisa "descolar" bem mais do fundo. Sem isso era o único
        # elemento grande do app sem nenhum apply_card_shadow.
        apply_card_shadow(self, blur=36, y_offset=10, alpha=70)

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(self._M, 0, self._M, self._M)
        vbox.setSpacing(0)

        # ── Barra de título ──────────────────────────────────────────────
        # Estilo real (com o radius certo do estado atual) só é aplicado
        # depois, por _set_square_corners — objectName já precisa existir
        # pro seletor da QSS funcionar quando isso acontecer.
        self._bar = QFrame()
        self._bar.setObjectName("df_titlebar")
        self._bar.setFixedHeight(36)
        bh = QHBoxLayout(self._bar)
        bh.setContentsMargins(12, 0, 8, 0)
        bh.setSpacing(4)

        # Mesmo "selo" do logo do app na barra lateral (quadrado com
        # degradê azul→índigo + raio branco), só em miniatura — em vez de
        # um raio avulso, a janela da demanda carrega o símbolo do próprio
        # programa, como um "favicon" de janela.
        ico = QLabel()
        ico.setFixedSize(20, 20)
        ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ico.setPixmap(qta.icon(
            "fa6s.bolt", color="#FFFFFF", options=[{"offset": (0.04, 0.06)}]
        ).pixmap(12, 12))
        ico.setStyleSheet("""
            QLabel {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #60A5FA, stop:1 #6366F1);
                border-radius: 5px;
            }
        """)
        bh.addWidget(ico)

        self._title_bar_lbl = QLabel(title)
        self._title_bar_lbl.setStyleSheet(
            f"color: {'#E2E8F0' if dark else '#1E293B'}; font-size: 13px; font-weight: 600;"
            " background: transparent; border: none;"
        )
        bh.addWidget(self._title_bar_lbl, 1)

        _btn_ss = (
            "QPushButton { background: transparent; border: none; border-radius: 12px; }"
            "QPushButton:hover { background: #475569; }"
        )
        for icon_name, tip, handler in [
            ("fa6s.minus",  "Minimizar",  lambda: self.minimized.emit(self.demand_id)),
            ("fa6s.expand", "Maximizar",  self._toggle_maximize),
            ("fa6s.xmark",  "Fechar",     self.close),
        ]:
            btn = QPushButton()
            btn.setFixedSize(24, 24)
            btn.setIcon(qta.icon(icon_name, color="#94A3B8"))
            btn.setToolTip(tip)
            btn.setStyleSheet(_btn_ss)
            btn.clicked.connect(handler)
            bh.addWidget(btn)
            if icon_name == "fa6s.expand":
                self._max_btn = btn

        self._bar.mousePressEvent       = self._bar_press
        self._bar.mouseMoveEvent        = self._bar_move
        self._bar.mouseReleaseEvent     = self._bar_release
        self._bar.mouseDoubleClickEvent = lambda _: self._titlebar_double_click()
        self._set_square_corners(False)  # pinta o estilo real (flutuante = arredondada)
        vbox.addWidget(self._bar)

        # ── Diálogo embutido ─────────────────────────────────────────────
        dlg.setParent(self)
        dlg.setWindowFlags(Qt.WindowType.Widget)
        dlg.setMinimumSize(420, 300)
        dlg.setCursor(Qt.CursorShape.ArrowCursor)  # impede herança do cursor de redimensionamento do frame
        dlg.show()
        vbox.addWidget(dlg, 1)
        dlg.finished.connect(lambda _: self.close())

    # ── Maximizar / restaurar ─────────────────────────────────────────────

    _GEOM_ANIM_MS = 200

    def _animate_geometry_to(self, target: QRect, duration: int = None, on_finished=None):
        """Anima a mudança de geometria (posição + tamanho ao mesmo tempo)
        em vez de aplicar na hora — usado por maximizar/restaurar/minimizar
        pra dar a sensação de "encolher"/"crescer" em vez de trocar de
        tamanho instantaneamente. SEM DeleteWhenStopped de propósito: mesmo
        motivo do arraste de pílula (ver MainWindow) — se o Qt destruísse o
        objeto sozinho ao terminar, mas ainda houvesse uma referência Python
        viva por aí, um .stop() nela depois bateria num objeto já apagado."""
        old = self._geom_anim
        if old is not None:
            old.stop()
        anim = QPropertyAnimation(self, b"geometry")
        anim.setDuration(duration if duration is not None else self._GEOM_ANIM_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self.geometry())
        anim.setEndValue(target)

        def _cleanup():
            if self._geom_anim is anim:
                self._geom_anim = None

        anim.finished.connect(_cleanup)
        if on_finished:
            anim.finished.connect(on_finished)
        self._geom_anim = anim
        anim.start()

    def _toggle_maximize(self):
        if self._maximized:
            target = QRect(*self._pre_max) if self._pre_max else self.geometry()
            self._maximized = False
            self._max_btn.setIcon(qta.icon("fa6s.expand", color="#94A3B8"))
            self._max_btn.setToolTip("Maximizar")
            self._set_square_corners(False)
        else:
            g = self.geometry()
            self._pre_max = (g.x(), g.y(), g.width(), g.height())
            if self.parent():
                r = self.parent().rect()
                target = QRect(r.x(), r.y(), r.width(), r.height())
            else:
                target = self.geometry()
            self._maximized = True
            self._max_btn.setIcon(qta.icon("fa6s.compress", color="#94A3B8"))
            self._max_btn.setToolTip("Restaurar")
            self._set_square_corners(True)
        self._animate_geometry_to(target)

    def _restore_original(self):
        if self._original_geom:
            self._maximized = False
            self._max_btn.setIcon(qta.icon("fa6s.expand", color="#94A3B8"))
            self._max_btn.setToolTip("Maximizar")
            self._set_square_corners(False)
            self._animate_geometry_to(QRect(*self._original_geom))

    def _titlebar_double_click(self):
        """Duplo-clique na barra: expande se estiver no tamanho normal; se já
        estiver expandida, volta pro tamanho ORIGINAL (não pro tamanho de
        antes de maximizar — diferente do botão de maximizar/restaurar, que
        guarda e restaura a posição/tamanho anteriores)."""
        if self._maximized:
            self._restore_original()
        else:
            self._toggle_maximize()

    # ── Eventos de mouse ─────────────────────────────────────────────────
    def mousePressEvent(self, event):
        self.raise_()
        d = self._resize_zone(event.pos())
        if d:
            g = self.geometry()
            self._resize_dir   = d
            self._resize_start = (
                event.globalPosition().toPoint(),
                g.x(), g.y(), g.width(), g.height(),
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_start:
            gp = event.globalPosition().toPoint()
            dx = gp.x() - self._resize_start[0].x()
            dy = gp.y() - self._resize_start[0].y()
            ox, oy, ow, oh = self._resize_start[1:]
            nx, ny, nw, nh = ox, oy, ow, oh
            d = self._resize_dir
            if d in (1, 4):    # W / SW — move left edge
                nx = ox + dx
                nw = ow - dx
            if d in (2, 5):    # E / SE — move right edge
                nw = ow + dx
            if d in (3, 4, 5): # S / SW / SE — move bottom edge
                nh = oh + dy
            if nw >= 520 and nh >= 400:
                self.setGeometry(nx, ny, nw, nh)
            event.accept()
            return
        self._set_resize_cursor(event.pos())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if not self._resize_start:
            self._clear_cursor_override()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        self._resize_start = None
        self._resize_dir   = 0
        self._clear_cursor_override()
        super().mouseReleaseEvent(event)

    def _resize_zone(self, pos):
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        m = self._M
        bl = x <= m and y >= h - m
        br = x >= w - m and y >= h - m
        if bl: return 4
        if br: return 5
        if x <= m:     return 1
        if x >= w - m: return 2
        if y >= h - m: return 3
        return 0

    # Cursor de redimensionamento usa override global (QApplication), não
    # setCursor por widget — evita "vazamento" por herança para irmãos/filhos
    # (ex.: topbar) quando o mouse passa pela borda e sai do frame.
    def _set_resize_cursor(self, pos):
        _C = Qt.CursorShape
        cursors = {
            1: _C.SizeHorCursor,
            2: _C.SizeHorCursor,
            3: _C.SizeVerCursor,
            4: _C.SizeBDiagCursor,
            5: _C.SizeFDiagCursor,
        }
        d = self._resize_zone(pos)
        if d:
            cursor = cursors[d]
            if self._cursor_override:
                QApplication.changeOverrideCursor(cursor)
            else:
                QApplication.setOverrideCursor(cursor)
                self._cursor_override = True
                self._cursor_check_timer.start()
        else:
            self._clear_cursor_override()

    def _clear_cursor_override(self):
        if self._cursor_override:
            QApplication.restoreOverrideCursor()
            self._cursor_override = False
        self._cursor_check_timer.stop()

    def _check_cursor_still_valid(self):
        """Rede de segurança: confirma que o mouse ainda está na zona de
        resize. Cobre casos em que o evento de saída não chega a tempo
        (comum em cantos, onde a zona é pequena e o mouse 'salta' para fora)."""
        if self._resize_start:
            return  # redimensionando ativamente — não interfere
        global_pos = QCursor.pos()
        local_pos  = self.mapFromGlobal(global_pos)
        if not self.rect().contains(local_pos) or self._resize_zone(local_pos) == 0:
            self._clear_cursor_override()

    # ── Arrastar pela barra ───────────────────────────────────────────────
    def _bar_press(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.pos()
            self._clip_cursor_to_parent()
            # Encaixada (snap) e não maximizada: pegar a barra pra arrastar
            # de novo já devolve os cantos arredondados, antes mesmo de
            # mover — do jeito que estava encaixada, ela ia continuar
            # quadrada flutuando solta pela tela, o que não faz sentido.
            if self._corners_square and not self._maximized:
                self._set_square_corners(False)

    def _bar_move(self, event):
        if self._drag_pos and (event.buttons() & Qt.MouseButton.LeftButton):
            if self._maximized:
                return
            new_pos = event.globalPosition().toPoint() - self._drag_pos
            self.move(new_pos)
            self._update_snap(event.globalPosition().toPoint())

    def _bar_release(self, _):
        self._drag_pos = None
        self._unclip_cursor()
        if self._snap_rect:
            self.setGeometry(*self._snap_rect)
            self._maximized = False
            self._snap_rect = None
            # Encaixada numa metade/quarto da tela — cantos quadrados pra
            # encostar limpo nas bordas da área de conteúdo, mesma ideia do
            # maximizar (vale pra encaixe parcial, não só tela cheia).
            self._set_square_corners(True)
        ov = self._snap_overlay
        if ov:
            ov.hide()

    def _clip_cursor_to_parent(self):
        p = self.parent()
        if not p:
            return
        tl = p.mapToGlobal(p.rect().topLeft())
        br = p.mapToGlobal(p.rect().bottomRight())
        rect = ctypes.wintypes.RECT(tl.x(), tl.y(), br.x(), br.y())
        ctypes.windll.user32.ClipCursor(ctypes.byref(rect))

    def _unclip_cursor(self):
        ctypes.windll.user32.ClipCursor(None)

    def closeEvent(self, event):
        self._unclip_cursor()
        super().closeEvent(event)

    def _set_square_corners(self, square: bool):
        """Cantos arredondados no estado flutuante normal; quadrados quando
        maximizada ou encaixada (snap) numa metade/quarto da tela — pra
        encostar limpo nas bordas/cantos da área de conteúdo em vez de
        sobrar curva contra uma quina reta, igual ao comportamento nativo
        do Windows. A barra de título precisa do MESMO raio nos cantos de
        cima: ela fica colada na borda superior do frame (margem 0 ali,
        diferente dos outros 3 lados — ver vbox.setContentsMargins acima),
        então sem isso seu próprio canto quadrado cobriria a curva do
        frame por baixo dela."""
        self._corners_square = square
        radius = 0 if square else self._FRAME_RADIUS
        bg  = "#1E293B" if self._dark else "#FFFFFF"
        brd = "#334155" if self._dark else "#CBD5E1"
        self.setStyleSheet(
            f"QFrame#demand_frame {{ background: {bg}; border: 1px solid {brd};"
            f" border-radius: {radius}px; }}"
        )
        bar_bg  = "#0F172A" if self._dark else "#F1F5F9"
        bar_brd = "#334155" if self._dark else "#E2E8F0"
        self._bar.setStyleSheet(
            f"QFrame#df_titlebar {{ background: {bar_bg};"
            f" border-bottom: 1px solid {bar_brd};"
            f" border-top-left-radius: {radius}px; border-top-right-radius: {radius}px; }}"
        )

    def set_dark(self, dark: bool):
        self._dark = dark
        self._set_square_corners(self._corners_square)
        self._title_bar_lbl.setStyleSheet(
            f"color: {'#E2E8F0' if dark else '#1E293B'}; font-size: 13px; font-weight: 600;"
            " background: transparent; border: none;"
        )

    def _ensure_snap_overlay(self):
        if self._snap_overlay is None and self.parent():
            self._snap_overlay = _SnapOverlay(self.parent())
        return self._snap_overlay

    def _update_snap(self, global_pos):
        p = self.parent()
        if not p:
            return
        lp  = p.mapFromGlobal(global_pos)
        px, py = lp.x(), lp.y()
        pw, ph = p.width(), p.height()
        THRESH  = 20
        nl = px <= THRESH
        nr = px >= pw - THRESH
        nt = py <= THRESH
        nb = py >= ph - THRESH
        hw, hh = pw // 2, ph // 2

        if   nl and nt: snap = (0,   0,   hw,       hh)
        elif nr and nt: snap = (hw,  0,   pw - hw,  hh)
        elif nl and nb: snap = (0,   hh,  hw,       ph - hh)
        elif nr and nb: snap = (hw,  hh,  pw - hw,  ph - hh)
        elif nl:        snap = (0,   0,   hw,       ph)
        elif nr:        snap = (hw,  0,   pw - hw,  ph)
        elif nt:        snap = (0,   0,   pw,       hh)
        else:           snap = None

        self._snap_rect = snap
        ov = self._ensure_snap_overlay()
        if ov is None:
            return
        if snap:
            ov.setGeometry(*snap)
            ov.show()
            self.raise_()   # mantém a janela arrastada acima do ghost
        else:
            ov.hide()

    def closeEvent(self, event):
        self._clear_cursor_override()
        if self._snap_overlay:
            self._snap_overlay.hide()
        self.closed.emit(self.demand_id)
        super().closeEvent(event)


logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):

    def __init__(self, use_cases: DemandUseCases, file_service=None, ai_service=None):
        super().__init__()
        self._uc   = use_cases
        self._fs   = file_service
        self._ai = ai_service

        _s = QSettings("DemandFlow", "DemandFlow")
        self._dark = _s.value("dark_mode", False, type=bool)
        self._sidebar_collapsed = _s.value("sidebar_collapsed", False, type=bool)
        geom = _s.value("window_geometry")
        if geom:
            self.restoreGeometry(geom)
        else:
            self.setWindowState(Qt.WindowState.WindowMaximized)
        self._current_view = "dashboard"
        # Rastreio de "quais abas já têm conteúdo pronto/em dia" — ver
        # _mark_data_changed, _refresh_dirty_views_in_background e o trecho
        # correspondente em _show_view. _views_loaded: já foi montada
        # alguma vez (não precisa mais do estado "vazio, precisa carregar
        # na hora"). _views_dirty: foi montada, mas algo mudou desde então
        # e ela ainda não foi atualizada (nem em segundo plano, nem porque
        # o usuário ainda não voltou pra ela).
        self._views_loaded: set[str] = set()
        self._views_dirty:  set[str] = set()
        self._bg_refresh_timer = QTimer(self)
        self._bg_refresh_timer.setSingleShot(True)
        self._bg_refresh_timer.setInterval(400)
        self._bg_refresh_timer.timeout.connect(self._refresh_dirty_views_in_background)
        self._selected_demand_id = None   # id do card elevado/selado na lista de demandas
        # "Atrasadas" (ver StatCard no dashboard) não é um valor de Status/
        # Priority que dê pra jogar num combo — é uma propriedade calculada
        # (is_overdue) por demanda. Guarda à parte, resetado sempre que o
        # usuário mexe manualmente num filtro de verdade (ver _refresh_demands).
        self._quick_overdue_filter = False
        self._demand_card_wrappers: dict[int, CardLiftWrapper] = {}
        self._assistant_dialog = None
        self._detail_windows: dict[int, _DemandFrame] = {}   # demand_id -> floating frame
        self._demand_pills:   dict[int, QFrame] = {}   # demand_id -> pill frame
        # Arrastar pílula pra reordenar, com animação (ver _add_demand_pill e
        # o bloco "Arrastar pílula" mais abaixo)
        self._pill_drag_id       = None    # demand_id sendo arrastado, ou None
        self._pill_drag_start    = None    # QPoint global de onde o clique começou
        self._pill_dragging      = False   # já passou do limiar e virou arraste de verdade
        self._pill_drag_offset_x = 0       # onde dentro da pílula o clique pegou (mantém ao seguir o cursor)
        self._pill_siblings_order: list[int] = []  # ordem das OUTRAS pílulas, capturada no início do arraste
        self._pill_sibling_x: dict[int, int] = {}  # posição x "oficial" de cada vizinha (ver _update_pill_drag)
        self._pill_last_gap_index = None   # posição onde a pílula arrastada "encaixaria" agora
        self._pill_slide_anims: dict[int, QPropertyAnimation] = {}  # demand_id -> animação em andamento
        self._pill_container_frozen_size = None  # tamanho do container congelado durante o arraste
        self._gantt_zoom = 1.0                 # multiplicador de pixels-por-hora no Gantt
        self._gantt_pinned: set[int] = set()   # demandas fixadas no Gantt sem apontamentos ainda
        self._gantt_general_pinned = False     # "Atividades Avulsas" fixada no Gantt sem apontamento ainda
        self._missing_hours_checked_date = None   # último dia em que já avisamos sobre horas faltantes

        # Histórico "debounced" dos ajustes na grade de Planejamento — acumula
        # as mudanças da demanda em edição e só grava 1 entrada consolidada
        # quando troca de demanda, sai da aba, ou fica um tempo sem editar.
        self._planning_active_demand_id = None
        self._planning_pending: dict = {}   # {week_start: (horas_antigas, horas_novas)}
        self._planning_flush_timer = QTimer(self)
        self._planning_flush_timer.setSingleShot(True)
        self._planning_flush_timer.setInterval(20000)   # 20s sem editar -> grava
        self._planning_flush_timer.timeout.connect(self._flush_planning_history)

        self.setWindowTitle("DemandFlow — Gestão de Demandas")
        # 1280 media EXATO no melhor caso sintético (poucos px de sobra) —
        # com dados reais (nomes de categoria mais longos, títulos maiores)
        # ou escala de tela (DPI) acima de 100%, estourava e voltava a
        # precisar de scroll horizontal no Dashboard. 1360 dá folga real,
        # testado com dados de tamanho realista.
        self.setMinimumSize(1440, 820)
        self.resize(1440, 860)

        self._update_banner  = None   # QFrame criado sob demanda
        self._update_url     = ""
        self._update_version = ""
        self._update_notes   = ""
        self._downloader     = None

        self._build_ui()
        self._apply_theme()
        self._show_view("dashboard")
        self._start_alert_timer()
        QTimer.singleShot(900, self._maybe_check_missing_hours)
        QTimer.singleShot(3000, self._start_update_check)
        QTimer.singleShot(600, self._maybe_show_whats_new)
        QTimer.singleShot(500, self._restore_open_demands)
        # Pré-carrega as outras abas em segundo plano pouco depois do
        # Dashboard aparecer — mesmo mecanismo usado depois de qualquer
        # criação/edição (ver _mark_data_changed): trata "nunca foi
        # carregada" igual a "está desatualizada".
        QTimer.singleShot(400, self._mark_data_changed)

    # ── UI Build ──────────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_h = QHBoxLayout(central)
        main_h.setContentsMargins(0, 0, 0, 0)
        main_h.setSpacing(0)

        self._build_sidebar(main_h)

        right = QWidget()
        right.setObjectName("right_panel")
        self._right_panel = right
        right_v = QVBoxLayout(right)
        right_v.setContentsMargins(0, 0, 0, 0)
        right_v.setSpacing(0)

        self._build_topbar(right_v)

        # Banner de atualização (oculto até update_available)
        self._update_banner = self._build_update_banner()
        right_v.addWidget(self._update_banner)

        # Content area (stack via show/hide)
        self.content_area = QWidget()
        content_layout = QVBoxLayout(self.content_area)
        # Topo reduzido (24 -> 12): esse valor é compartilhado por TODAS as
        # views (Dashboard, Demandas, Kanban etc.) — pedido veio olhando
        # Demandas, mas o espaço entre o topbar e o conteúdo é o mesmo em
        # qualquer aba, então essa redução vale pra todas.
        content_layout.setContentsMargins(28, 12, 28, 24)
        content_layout.setSpacing(0)

        self._views: dict[str, QWidget] = {}
        self._views["dashboard"] = self._build_dashboard_view()
        self._views["demands"]   = self._build_demands_view()
        self._views["kanban"]    = self._build_kanban_view()
        self._views["calendar"]  = self._build_calendar_view()
        self._views["reports"]   = self._build_reports_view()
        self._views["planning"]  = self._build_planning_view()
        self._views["knowledge"] = self._build_knowledge_view()

        for v in self._views.values():
            content_layout.addWidget(v)
            v.hide()

        self.content_area.installEventFilter(self)
        right_v.addWidget(self.content_area)
        main_h.addWidget(right)

        self.statusBar().showMessage(f"DemandFlow v{__version__} — Pronto")

    # ── Sidebar ────────────────────────────────────────────────────────────────

    _SIDEBAR_EXPANDED_W  = 220
    _SIDEBAR_COLLAPSED_W = 68

    def _build_sidebar(self, parent_layout):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        self._sidebar = sidebar
        sidebar.setFixedWidth(
            self._SIDEBAR_COLLAPSED_W if self._sidebar_collapsed else self._SIDEBAR_EXPANDED_W
        )
        sb_v = QVBoxLayout(sidebar)
        sb_v.setContentsMargins(0, 0, 0, 0)
        sb_v.setSpacing(0)

        # Logo — SEM layout manager aqui de propósito: ícone, nome e versão são
        # filhos diretos de logo_frame, posicionados via .move(x, y). Layout
        # (QHBoxLayout/QVBoxLayout + stretch/spacing/padding) deixa ajuste fino
        # manual chato — pra mexer é só trocar os números do .move()/.resize()
        # abaixo, sem se preocupar com o resto se reorganizando sozinho.
        logo_frame = QFrame()
        logo_frame.setFixedHeight(100)   # <- altura total da área do logo

        logo_icon = QLabel(logo_frame)
        logo_icon.setFixedSize(38, 38)                # <- tamanho do quadrado do ícone
        logo_icon.move(15, 30)                         # <- posição do ícone (x, y)
        logo_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # offset compensa o glifo do fa6s.bolt não ser simetricamente
        # centralizado no próprio quadrado — sem isso ele visualmente "sobra"
        # pra baixo/direita dentro do tile.
        logo_icon.setPixmap(qta.icon(
            "fa6s.bolt", color="#FFFFFF", options=[{"offset": (0.04, 0.06)}]
        ).pixmap(22, 22))                              # <- tamanho do raio dentro do quadrado
        logo_icon.setStyleSheet("""
            QLabel {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #60A5FA, stop:1 #6366F1);
                border-radius: 10px;
            }
        """)
        apply_card_shadow(logo_icon, blur=14, y_offset=3, alpha=55)

        # Tamanho do texto é dado na mão (.resize) em vez de .adjustSize() —
        # adjustSize() calcula ANTES do QSS (fonte/negrito) ser aplicado de
        # verdade no widget, e o texto acaba cortado porque a caixa fica
        # pequena demais. Só aumentar a largura/altura abaixo se cortar.
        name_lbl = QLabel("DemandFlow", logo_frame)
        name_lbl.setObjectName("logo_label")
        name_lbl.resize(160, 30)                       # <- tamanho da caixa do nome (w, h)
        name_lbl.move(65, 32)                          # <- posição do nome (x, y)

        ver_lbl = QLabel(f"v{__version__}", logo_frame)
        ver_lbl.setObjectName("version_label")
        ver_lbl.resize(43, 20)                         # <- tamanho da caixa da versão (w, h)
        ver_lbl.move(88, 74)                           # <- posição da versão (x, y)

        # Nome e versão somem quando a sidebar está retraída — só o
        # quadrado do ícone continua (ver _refresh_sidebar_collapsed_state).
        self._logo_name_lbl = name_lbl
        self._logo_ver_lbl  = ver_lbl
        name_lbl.setVisible(not self._sidebar_collapsed)
        ver_lbl.setVisible(not self._sidebar_collapsed)

        sb_v.addWidget(logo_frame)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sb_v.addWidget(sep)

        # Nav
        nav_container = QWidget()
        nav_v = QVBoxLayout(nav_container)
        nav_v.setContentsMargins(8, 8, 8, 8)
        nav_v.setSpacing(2)

        self._nav_buttons: dict[str, QPushButton] = {}
        self._nav_wrappers: dict[str, NavLiftWrapper] = {}
        self._nav_icon_names: dict[str, str] = {
            "dashboard": "fa6s.gauge-high",
            "demands":   "fa6s.list-check",
            "kanban":    "fa6s.table-columns",
            "calendar":  "fa6s.calendar-days",
            "reports":   "fa6s.clock",
            "planning":  "fa6s.chart-column",
            "knowledge": "fa6s.book-open",
        }

        # Botão de retrair/expandir — primeiro item da lista, com o mesmo
        # visual e animação de elevação dos demais (NavLiftWrapper), só que
        # sem view associada: alterna a largura da sidebar em vez de trocar
        # de página. Nunca mostra texto (só a setinha, sempre centralizada
        # via [collapsed="true"] fixo) — ícone/tooltip corretos são
        # aplicados logo abaixo por _refresh_sidebar_collapsed_state().
        self._collapse_btn = QPushButton()
        self._collapse_btn.setObjectName("nav_btn")
        self._collapse_btn.setProperty("collapsed", True)
        self._collapse_btn.setFixedHeight(38)
        self._collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_btn.clicked.connect(self._toggle_sidebar_collapse)
        nav_v.addWidget(NavLiftWrapper(self._collapse_btn, btn_height=38))

        nav_items = [
            ("dashboard", "Dashboard"),
            ("demands",   "Demandas"),
            ("kanban",    "Kanban"),
            ("calendar",  "Calendário"),
            ("reports",   "Horas"),
            ("planning",  "Planejamento"),
            ("knowledge", "Base Conhecimento"),
        ]

        _nav_c = "#64748B"  # cor inicial (modo claro)
        for key, label in nav_items:
            btn = QPushButton()
            btn.setIcon(qta.icon(self._nav_icon_names[key], color=_nav_c))
            btn.setObjectName("nav_btn")
            btn.setFixedHeight(38)
            btn.clicked.connect(lambda _, k=key: self._show_view(k))
            self._apply_btn_text(btn, label)
            wrap = NavLiftWrapper(btn, btn_height=38)
            nav_v.addWidget(wrap)
            self._nav_buttons[key] = btn
            self._nav_wrappers[key] = wrap

        nav_v.addStretch()
        sb_v.addWidget(nav_container, 1)

        # Bottom area
        bottom = QFrame()
        bottom.setStyleSheet("border-top: 1px solid rgba(0,0,0,0.1); padding: 12px 16px;")
        bot_v = QVBoxLayout(bottom)
        bot_v.setSpacing(8)
        bot_v.setContentsMargins(0, 0, 0, 0)

        self._assist_btn = QPushButton()
        self._assist_btn.setObjectName("sidebar_action_btn")
        self._assist_btn.setIcon(qta.icon("fa6s.robot", color="#64748B"))
        self._assist_btn.clicked.connect(self._show_assistant)
        self._apply_btn_text(self._assist_btn, "  Assistente IA")
        bot_v.addWidget(self._assist_btn)

        self.alert_btn = QPushButton()
        self.alert_btn.setObjectName("sidebar_action_btn")
        self.alert_btn.setIcon(qta.icon("fa6s.bell", color="#64748B"))
        self.alert_btn.clicked.connect(self._show_alerts)
        self._apply_btn_text(self.alert_btn, "0 Alertas")
        bot_v.addWidget(self.alert_btn)

        self._theme_btn = QPushButton()
        self._theme_btn.setObjectName("sidebar_action_btn")
        self._theme_btn.setIcon(qta.icon("fa6s.moon", color="#64748B"))
        self._theme_btn.clicked.connect(self._toggle_theme)
        self._apply_btn_text(self._theme_btn, "  Tema Escuro")
        bot_v.addWidget(self._theme_btn)

        sb_v.addWidget(bottom)

        # Estado inicial correto dos ícones/tooltip do botão de retrair e da
        # propriedade QSS "collapsed" de todo mundo, caso a sidebar já tenha
        # carregado retraída (preferência salva de uma sessão anterior).
        self._refresh_sidebar_collapsed_state()

        # Sombra sutil pra separar a sidebar da área de conteúdo com mais
        # clareza do que só a linha de 1px da borda — desloca só pra
        # direita (positivo em x, 0 em y), já que a sidebar fica colada na
        # borda esquerda da janela e o que precisa se destacar é a divisa
        # dela com o conteúdo principal, à direita.
        sidebar_shadow = QGraphicsDropShadowEffect(sidebar)
        sidebar_shadow.setBlurRadius(16)
        sidebar_shadow.setOffset(3, 0)
        sidebar_shadow.setColor(QColor(0, 0, 0, 35))
        sidebar.setGraphicsEffect(sidebar_shadow)

        parent_layout.addWidget(sidebar)

    def _apply_btn_text(self, btn: QPushButton, text: str):
        """Define o texto 'de verdade' de um botão da sidebar (navegação,
        Assistente IA, Alertas, Tema, retrair/expandir) — usar sempre isso
        em vez de btn.setText() direto nesses botões. Guarda o texto numa
        property e só mostra ele se a sidebar estiver expandida; retraída,
        o botão fica só com o ícone. Sem isso, uma atualização de texto
        enquanto retraída (ex.: contador de alertas, "Tema Claro"/"Tema
        Escuro") faria o texto reaparecer até a próxima retração."""
        btn.setProperty("_full_text", text)
        btn.setText("" if self._sidebar_collapsed else text)

    def _toggle_sidebar_collapse(self):
        self._sidebar_collapsed = not self._sidebar_collapsed
        QSettings("DemandFlow", "DemandFlow").setValue("sidebar_collapsed", self._sidebar_collapsed)
        self._refresh_sidebar_collapsed_state()
        self._animate_sidebar_width()

    def _refresh_sidebar_collapsed_state(self):
        collapsed = self._sidebar_collapsed

        self._logo_name_lbl.setVisible(not collapsed)
        self._logo_ver_lbl.setVisible(not collapsed)

        # Retrair/expandir fica só com a setinha sempre — nunca mostra
        # texto, independente do estado (por isso não passa por
        # _apply_btn_text nem entra na lista de botões abaixo).
        color = "#94A3B8" if self._dark else "#64748B"
        self._collapse_btn.setIcon(qta.icon(
            "fa6s.angles-right" if collapsed else "fa6s.angles-left", color=color))
        self._collapse_btn.setToolTip("Expandir menu" if collapsed else "Retrair menu")

        buttons = [self._assist_btn, self.alert_btn, self._theme_btn, *self._nav_buttons.values()]
        for btn in buttons:
            # Reaplica o texto já guardado — só precisa disso pra
            # esconder/mostrar de novo (a lógica de mostrar ou não já está
            # dentro de _apply_btn_text).
            self._apply_btn_text(btn, btn.property("_full_text") or "")
            # [collapsed="true"] no QSS zera o padding lateral do botão e
            # centraliza o ícone (a versão expandida usa padding assimétrico
            # pra caber o texto do lado do ícone) — sem reavaliar o estilo
            # depois de mudar a property, o QSS de seletor dinâmico não
            # atualiza sozinho.
            btn.setProperty("collapsed", collapsed)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            if not collapsed:
                btn.setToolTip("")  # expandida: o texto já diz tudo, sem tooltip redundante
        if collapsed:
            for btn in self._nav_buttons.values():
                btn.setToolTip(btn.property("_full_text") or "")
            self._assist_btn.setToolTip(self._assist_btn.property("_full_text").strip())
            self.alert_btn.setToolTip(self.alert_btn.property("_full_text").strip())
            self._theme_btn.setToolTip(self._theme_btn.property("_full_text").strip())

    def _animate_sidebar_width(self):
        target = self._SIDEBAR_COLLAPSED_W if self._sidebar_collapsed else self._SIDEBAR_EXPANDED_W
        if getattr(self, "_sidebar_width_anim", None) is not None:
            self._sidebar_width_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(200)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self._sidebar.width())
        anim.setEndValue(target)
        anim.valueChanged.connect(lambda v: self._sidebar.setFixedWidth(int(v)))
        self._sidebar_width_anim = anim
        anim.start()

    # ── Topbar ─────────────────────────────────────────────────────────────────

    def _build_topbar(self, parent_layout):
        topbar = QFrame()
        topbar.setObjectName("topbar")
        topbar.setFixedHeight(56)
        tb_h = QHBoxLayout(topbar)
        tb_h.setContentsMargins(1, 0, 24, 2)
        tb_h.setSpacing(12)

        title_block = QWidget()
        title_block.setStyleSheet("background: transparent;")
        tb_v = QVBoxLayout(title_block)
        tb_v.setContentsMargins(0, 0, 0, 0)
        tb_v.setSpacing(0)
        self.page_title = QLabel("Dashboard")
        self.page_title.setObjectName("page_title")

        self.page_subtitle = QLabel(_format_date_pt(date.today()))
        self.page_subtitle.setObjectName("page_subtitle")
                                   
        tb_v.addWidget(self.page_title)
        tb_v.addWidget(self.page_subtitle)
        tb_h.addWidget(title_block)
        tb_h.addStretch()

        # Pills para demandas abertas (alinhadas à base, estilo aba)
        pills_container = QWidget()
        # WA_NoSystemBackground em vez de QSS "background: transparent" — com
        # Fusion + stylesheet de app, um ancestral com fundo transparente via
        # QSS faz qualquer tooltip de um descendente (ex.: as pills) renderizar
        # preta, ignorando a paleta/QSS de QToolTip. Este atributo consegue o
        # mesmo efeito visual (deixa o fundo do pai aparecer) sem QSS.
        pills_container.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        pills_container.setAutoFillBackground(False)
        pills_container.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        self._demand_pills_layout = QHBoxLayout(pills_container)
        self._demand_pills_layout.setContentsMargins(0, 0, 0, 0)
        self._demand_pills_layout.setSpacing(6)
        self._demand_pills_layout.setAlignment(Qt.AlignmentFlag.AlignBottom)
        tb_h.addWidget(pills_container, 0, Qt.AlignmentFlag.AlignBottom)

        # Separa as pílulas das demandas fixadas do botão de ação — sem isso
        # os dois grupos ficavam meio grudados/confundidos visualmente.
        # (Assistente IA saiu daqui, agora mora junto de Alertas/Tema no
        # rodapé da sidebar — ver _build_sidebar.)
        pills_sep = QFrame()
        pills_sep.setObjectName("topbar_pills_sep")
        pills_sep.setFrameShape(QFrame.Shape.VLine)
        # Expanding (em vez de altura fixa) pra sempre preencher a altura
        # real do topbar, mesmo que ela mude no futuro.
        pills_sep.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        tb_h.addWidget(pills_sep)
        tb_h.addSpacing(4)

        # New demand
        self._new_btn = QPushButton("  Nova Demanda")
        self._new_btn.setObjectName("btn_primary")
        self._new_btn.setIcon(qta.icon("fa6s.plus", color="#FFFFFF"))
        self._new_btn.clicked.connect(self._open_new_demand)
        tb_h.addWidget(self._new_btn)

        # Mesma ideia da sombra da sidebar — separa o topbar da área de
        # conteúdo abaixo dele com mais clareza que só a borda de 2px.
        # Desloca pra baixo (positivo em y), que é o lado que precisa se
        # destacar (a divisa com o conteúdo principal).
        topbar_shadow = QGraphicsDropShadowEffect(topbar)
        topbar_shadow.setBlurRadius(16)
        topbar_shadow.setOffset(0, 3)
        topbar_shadow.setColor(QColor(0, 0, 0, 35))
        topbar.setGraphicsEffect(topbar_shadow)

        parent_layout.addWidget(topbar)

    # ── Dashboard View ────────────────────────────────────────────────────────

    def _build_dashboard_view(self):
        w = QScrollArea()
        w.setWidgetResizable(True)
        w.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        v = QVBoxLayout(container)
        v.setSpacing(14)
        v.setContentsMargins(0, 0, 0, 0)

        # Stats row
        self.stats_grid = QWidget()
        self.stats_layout = QHBoxLayout(self.stats_grid)
        self.stats_layout.setSpacing(16)
        self.stats_layout.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.stats_grid)

        # Charts row
        charts_row = QHBoxLayout()
        charts_row.setSpacing(16)

        # Policy "Minimum" (não o padrão "Preferred"): sem isso, quando a
        # janela é redimensionada pra ficar pequena, o QHBoxLayout comprime
        # esses cards abaixo do que o conteúdo (MiniBarChart) realmente
        # precisa em vez de deixar a página inteira (que já está num
        # QScrollArea) rolar — o resultado é texto cortado/sobreposto nos
        # cards com mais linhas ("Por Status", "Por Categoria").
        card_size_policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        self.chart_priority_frame = QFrame()
        self.chart_priority_frame.setObjectName("card")
        self.chart_priority_frame.setMinimumHeight(200)
        self.chart_priority_frame.setSizePolicy(card_size_policy)
        # Stretch igual (1) nos três — sem isso, o card "Por Categoria" (com
        # nomes de categoria livres/mais compridos que os labels fixos de
        # Status/Prioridade) tende a puxar mais largura pra si por ter um
        # sizeHint maior, empurrando o total da linha pra além do viewport.
        charts_row.addWidget(self.chart_priority_frame, 1)

        self.chart_status_frame = QFrame()
        self.chart_status_frame.setObjectName("card")
        self.chart_status_frame.setMinimumHeight(200)
        self.chart_status_frame.setSizePolicy(card_size_policy)
        charts_row.addWidget(self.chart_status_frame, 1)

        self.chart_category_frame = QFrame()
        self.chart_category_frame.setObjectName("card")
        self.chart_category_frame.setMinimumHeight(200)
        self.chart_category_frame.setSizePolicy(card_size_policy)
        charts_row.addWidget(self.chart_category_frame, 1)

        v.addLayout(charts_row)

        # Recent + KPIs
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(16)

        self.kpi_frame = QFrame()
        self.kpi_frame.setObjectName("card")
        # Faixa (não largura fixa) — em janelas apertadas/DPI mais alto ele
        # cede espaço pros outros dois em vez de segurar 260px sempre, que
        # empurrava "Demandas Recentes"/"Próximos Prazos" pra precisar de
        # scroll horizontal antes da hora.
        self.kpi_frame.setMinimumWidth(190)
        self.kpi_frame.setMaximumWidth(260)
        self.kpi_frame.setMinimumHeight(170)
        bottom_row.addWidget(self.kpi_frame)

        self.recent_frame = QFrame()
        self.recent_frame.setObjectName("card")
        self.recent_frame.setMinimumHeight(170)
        bottom_row.addWidget(self.recent_frame, 1)

        self.deadlines_frame = QFrame()
        self.deadlines_frame.setObjectName("card")
        self.deadlines_frame.setMinimumHeight(170)
        bottom_row.addWidget(self.deadlines_frame, 1)

        v.addLayout(bottom_row)
        v.addStretch()

        w.setWidget(container)
        return w

    def _refresh_dashboard(self):
        stats = self._uc.get_dashboard_stats()
        demands = self._uc.list_all()

        # Clear and rebuild stats
        while self.stats_layout.count():
            item = self.stats_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Atrasadas/Críticas só "acendem" a cor de alerta quando há de fato
        # algo a reportar — com valor 0, ficam neutras (cinza) em vez de
        # parecerem um problema que não existe.
        _neutral = "#64748B" if self._dark else "#94A3B8"
        for label, val, color, icon, on_click in [
            ("Em Aberto",     stats["open"],     "#60A5FA", "fa6s.clipboard-list",        self._filter_by_open),
            ("Atrasadas",     stats["overdue"],  "#F87171" if stats["overdue"]  > 0 else _neutral, "fa6s.triangle-exclamation", self._filter_by_overdue),
            ("Críticas",      stats["critical"], "#FB7185" if stats["critical"] > 0 else _neutral, "fa6s.circle-exclamation",   lambda: self._filter_by_priority(Priority.CRITICA)),
            ("Concluídas",    stats["done"],     "#34D399", "fa6s.circle-check",          lambda: self._filter_by_status(Status.CONCLUIDA)),
        ]:
            card = StatCard(label, str(val), color, icon, self._dark, clickable=True)
            card.clicked.connect(on_click)
            self.stats_layout.addWidget(card)

        # Charts
        def rebuild_chart(frame, data, title, on_click=None):
            layout = frame.layout()

            if layout is None:
                layout = QVBoxLayout(frame)
                layout.setContentsMargins(16, 12, 16, 12)

            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

            chart = MiniBarChart(data, title, self._dark)
            if on_click:
                chart.bar_clicked.connect(on_click)
            layout.addWidget(chart)

        priority_data = [
            {"label": p.label, "value": stats["by_priority"].get(p, 0), "color": p.color, "key": p}
            for p in Priority
        ]
        rebuild_chart(self.chart_priority_frame, priority_data, "Por Prioridade", on_click=self._filter_by_priority)

        status_data = [
            {"label": s.label, "value": stats["by_status"].get(s, 0), "color": s.color, "key": s}
            for s in Status
        ]
        rebuild_chart(self.chart_status_frame, status_data, "Por Status", on_click=self._filter_by_status)

        cat_data = sorted(
            [{"label": k, "value": v, "key": k} for k, v in stats["by_category"].items()],
            key=lambda x: -x["value"]
        )[:6]
        rebuild_chart(self.chart_category_frame, cat_data, "Por Categoria", on_click=self._filter_by_category)

        # KPIs — grade 2 colunas em vez de empilhado numa coluna só (que
        # sobrava bastante espaço vazio entre os itens num card estreito).
        kpi_l = self.kpi_frame.layout()

        if kpi_l is None:
            kpi_l = QGridLayout(self.kpi_frame)
            kpi_l.setContentsMargins(16, 12, 16, 12)
            kpi_l.setHorizontalSpacing(12)
            kpi_l.setVerticalSpacing(12)

        while kpi_l.count():
            item = kpi_l.takeAt(0)

            if item.widget():
                item.widget().deleteLater()

        total_h = stats["total_hours"]
        done_d  = [d for d in demands if d.status == Status.CONCLUIDA and d.estimated_hours > 0]
        eff_vals = [d.real_hours / d.estimated_hours * 100 for d in done_d]
        eff = f"{sum(eff_vals)/len(eff_vals):.0f}%" if eff_vals else "—"
        inactive = stats["inactive"]
        est_total = sum(d.estimated_hours for d in demands)
        done_all  = [d for d in demands if d.status == Status.CONCLUIDA]
        taxa = f"{len(done_all)/len(demands)*100:.0f}%" if demands else "—"

        kpi_items = [
            ("Total horas trabalhadas", f"{total_h:.0f}h",    "#60A5FA"),
            ("Horas estimadas total",   f"{est_total:.0f}h",  "#A78BFA"),
            ("Taxa de conclusão",       taxa,                  "#34D399"),
            ("Eficiência estimativa",   eff,                  "#FBBF24"),
            ("Demandas inativas",       str(inactive),        "#F87171" if inactive > 0 else "#34D399"),
        ]
        for i, (lbl, val, color) in enumerate(kpi_items):
            block = QWidget()
            block.setStyleSheet("background: transparent;")
            bl = QVBoxLayout(block)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(2)
            l = QLabel(lbl)
            l.setWordWrap(True)
            l.setStyleSheet(f"font-size: 11px; color: {'#94A3B8' if self._dark else '#64748B'}; font-weight: 500; background: transparent;")
            v_lbl = QLabel(val)
            v_lbl.setStyleSheet(f"font-size: 24px; font-weight: 700; color: {color}; background: transparent;")
            bl.addWidget(l)
            bl.addWidget(v_lbl)
            kpi_l.addWidget(block, i // 2, i % 2)
        kpi_l.setRowStretch((len(kpi_items) - 1) // 2 + 1, 1)

        # Recent
        rec_l = self.recent_frame.layout()

        if rec_l is None:
            rec_l = QVBoxLayout(self.recent_frame)
            rec_l.setContentsMargins(16, 12, 16, 10)
            rec_l.setSpacing(4)

        while rec_l.count():
            item = rec_l.takeAt(0)

            if item.widget():
                item.widget().deleteLater()

        hdr_row = QHBoxLayout()
        hdr = QLabel("Demandas Recentes")
        hdr.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {'#94A3B8' if self._dark else '#64748B'};")
        hdr_row.addWidget(hdr)
        hdr_row.addStretch()
        see_all_btn = QPushButton("Ver todas →")
        see_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        see_all_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none; padding: 0;
                color: {'#60A5FA' if self._dark else '#3B82F6'};
                font-size: 12px; font-weight: 600;
            }}
            QPushButton:hover {{ text-decoration: underline; }}
        """)
        see_all_btn.clicked.connect(lambda: self._show_view("demands"))
        hdr_row.addWidget(see_all_btn)
        rec_l.addLayout(hdr_row)

        recent_demands = sorted(demands, key=lambda d: d.last_activity, reverse=True)[:5]
        if not recent_demands:
            empty = QLabel("Nenhuma demanda recente.")
            empty.setStyleSheet(f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 12px;")
            rec_l.addWidget(empty)

        for d in recent_demands:
            item_frame = QFrame()
            item_frame.setObjectName("recent_item")
            item_frame.setCursor(Qt.CursorShape.PointingHandCursor)
            item_frame.setStyleSheet(
                "QFrame#recent_item { background: transparent; border-radius: 6px; }"
                f"QFrame#recent_item:hover {{ background: {'#1E293B' if self._dark else '#F8FAFC'}; }}"
            )
            item_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            row = QHBoxLayout(item_frame)
            row.setContentsMargins(4, 2, 4, 2)
            row.setSpacing(10)
            sb = status_badge(d.status)
            name = QLabel(d.title)
            name.setStyleSheet("font-size: 12px; background: transparent;")
            # Quebra de linha em vez de reticências: um QLabel de uma linha só
            # sem wrap tem minimumSizeHint == sizeHint (baseado no texto ATUAL)
            # — depois que a janela alarga o bastante pra mostrar o título
            # inteiro, esse mínimo "gruda" nesse valor largo e o card nunca
            # mais encolhe de volta abaixo dele, mesmo a janela ficando menor
            # depois. Com wrap, o mínimo passa a ser só a palavra mais larga,
            # então ele sempre pode encolher — e o título continua legível
            # (quebrado em vez de cortado).
            name.setWordWrap(True)
            name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            # Centralizado com a altura toda do texto (não colado em cima) —
            # importa principalmente quando o título quebra em 2 linhas.
            row.addWidget(sb, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(name, 1)
            item_frame.mouseDoubleClickEvent = lambda _, demand=d: self._open_demand_detail(demand)
            rec_l.addWidget(item_frame)
        rec_l.addStretch()

        # Próximos Prazos — faltava algo no dashboard sobre O QUE está
        # vencendo (só o número em "Atrasadas" não diz quais nem o que
        # vence em seguida); ordenado pelo prazo mais próximo, atrasadas
        # aparecem primeiro naturalmente.
        dl_l = self.deadlines_frame.layout()

        if dl_l is None:
            dl_l = QVBoxLayout(self.deadlines_frame)
            dl_l.setContentsMargins(16, 12, 16, 10)
            dl_l.setSpacing(4)

        while dl_l.count():
            item = dl_l.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        dl_hdr = QLabel("Próximos Prazos")
        dl_hdr.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {'#94A3B8' if self._dark else '#64748B'};")
        dl_l.addWidget(dl_hdr)

        today = date.today()
        upcoming = sorted(
            [d for d in demands if d.status not in (Status.CONCLUIDA, Status.CANCELADA)],
            key=lambda d: d.deadline
        )[:5]

        if not upcoming:
            empty = QLabel("Nenhum prazo pendente.")
            empty.setStyleSheet(f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 12px;")
            dl_l.addWidget(empty)

        for d in upcoming:
            delta = (d.deadline - today).days
            if delta < 0:
                chip_text, chip_bg, chip_fg = "Atrasada", "#FEE2E2", "#F87171"
            elif delta == 0:
                chip_text, chip_bg, chip_fg = "Hoje", "#FEF3C7", "#FBBF24"
            elif delta == 1:
                chip_text, chip_bg, chip_fg = "Amanhã", "#FEF3C7", "#FBBF24"
            else:
                chip_text = d.deadline.strftime("%d/%m")
                chip_bg, chip_fg = "#F3F4F6", ("#94A3B8" if self._dark else "#6B7280")

            item_frame = QFrame()
            item_frame.setObjectName("recent_item")
            item_frame.setCursor(Qt.CursorShape.PointingHandCursor)
            item_frame.setStyleSheet(
                "QFrame#recent_item { background: transparent; border-radius: 6px; }"
                f"QFrame#recent_item:hover {{ background: {'#1E293B' if self._dark else '#F8FAFC'}; }}"
            )
            item_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            row = QHBoxLayout(item_frame)
            row.setContentsMargins(4, 2, 4, 2)
            row.setSpacing(10)
            chip = BadgeLabel(chip_text, chip_bg, chip_fg)
            name = QLabel(d.title)
            name.setStyleSheet("font-size: 12px; background: transparent;")
            # Quebra de linha em vez de reticências — mesmo motivo do bloco
            # "Demandas Recentes" acima: um label de uma linha só sem wrap
            # nunca encolhe de volta abaixo do texto mais largo que já
            # mostrou.
            name.setWordWrap(True)
            name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            # Centralizado com a altura toda do texto (não colado em cima) —
            # importa principalmente quando o título quebra em 2 linhas.
            row.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(name, 1)
            item_frame.mouseDoubleClickEvent = lambda _, demand=d: self._open_demand_detail(demand)
            dl_l.addWidget(item_frame)
        dl_l.addStretch()

    # ── Links dos gráficos do dashboard para a lista de Demandas ───────────────

    def _filter_by_priority(self, priority: Priority):
        self._apply_demand_filter(priority=priority)

    def _filter_by_status(self, status: Status):
        self._apply_demand_filter(status=status)

    def _filter_by_category(self, category: str):
        self._apply_demand_filter(category=category)

    def _filter_by_open(self):
        """'Em Aberto' não é um Status único — é "tudo que não é Concluída
        nem Cancelada", que já é o filtro padrão da lista (ver
        _refresh_demands) quando nenhum status está selecionado."""
        self._apply_demand_filter()

    def _filter_by_overdue(self):
        self._apply_demand_filter(overdue_only=True)

    def _apply_demand_filter(self, status=None, priority=None, category=None, overdue_only=False):
        """Reseta os filtros da view Demandas e aplica apenas o filtro indicado
        (vindo de um clique nos gráficos/cards do dashboard), depois navega pra lá."""
        widgets = (self.filter_status, self.filter_priority, self.filter_category, self.search_input)
        for w in widgets:
            w.blockSignals(True)

        self.filter_status.setCurrentIndex(0)
        self.filter_priority.setCurrentIndex(0)
        self.filter_category.setCurrentIndex(0)
        self.search_input.clear()

        if status is not None:
            idx = self.filter_status.findData(status)
            if idx >= 0:
                self.filter_status.setCurrentIndex(idx)
        if priority is not None:
            idx = self.filter_priority.findData(priority)
            if idx >= 0:
                self.filter_priority.setCurrentIndex(idx)
        if category is not None:
            idx = self.filter_category.findData(category)
            if idx >= 0:
                self.filter_category.setCurrentIndex(idx)

        for w in widgets:
            w.blockSignals(False)

        self._quick_overdue_filter = overdue_only

        # _show_view() só reconstrói o conteúdo se a aba nunca foi
        # carregada ou está "suja" (ver _refresh_view) — como os widgets
        # acima tiveram os sinais bloqueados de propósito (pra não disparar
        # um _refresh_demands() por combo trocado, redundante), a aba
        # "demands" pode estar carregada e "limpa" mesmo com o filtro
        # tendo mudado de verdade — sem isso, a lista ficava mostrando o
        # filtro ANTERIOR até o usuário mexer em algum controle na mão.
        self._show_view("demands")
        self._refresh_demands(keep_quick_filter=True)

    # ── Demands View ───────────────────────────────────────────────────────────

    def _build_demands_view(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        # ── Filtros — ficam FORA do splitter, ocupam só o necessário ─────────
        # Colunas com título (mesmo estilo "label_section" usado no resto do
        # app: pequeno, maiúsculo, com letter-spacing) em vez de combos soltos
        # sem indicação nenhuma do que cada um filtra — e sem a margem padrão
        # (~9-11px) que um QHBoxLayout usa quando não se define nada, que
        # sobrava um respiro grande em volta da linha inteira sem motivo.
        filters = QHBoxLayout()
        filters.setContentsMargins(0, 0, 0, 4)
        filters.setSpacing(16)

        def _filter_column(title: str, widget) -> QVBoxLayout:
            col = QVBoxLayout()
            col.setSpacing(3)
            lbl = QLabel(title)
            lbl.setObjectName("label_section")
            col.addWidget(lbl)
            col.addWidget(widget)
            return col

        # Busca — primeira coluna da linha agora, com título "BUSCAR" igual
        # aos filtros (antes ficava isolada num canto à direita).
        self.search_input = QLineEdit()
        self.search_input.setObjectName("search_input")
        self.search_input.setPlaceholderText("🔍  Buscar demandas...")
        self.search_input.setFixedWidth(200)
        self.search_input.textChanged.connect(self._on_search)
        filters.addLayout(_filter_column("BUSCAR", self.search_input))

        # Grupo de organização (Status/Prioridade/Categoria/Ordenar) bem
        # juntos entre si (2px) — layout próprio só pra esse grupo, separado
        # do spacing "filters" usa pro resto (separador, Buscar).
        org_row = QHBoxLayout()
        org_row.setSpacing(2)

        # Mais estreitos ("quadrados", perto da largura de um ícone só) em
        # vez de compridos — o texto do item selecionado ainda aparece,
        # só elide (Qt corta com "...") se não couber.
        _COMBO_W = 92

        self.filter_status = QComboBox()
        self.filter_status.setFixedWidth(_COMBO_W)
        self.filter_status.addItem("Todos", "")
        for s in Status:
            self.filter_status.addItem(qta.icon(s.fa_icon, color=s.color), s.label, s)
        self.filter_status.currentIndexChanged.connect(self._refresh_demands)
        org_row.addLayout(_filter_column("STATUS", self.filter_status))

        self.filter_priority = QComboBox()
        self.filter_priority.setFixedWidth(_COMBO_W)
        self.filter_priority.addItem("Todas", "")
        for p in Priority:
            self.filter_priority.addItem(p.label, p)
        self.filter_priority.currentIndexChanged.connect(self._refresh_demands)
        org_row.addLayout(_filter_column("PRIORIDADE", self.filter_priority))

        self.filter_category = QComboBox()
        self.filter_category.setFixedWidth(_COMBO_W)
        self.filter_category.addItem("Todas", "")
        for c in CATEGORIES:
            self.filter_category.addItem(c, c)
        self.filter_category.currentIndexChanged.connect(self._refresh_demands)
        org_row.addLayout(_filter_column("CATEGORIA", self.filter_category))

        filters.addLayout(org_row)

        # Separador — marca visualmente onde termina o grupo de organização
        # (Status/Prioridade/Categoria) e começa o Ordenar, que fica fora
        # desse grupo apertado de 2px, com o respiro normal do resto da linha.
        org_sep = QFrame()
        org_sep.setFrameShape(QFrame.Shape.VLine)
        org_sep.setStyleSheet(f"color: {'#334155' if self._dark else '#E2E8F0'};")
        filters.addWidget(org_sep)

        # Ordenar — a lista antes só tinha UMA ordem fixa (atrasada > prioridade
        # > prazo > atividade); "Padrão" mantém exatamente esse comportamento,
        # as outras opções são pra quando o usuário quer escanear por um
        # critério específico.
        self.sort_combo = QComboBox()
        self.sort_combo.setFixedWidth(_COMBO_W)
        for label, key in [
            ("Padrão",          "default"),
            ("Prazo",           "deadline"),
            ("Prioridade",      "priority"),
            ("Atividade recente", "activity"),
            ("Título (A-Z)",    "title"),
        ]:
            self.sort_combo.addItem(label, key)
        self.sort_combo.currentIndexChanged.connect(self._refresh_demands)
        filters.addLayout(_filter_column("ORDENAR", self.sort_combo))

        filters.addStretch()

        # Sobra no final da linha: "Limpar filtros" (só quando algum filtro/
        # busca está ativo) + a contagem de demandas.
        self.clear_filters_btn = QPushButton("✕  Limpar filtros")
        self.clear_filters_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_filters_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none; padding: 0;
                color: {'#60A5FA' if self._dark else '#3B82F6'};
                font-size: 12px; font-weight: 600;
            }}
            QPushButton:hover {{ text-decoration: underline; }}
        """)
        self.clear_filters_btn.clicked.connect(self._clear_demand_filters)
        self.clear_filters_btn.hide()
        filters.addWidget(self.clear_filters_btn, 0, Qt.AlignmentFlag.AlignBottom)

        self.demand_count_lbl = QLabel("")
        self.demand_count_lbl.setStyleSheet(
            f"color: {'#94A3B8' if self._dark else '#9CA3AF'}; font-size: 12px;"
        )
        filters.addWidget(self.demand_count_lbl, 0, Qt.AlignmentFlag.AlignBottom)

        # Linha de filtros tem altura fixa (só o necessário)
        filters_widget = QWidget()
        filters_widget.setLayout(filters)
        filters_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed      # <- não expande verticalmente
        )
        v.addWidget(filters_widget)

        # ── Splitter — ocupa o resto do espaço ───────────────────────────────
        self.demands_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.demands_splitter.setChildrenCollapsible(False)

        # Lista de demandas
        self.demands_scroll = QScrollArea()
        self.demands_scroll.setWidgetResizable(True)
        self.demands_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.demands_scroll.viewport().installEventFilter(self)
        self.demands_container = QWidget()
        self.demands_list_layout = QVBoxLayout(self.demands_container)
        self.demands_list_layout.setContentsMargins(0, 0, 6, 0)
        self.demands_list_layout.setSpacing(0)
        self.demands_list_layout.addStretch()
        self.demands_scroll.setWidget(self.demands_container)
        self.demands_splitter.addWidget(self.demands_scroll)

        # "Aparecer suave" a cada filtro/busca — ver _refresh_demands /
        # _animate_demands_fade_in. Testei colocar um QGraphicsOpacityEffect
        # direto no demands_container (o widget rolável, com os cards de
        # verdade como filhos) de duas formas diferentes, e as DUAS
        # corromperam a pintura do Qt de um jeito real e reproduzível — a
        # lista ficava em branco pra sempre (contagem certa, widgets
        # existindo de verdade, só não pintavam), mesmo evitando animar
        # enquanto escondido e mesmo com debounce evitando repetir a
        # animação rápido demais. Comum aos dois: um QGraphicsEffect
        # anexado a um widget DENTRO de um QScrollArea cujos filhos são
        # destruídos/recriados com frequência (cada tecla digitada na
        # busca reconstrói a lista inteira).
        #
        # Em vez de mexer em QUALQUER efeito nos cards de verdade, uso um
        # retângulo sólido simples (sem filho nenhum, nunca destruído,
        # nunca dentro da área rolável) sobreposto na área da lista, que
        # começa cobrindo tudo e vai ficando transparente — visualmente é
        # a mesma sensação de "a lista aparecendo suave", mas o efeito de
        # opacidade fica só nesse retângulo simples, isolado de toda a
        # complexidade (e da fragilidade) dos cards de verdade.
        self._demands_fade_overlay = QWidget(self.demands_scroll.viewport())
        self._demands_fade_overlay.hide()
        self._demands_fade_overlay_effect = QGraphicsOpacityEffect(self._demands_fade_overlay)
        self._demands_fade_overlay_effect.setOpacity(0.0)
        self._demands_fade_overlay.setGraphicsEffect(self._demands_fade_overlay_effect)
        self._demands_fade_anim = None
        # Debounced: uma busca com digitação rápida chama isso a cada
        # tecla — só a última de uma rajada de chamadas rápidas
        # efetivamente dispara o fade, depois que elas realmente pararem
        # por um tempinho (senão a lista "pisca" a cada caractere).
        self._demands_fade_debounce = QTimer(self)
        self._demands_fade_debounce.setSingleShot(True)
        self._demands_fade_debounce.setInterval(150)
        self._demands_fade_debounce.timeout.connect(self._start_demands_fade_animation)

        # Preview panel
        self._preview_panel = DemandPreviewPanel(self._dark, parent=self)
        self._preview_panel.open_requested.connect(self._open_demand_detail)
        self._preview_panel.demand_updated.connect(lambda d: (self._refresh_view(), self._mark_data_changed()))
        self._preview_panel.setVisible(False)
        self.demands_splitter.addWidget(self._preview_panel)

        # Lista ocupa quase tudo; preview tem largura inicial fixa de 320px
        self.demands_splitter.setSizes([99999, 320])
        self.demands_splitter.setStretchFactor(0, 1)
        self.demands_splitter.setStretchFactor(1, 0)  # preview não cresce sozinho

        v.addWidget(self.demands_splitter, 1)  # stretch=1 → ocupa o resto
        self._restore_demand_filters()
        return w
    
    def eventFilter(self, obj, event):
        if obj is self.content_area and event.type() == QEvent.Type.Resize:
            old = event.oldSize()
            new = event.size()
            if old.isValid() and old.width() > 0 and old.height() > 0:
                rw = new.width()  / old.width()
                rh = new.height() / old.height()
                for frame in list(self._detail_windows.values()):
                    try:
                        if frame._maximized:
                            frame.setGeometry(0, 0, new.width(), new.height())
                        else:
                            g = frame.geometry()
                            frame.setGeometry(
                                round(g.x() * rw),
                                round(g.y() * rh),
                                max(520, round(g.width()  * rw)),
                                max(400, round(g.height() * rh)),
                            )
                    except RuntimeError:
                        pass

        if (
            obj == self.demands_scroll.viewport()
            and event.type() == QEvent.Type.MouseButtonPress
        ):
            child = self.demands_scroll.childAt(event.pos())
            if child is None:
                self._hide_preview()

        pill_demand_id = obj.property("pill_demand_id")
        if pill_demand_id is not None and self._handle_pill_drag_event(obj, int(pill_demand_id), event):
            return True

        return super().eventFilter(obj, event)

    # ── Arrastar pílula pra reordenar, com animação ─────────────────────────
    # Ideia: no início do arraste, TODAS as pílulas saem do QHBoxLayout (viram
    # widgets "soltos", só posicionados manualmente por .move()) — assim dá
    # pra mover a pílula arrastada grudada no cursor E animar as outras
    # deslizando pro novo lugar ao mesmo tempo, sem o layout brigando pra
    # colocar tudo de volta no lugar antigo a cada frame. No fim (soltar o
    # mouse), tudo volta pro layout normal, já na ordem nova.

    _PILL_DRAG_THRESHOLD = 8   # px — abaixo disso ainda conta como clique, não arraste
    _PILL_SLIDE_MS = 150       # duração da animação de deslizar/encaixar

    def _handle_pill_drag_event(self, btn, demand_id: int, event) -> bool:
        """True = evento consumido aqui (o QPushButton não processa). False =
        deixa passar pro botão tratar normalmente (clique de restaurar)."""
        et = event.type()

        if et == QEvent.Type.MouseButtonPress:
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            self._pill_drag_id    = demand_id
            self._pill_drag_start = event.globalPosition().toPoint()
            self._pill_dragging   = False
            return False  # deixa o QPushButton "armar" o clique normalmente

        if et == QEvent.Type.MouseMove:
            if self._pill_drag_id != demand_id or self._pill_drag_start is None:
                return False
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                return False
            gp = event.globalPosition().toPoint()
            if not self._pill_dragging:
                if (gp - self._pill_drag_start).manhattanLength() < self._PILL_DRAG_THRESHOLD:
                    return False
                self._pill_dragging = True
                btn.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._start_pill_drag(demand_id)
            self._update_pill_drag(demand_id, gp)
            return True  # consome — sem isso o botão entra num estado visual estranho durante o arraste

        if et == QEvent.Type.MouseButtonRelease:
            if self._pill_drag_id != demand_id:
                return False
            was_dragging = self._pill_dragging
            self._pill_drag_id    = None
            self._pill_drag_start = None
            self._pill_dragging   = False
            btn.unsetCursor()
            if was_dragging:
                self._finish_pill_drag(demand_id)
                # Foi arraste de verdade: consome, pra não virar "clique" e
                # abrir a demanda sem querer só por ter soltado o mouse.
                return True
            return False

        return False

    def _pill_slot_positions(self, order_ids: list[int]) -> dict[int, int]:
        """X (local, dentro do container de pílulas) de cada uma se
        estivessem lado a lado nessa ordem — respeita a largura real de cada
        pílula (não são todas do mesmo tamanho) e o espaçamento do layout."""
        spacing = self._demand_pills_layout.spacing()
        x = 0
        result = {}
        for did in order_ids:
            result[did] = x
            wrap = self._demand_pills.get(did)
            x += (wrap.width() if wrap else 0) + spacing
        return result

    def _start_pill_drag(self, demand_id: int):
        layout = self._demand_pills_layout
        container = layout.parentWidget()
        wrap = self._demand_pills.get(demand_id)
        if container is None or wrap is None:
            return

        order_ids = []
        for i in range(layout.count()):
            w = layout.itemAt(i).widget()
            if w is not None:
                try:
                    order_ids.append(int(w.objectName().split("_")[1]))
                except (IndexError, ValueError):
                    pass

        # Congela o tamanho do container enquanto os itens saem do layout —
        # senão ele "encolhe" (sizeHint some com os itens) e o resto da barra
        # de título se mexe durante o arraste.
        self._pill_container_frozen_size = container.size()
        container.setFixedSize(self._pill_container_frozen_size)

        self._pill_drag_offset_x = wrap.mapFromGlobal(self._pill_drag_start).x()

        for did in order_ids:
            w = self._demand_pills.get(did)
            if w is not None:
                layout.removeWidget(w)  # só desliga do layout — continua visível, no mesmo lugar

        wrap.raise_()
        self._pill_siblings_order = [did for did in order_ids if did != demand_id]
        # Posição real ATUAL de cada vizinha — não "coladas a partir do
        # zero": se a arrastada não era a primeira pílula, as que vinham
        # antes dela continuam exatamente onde estavam, e tratar todo mundo
        # como se começasse em x=0 desalinhava a referência usada pra saber
        # onde o cursor está (visto na prática: arrastar a 1ª pílula pro
        # meio da fileira fazia ela parar no fim, errado).
        self._pill_sibling_x = {
            did: self._demand_pills[did].x()
            for did in self._pill_siblings_order
            if did in self._demand_pills
        }
        self._pill_last_gap_index = None

    def _update_pill_drag(self, demand_id: int, global_pos):
        wrap = self._demand_pills.get(demand_id)
        layout = self._demand_pills_layout
        container = layout.parentWidget()
        if wrap is None or container is None:
            return

        raw_x = container.mapFromGlobal(global_pos).x() - self._pill_drag_offset_x
        visual_x = max(0, min(raw_x, max(0, container.width() - wrap.width())))
        wrap.move(visual_x, wrap.y())  # a pílula arrastada segue o cursor direto, sem animação

        siblings = self._pill_siblings_order
        # drag_center usa raw_x (SEM o clamp visual) — se usasse visual_x,
        # uma pílula mais larga que a primeira da lista jamais conseguiria
        # "ganhar" a posição 0: seu centro mínimo possível (preso em x=0)
        # já seria maior que o centro da vizinha mais estreita, então
        # arrastar até a borda nunca bastava. Sem o clamp aqui, arrastar o
        # cursor além da borda (comportamento normal — o mouse pode sair da
        # área visível da barra de pílulas) continua contando corretamente.
        drag_center = raw_x + wrap.width() / 2
        gap_index = len(siblings)
        for i, did in enumerate(siblings):
            sib = self._demand_pills.get(did)
            if sib is None:
                continue
            # self._pill_sibling_x (posição "oficial" atual — ver
            # _start_pill_drag/abaixo), NÃO uma posição recalculada "coladas
            # a partir do zero": se a arrastada não era a primeira pílula, as
            # vizinhas antes dela têm posição real bem diferente de "começar
            # em x=0", e comparar contra a posição errada mandava a pílula
            # pro lugar errado ao soltar (testado com 4 pílulas).
            sib_x = self._pill_sibling_x.get(did, sib.x())
            # <=, não < : se a pílula arrastada tem largura parecida com a
            # de um vizinho e o centro empata exatamente (ex.: arrastada até
            # a borda esquerda, mesma largura do primeiro item), precisa
            # contar como "já passou" — com < estrito ela ficava presa uma
            # posição atrás de onde devia.
            if drag_center <= sib_x + sib.width() / 2:
                gap_index = i
                break

        if gap_index == self._pill_last_gap_index:
            return
        self._pill_last_gap_index = gap_index

        virtual_order = siblings[:gap_index] + [demand_id] + siblings[gap_index:]
        targets = self._pill_slot_positions(virtual_order)
        for did in siblings:
            self._pill_sibling_x[did] = targets[did]  # posição "oficial" nova, mesmo antes da animação terminar
            self._animate_pill_to(did, targets[did])

    def _make_pill_animation(self, demand_id: int, widget, end_x: int) -> QPropertyAnimation:
        """Cria a animação e a guarda em _pill_slide_anims — SEM
        DeleteWhenStopped: o Qt destruiria o objeto C++ sozinho assim que ela
        terminasse naturalmente, mas a referência Python continuaria no
        dicionário até a próxima troca de alvo, e um .stop() nela nesse meio
        tempo bateria num objeto já deletado — dentro de um event filter,
        isso derruba o processo direto, sem exceção Python pra capturar
        (visto na prática). A referência aqui é só Python-gerenciada: o
        `finished` abaixo tira do dicionário quando termina sozinha."""
        old = self._pill_slide_anims.pop(demand_id, None)
        if old is not None:
            old.stop()
        anim = QPropertyAnimation(widget, b"pos")
        anim.setDuration(self._PILL_SLIDE_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(widget.pos())
        anim.setEndValue(QPoint(end_x, widget.y()))
        anim.finished.connect(
            lambda did=demand_id, a=anim: (
                self._pill_slide_anims.pop(did, None)
                if self._pill_slide_anims.get(did) is a else None
            )
        )
        self._pill_slide_anims[demand_id] = anim
        return anim

    def _animate_pill_to(self, demand_id: int, target_x: int):
        widget = self._demand_pills.get(demand_id)
        if widget is None or widget.x() == target_x:
            return
        anim = self._make_pill_animation(demand_id, widget, target_x)
        anim.start()

    def _finish_pill_drag(self, demand_id: int):
        layout = self._demand_pills_layout
        container = layout.parentWidget()
        wrap = self._demand_pills.get(demand_id)
        siblings = self._pill_siblings_order
        gap_index = self._pill_last_gap_index if self._pill_last_gap_index is not None else len(siblings)
        final_order = siblings[:gap_index] + [demand_id] + siblings[gap_index:]
        targets = self._pill_slot_positions(final_order)

        # As outras pílulas já devem estar quase no lugar (animação do
        # último _update_pill_drag) — corta pro valor final direto, sem
        # esperar, só a arrastada ganha uma animação de "encaixar" (ela
        # estava seguindo o cursor solta, não animada).
        for did in siblings:
            w = self._demand_pills.get(did)
            if w is None:
                continue
            anim = self._pill_slide_anims.pop(did, None)
            if anim is not None:
                anim.stop()
            w.move(targets[did], w.y())

        def _return_to_layout():
            for did in final_order:
                w = self._demand_pills.get(did)
                if w is not None:
                    layout.addWidget(w)
            if container is not None:
                container.setMinimumSize(0, 0)
                container.setMaximumSize(16777215, 16777215)
            self._pill_container_frozen_size = None
            self._pill_siblings_order = []
            self._pill_sibling_x = {}
            self._pill_last_gap_index = None

        if wrap is not None:
            anim = self._make_pill_animation(demand_id, wrap, targets[demand_id])
            anim.finished.connect(_return_to_layout)
            anim.start()
        else:
            _return_to_layout()

    def _refresh_demands(self, keep_quick_filter: bool = False):
        # O quick-filter "Atrasadas" (ver _filter_by_overdue) só deve
        # sobreviver à chamada que ELE MESMO disparou — qualquer troca de
        # verdade num filtro/busca/ordenação pelo usuário (todas essas
        # conectadas direto a este método) precisa derrubá-lo, senão ele
        # fica "grudado" escondido mesmo depois do usuário mudar de ideia.
        if not keep_quick_filter:
            self._quick_overdue_filter = False

        # Collect filters
        status_data   = self.filter_status.currentData()
        priority_data = self.filter_priority.currentData()
        category_data = self.filter_category.currentData()
        #resp_text     = self.filter_resp.text().strip()
        #free_text = self.filter_text.text().strip()
        search_text   = self.search_input.text().strip()

        demands = self._uc.search(
            query       = search_text,
            status      = status_data if isinstance(status_data, Status) else None,
            priority    = priority_data if isinstance(priority_data, Priority) else None,
            category    = category_data if category_data else "",
            #responsible = resp_text,
        )

        # Concluídas (vivem na Base de Conhecimento) e Canceladas não aparecem
        # aqui por padrão — só mostram se o filtro de status for selecionado
        # explicitamente pra uma delas.
        if not isinstance(status_data, Status):
            demands = [d for d in demands if d.status not in (Status.CONCLUIDA, Status.CANCELADA)]

        if self._quick_overdue_filter:
            demands = [d for d in demands if d.is_overdue]

        sort_key = self.sort_combo.currentData() or "default"
        sort_funcs = {
            "default":  lambda d: (not d.is_overdue, -d.priority.weight, d.deadline, d.last_activity),
            "deadline": lambda d: d.deadline,
            "priority": lambda d: -d.priority.weight,
            "activity": lambda d: d.last_activity,
            "title":    lambda d: d.title.casefold(),
        }
        # "Atividade recente" é a única ordem que faz mais sentido decrescente
        # (mais recente primeiro) — as outras (prazo, prioridade, título) são
        # naturalmente crescentes.
        demands = sorted(demands, key=sort_funcs.get(sort_key, sort_funcs["default"]),
                          reverse=(sort_key == "activity"))

        has_filters = bool(search_text) or isinstance(status_data, Status) or \
            isinstance(priority_data, Priority) or bool(category_data) or self._quick_overdue_filter
        self.clear_filters_btn.setVisible(has_filters)

        # Clear
        while self.demands_list_layout.count():
            item = self.demands_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.demand_count_lbl.setText(f"{len(demands)} demanda{'s' if len(demands) != 1 else ''}")

        if not demands:
            self.demands_list_layout.addWidget(
                self._build_demands_empty_state(has_filters)
            )
        else:
            self._demand_card_wrappers = {}
            for d in demands:
                item = DemandListItem(d, self._dark, search_query=search_text)
                item.selected.connect(self._on_demand_card_selected)
                item.double_clicked.connect(self._open_demand_detail)
                wrap = CardLiftWrapper(item)
                wrap.set_active(d.id == self._selected_demand_id)
                self.demands_list_layout.addWidget(wrap)
                self._demand_card_wrappers[d.id] = wrap

        self.demands_list_layout.addStretch()
        self._save_demand_filters()
        self._animate_demands_fade_in()

    def _animate_demands_fade_in(self):
        """Chamado toda vez que a lista de demandas é reconstruída (filtro,
        busca, criar/editar/excluir demanda) — a reconstrução do CONTEÚDO em
        si continua instantânea. Cobre a lista JÁ NESSA HORA, de forma
        síncrona, com o retângulo sólido opaco — o usuário nunca chega a
        ver o conteúdo novo "pipocar" antes de ser coberto, porque a
        cobertura acontece no mesmo instante da troca de conteúdo, não
        depois. Só o momento de REVELAR (a animação em si, ver
        _start_demands_fade_animation) é debounced: só começa a desaparecer
        depois que essa função para de ser chamada por 150ms — uma busca
        com digitação rápida mantém a cobertura firme, sem tentar revelar
        e recobrir a cada tecla, só quando o usuário realmente parar."""
        old = self._demands_fade_anim
        if old is not None:
            old.stop()
            self._demands_fade_anim = None

        if self._current_view != "demands":
            self._demands_fade_debounce.stop()
            self._demands_fade_overlay.hide()
            return

        # Cobre a área da lista com um retângulo sólido (cor de fundo da
        # página), opaco, JÁ NESSA HORA — antes de devolver o controle pro
        # loop de eventos, então o Qt nunca chega a pintar um quadro com o
        # conteúdo novo exposto antes da cobertura.
        overlay = self._demands_fade_overlay
        vp = self.demands_scroll.viewport()
        overlay.setGeometry(0, 0, vp.width(), vp.height())
        overlay.setStyleSheet(
            f"background-color: {'#0F172A' if self._dark else '#F8FAFC'}; border: none;"
        )
        self._demands_fade_overlay_effect.setOpacity(1.0)
        overlay.show()
        overlay.raise_()

        self._demands_fade_debounce.start()   # reinicia a contagem a cada chamada

    def _start_demands_fade_animation(self):
        # Só dispara depois de 150ms sem nenhuma chamada nova a
        # _animate_demands_fade_in — se a aba mudou nesse meio tempo, não
        # anima nada numa área que pode estar escondida agora.
        if self._current_view != "demands":
            return

        overlay = self._demands_fade_overlay
        anim = QPropertyAnimation(self._demands_fade_overlay_effect, b"opacity", self)
        anim.setDuration(280)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.finished.connect(overlay.hide)
        self._demands_fade_anim = anim
        anim.start()

    def _build_demands_empty_state(self, has_filters: bool) -> QWidget:
        """Estado vazio da lista de demandas — em vez de só um texto cinza
        centralizado, mostra um ícone + título + subtítulo e uma ação
        direta: 'Limpar filtros' quando o vazio é resultado de uma
        busca/filtro sem resultado, ou 'Nova Demanda' quando não há
        nenhuma demanda cadastrada ainda."""
        muted = '#64748B' if self._dark else '#94A3B8'
        wrap = QWidget()
        v = QVBoxLayout(wrap)
        v.setContentsMargins(40, 70, 40, 70)
        v.setSpacing(6)
        v.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon_lbl = QLabel()
        icon_name = "fa6s.magnifying-glass" if has_filters else "fa6s.inbox"
        icon_lbl.setPixmap(qta.icon(icon_name, color=muted).pixmap(40, 40))
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(icon_lbl)

        title = QLabel("Nenhuma demanda encontrada" if has_filters else "Nenhuma demanda cadastrada")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(f"color: {'#E2E8F0' if self._dark else '#334155'}; font-size: 15px; font-weight: 600; background: transparent;")
        v.addWidget(title)

        subtitle = QLabel(
            "Tente ajustar a busca ou os filtros aplicados." if has_filters
            else "Comece criando a primeira demanda."
        )
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet(f"color: {muted}; font-size: 12px; background: transparent;")
        v.addWidget(subtitle)

        v.addSpacing(10)
        btn = QPushButton("  Limpar filtros" if has_filters else "  Nova Demanda")
        btn.setIcon(qta.icon("fa6s.xmark" if has_filters else "fa6s.plus", color="white"))
        btn.setObjectName("btn_primary")
        btn.setAutoDefault(False)
        btn.setFixedWidth(160)
        if has_filters:
            btn.clicked.connect(self._clear_demand_filters)
        else:
            btn.clicked.connect(self._open_new_demand)
        v.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)

        return wrap

    def _clear_demand_filters(self):
        self.search_input.clear()
        self.filter_status.setCurrentIndex(0)
        self.filter_priority.setCurrentIndex(0)
        self.filter_category.setCurrentIndex(0)

    def _save_demand_filters(self):
        s = QSettings("DemandFlow", "DemandFlow")
        st = self.filter_status.currentData()
        pr = self.filter_priority.currentData()
        cat = self.filter_category.currentData()
        s.setValue("filters/status",   st.value if isinstance(st, Status) else "")
        s.setValue("filters/priority", pr.value if isinstance(pr, Priority) else "")
        s.setValue("filters/category", cat if isinstance(cat, str) else "")
        s.setValue("filters/search",   self.search_input.text())
        s.setValue("filters/sort",     self.sort_combo.currentData() or "default")

    def _restore_demand_filters(self):
        s = QSettings("DemandFlow", "DemandFlow")
        for widget in (self.filter_status, self.filter_priority,
                       self.filter_category, self.search_input, self.sort_combo):
            widget.blockSignals(True)
        try:
            sort_val = s.value("filters/sort", "default")
            idx = self.sort_combo.findData(sort_val)
            if idx >= 0:
                self.sort_combo.setCurrentIndex(idx)

            st_val = s.value("filters/status", "")
            if st_val:
                try:
                    idx = self.filter_status.findData(Status(st_val))
                    if idx >= 0:
                        self.filter_status.setCurrentIndex(idx)
                except ValueError:
                    pass

            pr_val = s.value("filters/priority", "")
            if pr_val:
                try:
                    idx = self.filter_priority.findData(Priority(pr_val))
                    if idx >= 0:
                        self.filter_priority.setCurrentIndex(idx)
                except ValueError:
                    pass

            cat_val = s.value("filters/category", "")
            if cat_val:
                idx = self.filter_category.findData(cat_val)
                if idx >= 0:
                    self.filter_category.setCurrentIndex(idx)

            self.search_input.setText(s.value("filters/search", ""))
        finally:
            for widget in (self.filter_status, self.filter_priority,
                           self.filter_category, self.search_input, self.sort_combo):
                widget.blockSignals(False)

    def _on_demand_card_selected(self, demand):
        """Wrapper fino em torno de _on_demand_selected: além de abrir o
        preview, 'sela' o card clicado na posição elevada (igual à barra
        lateral) e solta o anterior. Guarda o id selecionado à parte
        (self._selected_demand_id) pra reaplicar depois de cada
        reconstrução da lista (busca/filtro recria todos os widgets)."""
        old_id = self._selected_demand_id
        self._selected_demand_id = demand.id
        if old_id is not None and old_id != demand.id:
            old_wrap = self._demand_card_wrappers.get(old_id)
            if old_wrap is not None:
                try:
                    old_wrap.set_active(False)
                except RuntimeError:
                    pass
        new_wrap = self._demand_card_wrappers.get(demand.id)
        if new_wrap is not None:
            new_wrap.set_active(True)
        self._on_demand_selected(demand)

    def _on_demand_selected(self, demand):
        full = self._uc.get(demand.id)
        if not full:
            return

        # isVisible() sozinho não basta pra decidir "já está aberto, só
        # troca o conteúdo": ele já fica True assim que a animação de
        # ABRIR começa, mas também continua True durante boa parte da
        # animação de FECHAR (só vira False no fim dela) — clicar rápido
        # numa demanda enquanto o preview anterior ainda está fechando
        # cairia nesse caminho "rápido" sem redirecionar a animação, e o
        # painel acabava preso fechado. Confere também a largura atual:
        # só é "aberto de verdade" se já estiver perto da largura final.
        cur_width = self.demands_splitter.sizes()[1] if self._preview_panel.isVisible() else 0
        if self._preview_panel.isVisible() and cur_width >= 300:
            # Trocar de demanda com o painel já aberto também dispara a
            # parte pesada de set_demand() (montar a árvore de arquivos —
            # mexe em disco). Sem mostrar a página de carregando aqui, o
            # conteúdo trocava na hora (título/badges) mas os arquivos só
            # apareciam um instante depois "pipocando" por cima — mesmo
            # padrão de página de carregando já usado na abertura inicial
            # do painel, só que sem a animação de largura (já está aberto).
            self._preview_panel.show_loading()

            def _on_switch_content_ready():
                try:
                    self._preview_panel.content_ready.disconnect(_on_switch_content_ready)
                except TypeError:
                    pass
                self._preview_panel.show_content()

            self._preview_panel.content_ready.connect(_on_switch_content_ready)
            self._preview_panel.set_demand(full, self._fs, self._uc)
            return

        # Começa com 0 de largura e deixa a animação "abrir" — sem isso o
        # setSizes([..., 340]) direto faz o painel aparecer com o tamanho
        # final de uma vez, sem efeito nenhum de deslizar.
        #
        # O painel tem um minimumWidth (260px) pra impedir que o usuário o
        # arraste menor que isso depois de aberto, e o splitter tem
        # setChildrenCollapsible(False) (pra não deixar arrastar o painel
        # da LISTA até sumir) — mas as duas coisas juntas também impedem o
        # painel de PREVIEW de começar a animação em 0: assim que ele fica
        # visível, o QSplitter já trava a largura dele em 260px (o maior
        # entre o mínimo explícito e o mínimo do conteúdo interno), ANTES
        # da animação sequer começar — confirmado na prática (sizes()
        # ficava [x, 260] ou [x, 144] logo depois do setVisible(True), não
        # [x, 0]). É exatamente o "já aparece com um tamanho e só depois
        # cresce". Relaxa as duas restrições durante a abertura e restaura
        # depois que a animação termina (já na largura final, 340 > 260,
        # então o mínimo real nunca fica violado de verdade nesse ponto).
        self._preview_panel.setMinimumWidth(0)
        self.demands_splitter.setChildrenCollapsible(True)
        self._preview_panel.show_loading()

        # Só reseta pra 0 e mostra o painel se ele ainda estiver de fato
        # fechado — se já tiver alguma largura (interrompendo uma animação
        # de abrir OU fechar em andamento), continua dali, sem "pular pra
        # trás" visualmente antes de seguir pra 340.
        # Mostra a página de "carregando" (ícone girando) ANTES de começar
        # a animação, e só troca pro conteúdo de verdade quando as DUAS
        # coisas terminarem: a animação de largura E a montagem do conteúdo
        # (content_ready — inclusive a parte pesada, a árvore de arquivos).
        # Sem isso, o conteúdo real ficava sendo "revelado" aos poucos
        # conforme o painel abria, em vez de aparecer já pronto de uma vez.
        if not self._preview_panel.isVisible():
            total = self.demands_splitter.width()
            self.demands_splitter.setSizes([total, 0])
            self._preview_panel.setVisible(True)

        state = {"anim_done": False, "content_done": False}

        def _maybe_reveal():
            if state["anim_done"] and state["content_done"]:
                self._preview_panel.show_content()

        def _on_anim_finished():
            self._preview_panel.setMinimumWidth(260)
            self.demands_splitter.setChildrenCollapsible(False)
            state["anim_done"] = True
            _maybe_reveal()

        def _on_content_ready():
            try:
                self._preview_panel.content_ready.disconnect(_on_content_ready)
            except TypeError:
                pass
            state["content_done"] = True
            _maybe_reveal()

        self._preview_panel.content_ready.connect(_on_content_ready)
        animate_splitter_panel(self.demands_splitter, 1, 340, on_finished=_on_anim_finished)
        self._preview_panel.set_demand(full, self._fs, self._uc)

    def _hide_preview(self):
        if not self._preview_panel.isVisible():
            return

        # Mesmo motivo do _on_demand_selected: sem relaxar essas duas
        # restrições aqui, o painel nunca conseguiria encolher visualmente
        # abaixo do mínimo (o QSplitter barra), então o fechamento pararia
        # de "verdade" ali e só sumiria de golpe no final via
        # setVisible(False).
        self._preview_panel.setMinimumWidth(0)
        self.demands_splitter.setChildrenCollapsible(True)

        def _finish():
            self._preview_panel.setVisible(False)
            self._preview_panel.setMinimumWidth(260)
            self.demands_splitter.setChildrenCollapsible(False)
            self._preview_panel.setMinimumWidth(260)

        animate_splitter_panel(self.demands_splitter, 1, 0, on_finished=_finish)

    # ── Kanban View ────────────────────────────────────────────────────────────

    def _build_kanban_view(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)

        self.kanban_scroll = QScrollArea()
        self.kanban_scroll.setWidgetResizable(True)
        self.kanban_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.kanban_container = QWidget()
        self.kanban_layout = QHBoxLayout(self.kanban_container)
        self.kanban_layout.setSpacing(16)
        self.kanban_layout.setContentsMargins(0, 0, 0, 16)

        self.kanban_scroll.setWidget(self.kanban_container)
        v.addWidget(self.kanban_scroll)
        return w

    def _refresh_kanban(self):
        while self.kanban_layout.count():
            item = self.kanban_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        demands = self._uc.list_all()

        for status in Status:
            col_demands = [d for d in demands if d.status == status]

            col_frame = QFrame()
            col_frame.setMinimumWidth(240)
            col_frame.setMaximumWidth(300)
            col_frame.setObjectName("kanban_column")
            col_frame.setStyleSheet(self._kanban_column_border(False))
            col_v = QVBoxLayout(col_frame)
            col_v.setContentsMargins(10, 10, 10, 10)
            col_v.setSpacing(8)

            # Column header
            hdr = QHBoxLayout()
            icon_lbl = QLabel()
            icon_lbl.setPixmap(qta.icon(status.fa_icon, color=status.color).pixmap(16, 16))
            name_lbl = QLabel(status.label)
            name_lbl.setStyleSheet("font-weight: 600; font-size: 13px;")
            count_lbl = QLabel(str(len(col_demands)))
            count_lbl.setStyleSheet(f"""
                background: {'#334155' if self._dark else '#E2E8F0'};
                border-radius: 10px; padding: 1px 8px; font-size: 11px;
            """)
            hdr.addWidget(icon_lbl)
            hdr.addWidget(name_lbl)
            hdr.addStretch()
            hdr.addWidget(count_lbl)
            col_v.addLayout(hdr)

            # Cards
            col_scroll = QScrollArea()
            col_scroll.setWidgetResizable(True)
            col_scroll.setFrameShape(QFrame.Shape.NoFrame)
            col_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

            cards_container = QWidget()
            cards_v = QVBoxLayout(cards_container)
            cards_v.setContentsMargins(0, 0, 0, 0)
            cards_v.setSpacing(6)

            if col_demands:
                for d in col_demands:
                    card = KanbanCard(d, self._dark)
                    card.clicked.connect(self._open_demand_detail)
                    cards_v.addWidget(CardLiftWrapper(card))
                cards_v.addStretch()
            else:
                # Centralizado (stretch nos dois lados) em vez de encostado
                # no topo — coluna vazia vira um "espaço em branco intencional"
                # em vez de uma sobra de layout.
                muted = '#475569' if self._dark else '#CBD5E1'
                cards_v.addStretch()
                empty_icon = QLabel()
                empty_icon.setPixmap(qta.icon('fa6s.inbox', color=muted).pixmap(22, 22))
                empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cards_v.addWidget(empty_icon)
                empty_text = QLabel("Nenhuma demanda")
                empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_text.setStyleSheet(f"color: {muted}; font-size: 12px;")
                cards_v.addWidget(empty_text)
                cards_v.addStretch()
            col_scroll.setWidget(cards_container)
            col_v.addWidget(col_scroll)

            # Arrastar um KanbanCard (ver _start_drag em common_widgets.py) e
            # soltar em cima de QUALQUER um desses três widgets muda o status
            # da demanda pra desta coluna — os três ficam com os mesmos
            # handlers porque não dá pra saber de antemão qual deles o Qt vai
            # escolher como alvo real do drop (o card em si tem
            # setAcceptDrops(False), então o evento borbulha até um destes).
            for drop_target in (col_frame, col_scroll, cards_container):
                drop_target.setAcceptDrops(True)
                drop_target.dragEnterEvent = (
                    lambda e, f=col_frame, s=status: self._kanban_drag_enter(e, f, s))
                drop_target.dragMoveEvent = self._kanban_drag_move
                drop_target.dragLeaveEvent = (
                    lambda e, f=col_frame: self._kanban_drag_leave(e, f))
                drop_target.dropEvent = (
                    lambda e, f=col_frame, s=status: self._kanban_drop(e, f, s))

            self.kanban_layout.addWidget(col_frame)

        self.kanban_layout.addStretch()

    def _kanban_column_border(self, highlighted: bool) -> str:
        # Fundo sutil (nem branco/slate igual aos cards, nem igual ao fundo
        # da página) pra coluna ler como uma "bandeja" — sem isso ela é só
        # um contorno vazio e as colunas quase sem card viram um buraco
        # grande e sem graça embaixo do cabeçalho.
        base_bg = '#18233A' if self._dark else '#F1F5F9'
        if highlighted:
            border, bg = "#60A5FA", ("rgba(96,165,250,0.16)" if self._dark else "rgba(96,165,250,0.10)")
        else:
            border, bg = ('#334155' if self._dark else '#E2E8F0'), base_bg
        return f"""
            QFrame#kanban_column {{
                border: {'2px' if highlighted else '1px'} solid {border};
                border-radius: 12px;
                background: {bg};
            }}
        """

    def _kanban_drag_enter(self, event, col_frame, status):
        if event.mimeData().hasFormat(KANBAN_CARD_MIME):
            event.acceptProposedAction()
            col_frame.setStyleSheet(self._kanban_column_border(True))
        else:
            event.ignore()

    def _kanban_drag_move(self, event):
        if event.mimeData().hasFormat(KANBAN_CARD_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def _kanban_drag_leave(self, event, col_frame):
        col_frame.setStyleSheet(self._kanban_column_border(False))

    def _kanban_drop(self, event, col_frame, status: Status):
        col_frame.setStyleSheet(self._kanban_column_border(False))
        if not event.mimeData().hasFormat(KANBAN_CARD_MIME):
            event.ignore()
            return
        try:
            demand_id = int(bytes(event.mimeData().data(KANBAN_CARD_MIME)).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            event.ignore()
            return
        event.acceptProposedAction()

        demand = self._uc.get(demand_id)
        if demand is None or demand.status == status:
            return  # solta na mesma coluna (ou demanda já não existe): nada a fazer

        try:
            self._uc.change_status(demand_id, status)
        except Exception as e:
            QMessageBox.warning(self, "Erro", f"Não foi possível mover a demanda:\n{e}")
            return

        show_toast(self, f"Movida para \"{status.label}\"", kind="success", dark=self._dark)
        self._refresh_kanban()
        self._mark_data_changed()

    # ── Calendar View ──────────────────────────────────────────────────────────

    def _build_calendar_view(self):
        w = QWidget()
        v = QHBoxLayout(w)
        v.setSpacing(20)
        v.setContentsMargins(0, 0, 0, 0)

        # Calendar widget
        cal_frame = QFrame()
        cal_frame.setObjectName("card")
        cal_layout = QVBoxLayout(cal_frame)
        cal_layout.setContentsMargins(6, 6, 6, 6)

        self.calendar_widget = IconCalendarWidget()
        # Sem isso, os nomes de mês/dia da semana saem do locale "do
        # sistema" do Qt — que nem sempre resolve pra pt-BR (e pode nem ter
        # os dados de tradução disponíveis, ex.: num .exe empacotado sem
        # esses arquivos), aparecendo como texto corrompido tipo "Waysų
        # 2026" em vez de "Setembro 2026". Fixo aqui, independente do
        # sistema onde o app rodar (reforça o setDefault global do main.py).
        self.calendar_widget.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
        self.calendar_widget.setGridVisible(True)
        self.calendar_widget.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar_widget.clicked.connect(self._on_calendar_date_clicked)
        cal_layout.addWidget(self.calendar_widget)
        v.addWidget(cal_frame, 2)

        self._refresh_calendar_marks()

        # Side panel: demand list for selected date
        side_frame = QFrame()
        side_frame.setObjectName("card")
        side_frame.setFixedWidth(300)

        side_v = QVBoxLayout(side_frame)
        side_v.setContentsMargins(6, 6, 6, 6)

        self.cal_date_lbl = QLabel("Selecione uma data")
        self.cal_date_lbl.setStyleSheet(
            "font-weight: 700; font-size: 15px;"
        )
        side_v.addWidget(self.cal_date_lbl)

        # Área de scroll
        self.cal_demands_scroll = QScrollArea()
        self.cal_demands_scroll.setWidgetResizable(True)
        self.cal_demands_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.cal_demands_container = QWidget()
        self.cal_demands_layout = QVBoxLayout(self.cal_demands_container)
        self.cal_demands_layout.setSpacing(6)
        self.cal_demands_layout.setContentsMargins(4, 6, 8, 6)
        self.cal_demands_layout.addStretch()

        self.cal_demands_scroll.setWidget(self.cal_demands_container)

        side_v.addWidget(self.cal_demands_scroll, 1)

        v.addWidget(side_frame)

        return w
    
    def _refresh_calendar_marks(self):

        self.calendar_widget.setDateTextFormat(QDate(), QTextCharFormat())

        # Coleta apenas eventos pendentes por data (milestones concluídos são omitidos)
        # estrutura: { QDate: {"milestone": bool, "reminder": bool} }
        events: dict[QDate, dict] = {}
        counts: dict[QDate, int]  = {}

        for d in self._uc.list_all():
            for m in self._uc.get_milestones(d.id):
                if m.done:
                    continue
                qd = QDate(m.deadline.year, m.deadline.month, m.deadline.day)
                if qd not in events:
                    events[qd] = {}
                events[qd]["milestone"] = True
                counts[qd] = counts.get(qd, 0) + 1

            for r in self._uc.get_reminders(d.id):
                if r.done:
                    continue
                if getattr(r, 'daily', False):
                    qd = QDate.currentDate()
                else:
                    qd = QDate(r.remind_at.year, r.remind_at.month, r.remind_at.day)
                if qd not in events:
                    events[qd] = {}
                events[qd]["reminder"] = True
                counts[qd] = counts.get(qd, 0) + 1

        for qd, kinds in events.items():
            fmt = QTextCharFormat()
            has_reminder  = kinds.get("reminder", False)
            has_milestone = kinds.get("milestone", False)

            if has_reminder and has_milestone:
                fmt.setBackground(QColor("#DBEAFE"))
                fmt.setForeground(QColor("#1D4ED8"))
            elif has_reminder:
                fmt.setBackground(QColor("#F3E8FF"))
                fmt.setForeground(QColor("#7C3AED"))
            else:
                fmt.setBackground(QColor("#DBEAFE"))
                fmt.setForeground(QColor("#1D4ED8"))

            fmt.setFontPointSize(9.0)
            fmt.setFontWeight(700)
            self.calendar_widget.setDateTextFormat(qd, fmt)

        # Destaca hoje com borda
        today_fmt = self.calendar_widget.dateTextFormat(QDate.currentDate())
        today_fmt.setFontPointSize(9.0)
        today_fmt.setFontUnderline(True)
        today_fmt.setFontWeight(700)
        self.calendar_widget.setDateTextFormat(QDate.currentDate(), today_fmt)

        # Alimenta os ícones por célula — tuplas (símbolo, cor)
        icon_map: dict[QDate, list[tuple[str, str]]] = {}
        for qd, kinds in events.items():
            day_icons = []
            if kinds.get("milestone"):
                day_icons.append(("●", "#2563EB"))     # azul — milestone pendente
            if kinds.get("reminder"):
                day_icons.append(("●", "#D97706"))     # âmbar — lembrete
            if day_icons:
                icon_map[qd] = day_icons
        self.calendar_widget.set_day_icons(icon_map)
        self.calendar_widget.set_day_counts(counts)

    def _on_calendar_date_clicked(self, qdate: QDate):
        selected = date(qdate.year(), qdate.month(), qdate.day())
        self.cal_date_lbl.setText(_format_date_pt(selected, with_weekday=False))

        # Limpa painel
        while self.cal_demands_layout.count():
            item = self.cal_demands_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        found = False

        # ── Lembretes ─────────────────────────────────────────────────────────
        all_demands   = self._uc.list_all()
        demands_by_id = {d.id: d for d in all_demands}

        for d in all_demands:
            for r in self._uc.get_reminders(d.id):
                if r.done:
                    continue
                is_daily = getattr(r, 'daily', False)
                if not is_daily and r.remind_at != selected:
                    continue
                item = ReminderCalendarItem(d, r, self._dark)
                item.clicked.connect(self._open_demand_detail)
                self.cal_demands_layout.addWidget(item)
                found = True

        # Separador se houver os dois tipos
        has_milestones = any(
            m.deadline == selected
            for d in all_demands
            for m in self._uc.get_milestones(d.id)
        )
        has_reminders = found

        if has_reminders and has_milestones:
            sep_lbl = QLabel("── Milestones ──")
            sep_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sep_lbl.setStyleSheet(
                f"font-size: 10px; font-weight: 600; "
                f"color: {'#475569' if self._dark else '#94A3B8'}; "
                f"margin: 4px 0;"
            )
            self.cal_demands_layout.addWidget(sep_lbl)

        # ── Milestones ────────────────────────────────────────────────────────
        for d in all_demands:
            for m in self._uc.get_milestones(d.id):
                if m.deadline != selected or m.done:
                    continue
                item = MilestoneCalendarItem(d, m, self._dark)
                item.clicked.connect(self._open_demand_detail)
                self.cal_demands_layout.addWidget(item)
                found = True

        if not found:
            lbl = QLabel("Nenhum evento nesta data")
            lbl.setStyleSheet(
                f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 12px;"
            )
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.cal_demands_layout.addWidget(lbl)

        # ── Legenda no rodapé ─────────────────────────────────────────────────
        legend = QFrame()
        legend.setStyleSheet(
            f"background: {'#0F172A' if self._dark else '#F8FAFC'}; border-radius: 6px;"
        )
        ll = QHBoxLayout(legend)
        ll.setContentsMargins(8, 6, 8, 6)
        ll.setSpacing(12)
        for icon_name, color, label in [
            ("fa6s.flag",        "#2563EB", "Milestone"),
            ("fa6s.circle-check","#059669", "Concluído"),
            ("fa6s.bell",        "#D97706", "Lembrete"),
        ]:
            dot_lbl = QLabel()
            dot_lbl.setPixmap(qta.icon(icon_name, color=color).pixmap(12, 12))
            txt = QLabel(label)
            txt.setStyleSheet(
                f"font-size: 10px; color: {'#94A3B8' if self._dark else '#64748B'};"
            )
            ll.addWidget(dot_lbl)
            ll.addWidget(txt)
        ll.addStretch()
        self.cal_demands_layout.addStretch()
        self.cal_demands_layout.addWidget(legend)

    # ── Reports View ───────────────────────────────────────────────────────────

    _PERIOD_OPTIONS = [
        ("today", "Hoje"), ("week", "Esta Semana"), ("month", "Este Mês"),
        ("year", "Este Ano"), ("all", "Todo o Período"),
    ]

    def _build_reports_view(self):
        self._hours_period = "month"   # today | week | month | year | all

        w = QScrollArea()
        w.setWidgetResizable(True)
        w.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        v = QVBoxLayout(container)
        v.setAlignment(Qt.AlignmentFlag.AlignTop)
        v.setSpacing(8)
        v.setContentsMargins(0, 0, 0, 0)

        # ── Sumário ───────────────────────────────────────────────────────────
        # Fica no topo da tela (informação geral, não depende do Gantt estar
        # visível logo abaixo) — antes vinha DEPOIS do filtro de período, o
        # que misturava "visão geral" com "controle do gráfico" numa ordem
        # confusa.
        self._hours_summary_row = QHBoxLayout()
        self._hours_summary_row.setSpacing(8)
        self._hours_summary_widget = QWidget()
        self._hours_summary_widget.setLayout(self._hours_summary_row)
        v.addWidget(self._hours_summary_widget)

        # ── Toolbar do Gantt: período + zoom ────────────────────────────────
        # Tudo que controla/filtra o gráfico agora fica junto, colado nele —
        # o filtro de período em especial fazia mais sentido aqui do que lá
        # em cima, longe do que ele efetivamente filtra. O botão de
        # "Atividades Avulsas" saiu daqui — agora dá pra fixar essa linha
        # pelo "+" do Gantt e abrir a tela dela com duplo clique no nome,
        # então o botão dedicado virou redundante.
        gantt_toolbar = QHBoxLayout()
        gantt_toolbar.setSpacing(8)

        # Agrupados num "segmented control" (moldura + botões sem borda
        # própria) em vez de botões soltos — sem isso ficavam idênticos
        # entre si mesmo quando um estava selecionado, porque não existe
        # regra QSS pra QPushButton:checked no resto do app. Um indicador
        # (_period_indicator) deslizante fica por trás do botão ativo,
        # dando a impressão do fundo azul "andando" de uma opção pra outra
        # em vez de trocar de cor num corte seco.
        period_frame = QFrame()
        period_frame.setObjectName("period_segment")
        period_row = QHBoxLayout(period_frame)
        period_row.setContentsMargins(3, 3, 3, 3)
        period_row.setSpacing(2)

        # Cor vem do QSS global (#period_indicator em stylesheet.py) em vez
        # de fixa aqui — assim acompanha o tema claro/escuro no toggle, como
        # o resto do app.
        self._period_indicator = QWidget(period_frame)
        self._period_indicator.setObjectName("period_indicator")

        self._period_btns: dict[str, QPushButton] = {}
        for key, label in self._PERIOD_OPTIONS:
            btn = QPushButton(label)
            btn.setObjectName("period_pill_btn")
            btn.setCheckable(True)
            btn.setChecked(key == self._hours_period)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _, k=key: self._set_hours_period(k))
            period_row.addWidget(btn)
            self._period_btns[key] = btn
        self._period_indicator.lower()   # atrás dos botões (só o texto/hover ficam visíveis por cima)
        self._period_anim = QPropertyAnimation(self._period_indicator, b"geometry")
        self._period_anim.setDuration(200)
        self._period_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        # Só tem geometria real depois do primeiro layout — posiciona sem
        # animar assim que a janela existir de verdade.
        QTimer.singleShot(0, lambda: self._move_period_indicator(animate=False))
        gantt_toolbar.addWidget(period_frame)

        gantt_toolbar.addStretch()

        zoom_out_btn = QPushButton()
        zoom_out_btn.setIcon(qta.icon("fa6s.magnifying-glass-minus", color="#64748B"))
        zoom_out_btn.setFixedSize(30, 30)
        zoom_out_btn.setAutoDefault(False)
        zoom_out_btn.setToolTip("Diminuir zoom do gráfico")
        zoom_out_btn.clicked.connect(self._gantt_zoom_out)
        gantt_toolbar.addWidget(zoom_out_btn)

        self._gantt_zoom_lbl = QLabel(f"{int(self._gantt_zoom * 100)}%")
        self._gantt_zoom_lbl.setFixedWidth(42)
        self._gantt_zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gantt_zoom_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
        gantt_toolbar.addWidget(self._gantt_zoom_lbl)

        zoom_in_btn = QPushButton()
        zoom_in_btn.setIcon(qta.icon("fa6s.magnifying-glass-plus", color="#64748B"))
        zoom_in_btn.setFixedSize(30, 30)
        zoom_in_btn.setAutoDefault(False)
        zoom_in_btn.setToolTip("Aumentar zoom do gráfico (mais precisão para alocar horas)")
        zoom_in_btn.clicked.connect(self._gantt_zoom_in)
        gantt_toolbar.addWidget(zoom_in_btn)

        # ── Gantt + toolbar agrupados para ficar sempre colados ──────────────
        # Preferred/Maximum + AlignTop: sem isso, com poucas linhas o Gantt
        # (altura fixa) fica centralizado dentro do espaço sobrando do
        # QScrollArea em vez de colado no topo, abrindo um vão acima dele.
        gantt_section = QWidget()
        gantt_section.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        gs_layout = QVBoxLayout(gantt_section)
        gs_layout.setContentsMargins(0, 0, 0, 0)
        gs_layout.setSpacing(2)
        gs_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        gs_layout.addLayout(gantt_toolbar)

        # Card real (borda arredondada + sombra) em vez de um retângulo reto
        # colado na página — antes era o único bloco grande do app sem esse
        # tratamento, destoando de StatCards/Kanban/preview/etc.
        self._hours_gantt_frame = QFrame()
        self._hours_gantt_frame.setObjectName("card")
        self._hours_gantt_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        apply_card_shadow(self._hours_gantt_frame, blur=14, y_offset=2, alpha=16)
        gs_layout.addWidget(self._hours_gantt_frame)

        v.addWidget(gantt_section)
        v.addStretch()

        w.setWidget(container)
        return w

    def _set_hours_period(self, period: str):
        self._hours_period = period
        for k, btn in self._period_btns.items():
            btn.setChecked(k == period)
        self._move_period_indicator(animate=True)
        self._refresh_reports()

    def _move_period_indicator(self, animate: bool):
        """Desliza o retângulo azul (#period_indicator) até o botão de
        período ativo. `animate=False` é usado só na primeira colocação
        (logo após a janela existir de verdade) — sem isso a régua
        "deslizaria" de (0,0) até o botão assim que a tela abrisse."""
        btn = self._period_btns.get(self._hours_period)
        if btn is None or not btn.isVisible():
            return
        target = btn.geometry()
        self._period_anim.stop()
        if animate:
            self._period_anim.setStartValue(self._period_indicator.geometry())
            self._period_anim.setEndValue(target)
            self._period_anim.start()
        else:
            self._period_indicator.setGeometry(target)

    def _refresh_reports(self):
        from datetime import timedelta

        today = date.today()
        if self._hours_period == "today":
            date_from = today
        elif self._hours_period == "week":
            date_from = today - timedelta(days=today.weekday())
        elif self._hours_period == "month":
            date_from = today.replace(day=1)
        elif self._hours_period == "year":
            date_from = today.replace(month=1, day=1)
        else:
            date_from = None

        logs = self._uc.get_worklog_report(date_from=date_from, date_to=today)
        demands_map = {d.id: d for d in self._uc.list_all()}

        # ── Sumário ───────────────────────────────────────────────────────────
        while self._hours_summary_row.count():
            item = self._hours_summary_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        total_secs   = sum(w.duration_seconds for w in logs)
        total_h      = total_secs / 3600
        n_sessions   = len(logs)
        active_days  = len({w.started_at.date() for w in logs})
        avg_h        = total_h / active_days if active_days else 0
        n_demands    = len({w.demand_id for w in logs if w.demand_id is not None})
        avulsa_h     = sum(w.duration_seconds for w in logs if w.demand_id is None) / 3600

        muted = "#94A3B8" if self._dark else "#64748B"
        bg    = "#1E293B" if self._dark else "#FFFFFF"
        brd   = "#334155" if self._dark else "#E2E8F0"
        for label, value, color in [
            ("Total de Horas",    f"{total_h:.1f}h",  "#60A5FA"),
            ("Sessões",           str(n_sessions),     "#A78BFA"),
            ("Média por Dia",     f"{avg_h:.1f}h",     "#34D399"),
            ("Dias com Registro", str(active_days),    "#2DD4BF"),
            ("Demandas",          str(n_demands),      "#FB923C"),
            ("Horas Avulsas",     f"{avulsa_h:.1f}h",  "#F472B6"),
        ]:
            card = QFrame()
            card.setFixedHeight(62)
            # border-top/bottom-left-radius zerados: sem isso a faixa
            # colorida da esquerda segue a curva do border-radius e vira
            # um "gancho" tipo colchete "[" em vez de uma faixa reta.
            card.setStyleSheet(
                f"QFrame {{ background:{bg}; border:1px solid {brd}; "
                f"border-left: 4px solid {color}; border-radius:8px; "
                f"border-top-left-radius:0px; border-bottom-left-radius:0px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 8, 12, 8)
            cl.setSpacing(2)
            l_lbl = QLabel(label)
            l_lbl.setStyleSheet(f"font-size:10px; font-weight:500; color:{muted}; border:none;")
            l_val = QLabel(value)
            l_val.setStyleSheet(f"font-size:18px; font-weight:700; color:{color}; border:none;")
            cl.addWidget(l_lbl)
            cl.addWidget(l_val)
            apply_card_shadow(card, blur=10, y_offset=1, alpha=14)
            self._hours_summary_row.addWidget(card)
        self._hours_summary_row.addStretch()

        # ── Gantt ─────────────────────────────────────────────────────────────
        gf = self._hours_gantt_frame
        gl = gf.layout()
        if gl is None:
            gl = QVBoxLayout(gf)
            # Respiro entre a moldura do card e o conteúdo do próprio Gantt
            # (que pinta seu próprio fundo/cabeçalho) — sem isso os cantos
            # retos do canvas furam o border-radius do card por cima dele.
            gl.setContentsMargins(6, 6, 6, 6)
            gl.setSpacing(0)
            gl.setAlignment(Qt.AlignmentFlag.AlignTop)
        while gl.count():
            item = gl.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if date_from is None:
            gantt_from = min((w.started_at.date() for w in logs), default=today)
        else:
            gantt_from = date_from
        gantt_to = today

        gantt = WorklogGanttWidget(
            logs, demands_map, gantt_from, gantt_to, dark=self._dark,
            zoom=self._gantt_zoom, extra_demand_ids=list(self._gantt_pinned),
            pin_general=self._gantt_general_pinned,
        )
        gantt.log_requested.connect(self._on_gantt_log_requested)
        gantt.demand_pinned.connect(self._on_gantt_demand_pinned)
        gantt.demand_unpinned.connect(self._on_gantt_demand_unpinned)
        gantt.demand_label_clicked.connect(self._on_gantt_demand_label_clicked)
        gantt.general_pinned.connect(self._on_gantt_general_pinned)
        gantt.general_unpinned.connect(self._on_gantt_general_unpinned)
        gantt.general_label_clicked.connect(self._open_general_worklog)
        gantt.log_edit_requested.connect(self._on_gantt_log_edit_requested)
        gl.addWidget(gantt)

    # Horário de almoço descontado automaticamente nos apontamentos via Gantt
    _LUNCH_START_H = 12
    _LUNCH_END_H   = 13

    def _effective_duration(self, start, end) -> int:
        """Segundos líquidos entre start e end, descontando o almoço de cada dia coberto."""
        from datetime import timedelta
        total = int((end - start).total_seconds())
        d = start.date()
        while d <= end.date():
            ls = datetime(d.year, d.month, d.day, self._LUNCH_START_H)
            le = datetime(d.year, d.month, d.day, self._LUNCH_END_H)
            ov_s = max(start, ls)
            ov_e = min(end, le)
            if ov_e > ov_s:
                total -= int((ov_e - ov_s).total_seconds())
            d += timedelta(days=1)
        return max(0, total)

    def _on_gantt_log_requested(self, demand_id, start, end):
        duration = self._effective_duration(start, end)
        if duration <= 0:
            return

        category, note = "", ""
        if demand_id is None:
            result = self._prompt_avulsa_details(start, end)
            if result is None:
                return
            category, note = result
        else:
            result = self._prompt_demand_log_note(start, end)
            if result is None:
                return
            note = result

        self._uc.add_work_log(
            demand_id=demand_id, started_at=start, ended_at=end,
            duration_seconds=duration, manual=True, category=category, note=note,
        )
        self._refresh_reports()
        self._mark_data_changed()
        h, m = duration // 3600, (duration % 3600) // 60
        raw = int((end - start).total_seconds())
        deducted = raw - duration
        suffix = f" (almoço -{deducted // 60}min descontado)" if deducted > 0 else ""
        dur_str = f"{h}h{m:02d}min" if h else f"{m}min"
        self.statusBar().showMessage(f"Apontamento registrado: {dur_str}{suffix}", 4000)
        show_toast(self, f"Apontamento registrado: {dur_str}{suffix}", kind="success", dark=self._dark)

    def _prompt_avulsa_details(self, start, end):
        """Pede categoria (editável, texto livre) e descrição para uma atividade
        avulsa criada via clique-e-arraste no Gantt. Retorna (categoria, nota) ou None se cancelado."""
        from presentation.dialogs.general_worklog_dialog import _CATEGORIES

        dlg = QDialog(self)
        dlg.setWindowTitle("Atividade Avulsa")
        dlg.setMinimumWidth(380)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)

        info = QLabel(f"{start.strftime('%d/%m %H:%M')} → {end.strftime('%H:%M')}")
        info.setStyleSheet("font-weight: 600; font-size: 13px;")
        v.addWidget(info)

        v.addWidget(QLabel("Categoria:"))
        cat_combo = QComboBox()
        cat_combo.setEditable(True)
        cat_combo.addItems(_CATEGORIES)
        cat_combo.setCurrentIndex(0)
        v.addWidget(cat_combo)

        v.addWidget(QLabel("Descrição:"))
        note_input = SpellCheckLineEdit()
        note_input.setPlaceholderText("Opcional...")
        v.addWidget(note_input)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setAutoDefault(False)
        cancel_btn.clicked.connect(dlg.reject)
        btns.addWidget(cancel_btn)
        ok_btn = QPushButton("Registrar")
        ok_btn.setObjectName("btn_primary")
        ok_btn.setAutoDefault(False)
        ok_btn.clicked.connect(dlg.accept)
        btns.addWidget(ok_btn)
        v.addLayout(btns)

        cat_combo.setFocus()

        if dlg.exec():
            return cat_combo.currentText().strip(), note_input.text().strip()
        return None

    def _prompt_demand_log_note(self, start, end):
        """Pede descrição opcional para um apontamento de demanda criado no Gantt.
        Retorna a nota (str, pode ser vazia) ou None se o usuário cancelou."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Apontamento")
        dlg.setMinimumWidth(340)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)

        info = QLabel(f"{start.strftime('%d/%m %H:%M')} → {end.strftime('%H:%M')}")
        info.setStyleSheet("font-weight: 600; font-size: 13px;")
        v.addWidget(info)

        v.addWidget(QLabel("Descrição:"))
        note_input = SpellCheckLineEdit()
        note_input.setPlaceholderText("Opcional...")
        v.addWidget(note_input)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setAutoDefault(False)
        cancel_btn.clicked.connect(dlg.reject)
        btns.addWidget(cancel_btn)
        ok_btn = QPushButton("Registrar")
        ok_btn.setObjectName("btn_primary")
        ok_btn.setAutoDefault(False)
        ok_btn.clicked.connect(dlg.accept)
        btns.addWidget(ok_btn)
        v.addLayout(btns)

        note_input.setFocus()

        if dlg.exec():
            return note_input.text().strip()
        return None

    def _on_gantt_demand_label_clicked(self, demand_id: int):
        demand = self._uc.get(demand_id)
        if demand:
            self._open_demand_detail(demand, open_worklogs=True)

    def _on_gantt_demand_pinned(self, demand_id: int):
        self._gantt_pinned.add(demand_id)
        self._refresh_reports()

    def _on_gantt_demand_unpinned(self, demand_id: int):
        self._gantt_pinned.discard(demand_id)
        self._refresh_reports()

    def _on_gantt_general_pinned(self):
        self._gantt_general_pinned = True
        self._refresh_reports()

    def _on_gantt_general_unpinned(self):
        self._gantt_general_pinned = False
        self._refresh_reports()

    def _gantt_zoom_in(self):
        self._gantt_zoom = min(3.0, round(self._gantt_zoom * 1.25, 3))
        self._gantt_zoom_lbl.setText(f"{int(self._gantt_zoom * 100)}%")
        self._refresh_reports()

    def _gantt_zoom_out(self):
        self._gantt_zoom = max(0.4, round(self._gantt_zoom * 0.8, 3))
        self._gantt_zoom_lbl.setText(f"{int(self._gantt_zoom * 100)}%")
        self._refresh_reports()

    def _open_general_worklog(self):
        dlg = GeneralWorkLogDialog(self._uc, dark=self._dark, parent=self)
        dlg.log_added.connect(lambda: (self._refresh_reports(), self._mark_data_changed()))
        dlg.show()

    def _on_gantt_log_edit_requested(self, worklog):
        dlg = EditWorkLogDialog(self._uc, worklog, dark=self._dark, parent=self)
        dlg.saved.connect(lambda: (self._refresh_reports(), self._mark_data_changed()))
        dlg.deleted.connect(lambda: (self._refresh_reports(), self._mark_data_changed()))
        dlg.exec()

    # ── Planning View (capacidade/carga de horas por semana) ───────────────────

    def _build_planning_view(self):
        self._planning_weeks = 10   # 8 | 10 | 12

        w = QScrollArea()
        w.setWidgetResizable(True)
        w.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        v = QVBoxLayout(container)
        v.setAlignment(Qt.AlignmentFlag.AlignTop)
        v.setSpacing(8)
        v.setContentsMargins(0, 0, 0, 0)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        info_lbl = QLabel("Horas planejadas por demanda, comparadas à capacidade semanal.")
        info_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        toolbar.addWidget(info_lbl)
        toolbar.addStretch()

        self._planning_weeks_btns: dict[int, QPushButton] = {}
        for n in (8, 10, 12):
            btn = QPushButton(f"{n} semanas")
            btn.setCheckable(True)
            btn.setChecked(n == self._planning_weeks)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _, k=n: self._set_planning_weeks(k))
            toolbar.addWidget(btn)
            self._planning_weeks_btns[n] = btn
        v.addLayout(toolbar)

        self._planning_grid_frame = QWidget()
        v.addWidget(self._planning_grid_frame)
        v.addStretch()

        w.setWidget(container)
        return w

    def _set_planning_weeks(self, n: int):
        self._planning_weeks = n
        for k, btn in self._planning_weeks_btns.items():
            btn.setChecked(k == n)
        self._refresh_planning()

    def _refresh_planning(self):
        grid_data = self._uc.get_capacity_grid(n_weeks=self._planning_weeks)

        gf = self._planning_grid_frame
        gl = gf.layout()
        if gl is None:
            gl = QVBoxLayout(gf)
            gl.setContentsMargins(0, 0, 0, 0)
            gl.setSpacing(0)
        while gl.count():
            item = gl.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not grid_data["demands"]:
            empty_lbl = QLabel("Nenhuma demanda ativa para planejar.")
            empty_lbl.setStyleSheet("color: #94A3B8; padding: 24px;")
            gl.addWidget(empty_lbl)
            return

        grid = CapacityGridWidget(grid_data, dark=self._dark)
        grid.hours_adjusted.connect(self._on_planning_hours_adjusted)
        grid.demand_label_clicked.connect(self._on_planning_demand_clicked)
        grid.suggest_requested.connect(self._on_planning_suggest)
        grid.clear_requested.connect(self._on_planning_clear)
        grid.estimated_hours_changed.connect(self._on_planning_estimate_changed)
        gl.addWidget(grid)

    def _on_planning_hours_adjusted(self, demand_id: int, week_start, new_hours: float):
        before = {a.week_start: a.planned_hours for a in self._uc.get_planned_allocations(demand_id)}
        try:
            result = self._uc.adjust_planned_hours(demand_id, week_start, new_hours)
        except ValueError as exc:
            QMessageBox.warning(self, "Ajuste inválido", str(exc))
            self._refresh_planning()
            return

        # Acumula no histórico "debounced": grava a entrada anterior se o
        # usuário trocou de demanda; senão só estende a janela de inatividade.
        if demand_id != self._planning_active_demand_id:
            self._flush_planning_history()
            self._planning_active_demand_id = demand_id
        for row in result["updated"]:
            old = before.get(row.week_start, 0.0)
            if row.week_start in self._planning_pending:
                first_old, _ = self._planning_pending[row.week_start]
                self._planning_pending[row.week_start] = (first_old, row.planned_hours)
            else:
                self._planning_pending[row.week_start] = (old, row.planned_hours)
        self._planning_flush_timer.start()

        self._refresh_planning()
        self._mark_data_changed()

    def _flush_planning_history(self):
        """Grava 1 entrada de histórico consolidando as mudanças acumuladas
        na grade de Planejamento desde o último flush — chamado ao trocar de
        demanda, sair da aba, ou após um tempo sem editar (timer)."""
        if self._planning_active_demand_id is not None and self._planning_pending:
            self._uc.log_planning_changes(self._planning_active_demand_id, self._planning_pending)
        self._planning_active_demand_id = None
        self._planning_pending = {}
        self._planning_flush_timer.stop()

    def _on_planning_demand_clicked(self, demand_id: int):
        demand = self._uc.get(demand_id)
        if demand:
            self._open_demand_detail(demand)

    def _on_planning_suggest(self, demand_id: int):
        self._flush_planning_history()
        try:
            self._uc.suggest_allocation(demand_id)
        except ValueError as exc:
            QMessageBox.warning(self, "Sugestão indisponível", str(exc))
            return
        self._refresh_planning()
        self._mark_data_changed()

    def _on_planning_clear(self, demand_id: int):
        self._flush_planning_history()
        self._uc.clear_allocation(demand_id)
        self._refresh_planning()
        self._mark_data_changed()

    def _on_planning_estimate_changed(self, demand_id: int, new_value: float):
        self._flush_planning_history()
        try:
            self._uc.update_estimated_hours(demand_id, new_value)
        except ValueError as exc:
            QMessageBox.warning(self, "Estimativa inválida", str(exc))
        self._refresh_planning()
        self._mark_data_changed()

    def _check_missing_hours(self):
        """Avisa se o dia útil anterior teve menos horas do que o expediente (8h líquidas)."""
        from datetime import timedelta
        _WORK_DAY_SEC = 8 * 3600
        today = date.today()
        prev  = today - timedelta(days=1)
        while prev.weekday() >= 5:   # pula fim de semana
            prev -= timedelta(days=1)

        logs = self._uc.get_worklog_report(date_from=prev, date_to=prev)
        total_sec = sum(w.duration_seconds for w in logs)
        if total_sec >= _WORK_DAY_SEC:
            return

        missing_sec = _WORK_DAY_SEC - total_sec
        mh = missing_sec // 3600
        mm = (missing_sec % 3600) // 60
        missing_str = f"{mh}h{mm:02d}min" if mh else f"{mm}min"

        dow = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta"][prev.weekday()]
        if total_sec == 0:
            body = "Nenhuma hora foi registrada neste dia."
        else:
            lh = total_sec // 3600
            lm = (total_sec % 3600) // 60
            logged_str = f"{lh}h{lm:02d}min" if lh else f"{lm}min"
            body = (f"Apenas <b>{logged_str}</b> registradas — "
                    f"faltam <b>{missing_str}</b> para completar o expediente.")

        from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame
        dlg = QDialog(self)
        dlg.setWindowTitle("Horas não registradas")
        dlg.setFixedWidth(420)
        dlg.setWindowModality(Qt.WindowModality.NonModal)

        v = QVBoxLayout(dlg)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(16)

        top = QHBoxLayout()
        ic  = QLabel()
        ic.setPixmap(qta.icon("fa6s.triangle-exclamation", color="#F59E0B").pixmap(24, 24))
        top.addWidget(ic)
        lbl = QLabel(f"<b>{dow}, {prev.strftime('%d/%m/%Y')}</b><br>{body}")
        lbl.setWordWrap(True)
        top.addWidget(lbl, 1)
        v.addLayout(top)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #334155;")
        v.addWidget(sep)

        btns = QHBoxLayout()
        btn_go = QPushButton("  Apontar Horas")
        btn_go.setIcon(qta.icon("fa6s.clock", color="#3B82F6"))
        btn_go.setAutoDefault(False)
        btn_go.setObjectName("btn_primary")
        def _go_to_hours():
            dlg.accept()
            self._show_view("reports")
        btn_go.clicked.connect(_go_to_hours)
        btns.addWidget(btn_go)

        btn_ok = QPushButton("Dispensar")
        btn_ok.setAutoDefault(False)
        btn_ok.clicked.connect(dlg.accept)
        btns.addWidget(btn_ok)
        v.addLayout(btns)

        dlg.show()

    # ── Knowledge View ────────────────────────────────────────────────────────

    def _build_knowledge_view(self):
        dark = self._dark
        outer = QWidget()
        outer_v = QVBoxLayout(outer)
        outer_v.setContentsMargins(0, 0, 0, 0)
        outer_v.setSpacing(8)

        # Search bar
        self._kb_search = QLineEdit()
        self._kb_search.setPlaceholderText("Buscar na base de conhecimento...")
        self._kb_search.setFixedHeight(36)
        self._kb_search.setFixedWidth(280)  # mesmo padrão do "Buscar demandas..." (search_input)
        self._kb_search.textChanged.connect(self._on_kb_search_changed)
        outer_v.addWidget(self._kb_search)

        # Two-panel splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)

        # ── Left: index panel ─────────────────────────────────────────────
        left_wrap = QFrame()
        left_wrap.setObjectName("kb_left_panel")
        left_wrap.setStyleSheet(
            f"QFrame#kb_left_panel {{ border-right: 1px solid {'#334155' if dark else '#E2E8F0'}; }}"
        )
        left_wrap.setFixedWidth(264)
        left_v = QVBoxLayout(left_wrap)
        left_v.setContentsMargins(0, 0, 0, 0)
        left_v.setSpacing(0)

        self._kb_list_scroll = QScrollArea()
        self._kb_list_scroll.setWidgetResizable(True)
        self._kb_list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._kb_list_body = QWidget()
        self._kb_list_layout = QVBoxLayout(self._kb_list_body)
        self._kb_list_layout.setContentsMargins(8, 4, 8, 8)
        self._kb_list_layout.setSpacing(1)
        self._kb_list_scroll.setWidget(self._kb_list_body)
        left_v.addWidget(self._kb_list_scroll, 1)
        splitter.addWidget(left_wrap)

        # ── Right: content panel ──────────────────────────────────────────
        self._kb_right = QWidget()
        self._kb_right_layout = QVBoxLayout(self._kb_right)
        self._kb_right_layout.setContentsMargins(0, 0, 0, 0)
        self._kb_right_layout.setSpacing(0)
        splitter.addWidget(self._kb_right)

        splitter.setSizes([264, 900])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        # Envolve o par índice+conteúdo num card com sombra — antes o
        # splitter ficava direto contra o fundo da página, sem nenhuma
        # borda/elevação separando essa área do resto (mesmo tratamento já
        # dado ao card do Gantt em Horas e à árvore de Arquivos).
        kb_card = QFrame()
        kb_card.setObjectName("card")
        kb_card_layout = QVBoxLayout(kb_card)
        kb_card_layout.setContentsMargins(1, 1, 1, 1)
        kb_card_layout.addWidget(splitter)
        apply_card_shadow(kb_card, blur=14, y_offset=2, alpha=16)
        outer_v.addWidget(kb_card, 1)

        self._kb_selected_id = None
        self._kb_content = None  # current content widget in right panel

        # Busca de arquivo (ver _KBFileSearchWorker) — separada do texto de
        # demanda/notas/tags porque mexe em disco, então roda em thread de
        # fundo com debounce (só dispara quando o usuário para de digitar
        # por um instante), não a cada tecla.
        self._kb_file_matches: list = []       # [(demand_id, nome, caminho), ...] da query ATUAL
        self._kb_file_matches_query = ""       # query a que _kb_file_matches corresponde
        self._kb_file_search_workers: list = []  # mesma razão de _office_workers em file_preview.py:
                                                   # nunca descartar um worker enquanto ele ainda roda
        self._kb_file_search_timer = QTimer(self)
        self._kb_file_search_timer.setSingleShot(True)
        self._kb_file_search_timer.setInterval(350)
        self._kb_file_search_timer.timeout.connect(self._start_kb_file_search)
        return outer

    def _on_kb_search_changed(self):
        q = self._kb_search.text().strip()
        if len(q) < _KB_FILE_SEARCH_MIN_CHARS and self._kb_file_matches:
            self._kb_file_matches = []
            self._kb_file_matches_query = ""
        self._refresh_knowledge()
        if len(q) >= _KB_FILE_SEARCH_MIN_CHARS:
            self._kb_file_search_timer.start()  # reinicia o debounce a cada tecla
        else:
            self._kb_file_search_timer.stop()

    def _start_kb_file_search(self):
        q = self._kb_search.text().strip()
        if len(q) < _KB_FILE_SEARCH_MIN_CHARS or self._fs is None:
            return
        demands = [(d.id, d.title) for d in self._uc.list_all() if d.status == Status.CONCLUIDA]
        if not demands:
            return
        worker = _KBFileSearchWorker(q, demands, self._fs)
        worker.finished_search.connect(self._on_kb_file_search_done)
        self._kb_file_search_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._kb_file_search_workers.remove(w)
                                 if w in self._kb_file_search_workers else None)
        worker.start()

    def _on_kb_file_search_done(self, query: str, results: list):
        if query != self._kb_search.text().strip():
            return  # usuário já mudou a busca enquanto procurava — descarta resultado velho
        self._kb_file_matches = results
        self._kb_file_matches_query = query
        self._refresh_knowledge()

    def _refresh_knowledge(self):
        dark = self._dark
        search_text = self._kb_search.text().strip()
        q = search_text.lower()

        all_completed = [d for d in self._uc.list_all() if d.status == Status.CONCLUIDA]
        demand_by_id = {d.id: d for d in all_completed}
        articles = all_completed
        if q:
            # Tolerância a erro de digitação só como fallback (busca exata
            # primeiro, mesma lógica/limites da busca de Demandas).
            allow_fuzzy = len(q) >= 6

            q_noaccent = strip_accents(q)

            def _matches(d):
                fields = [d.title, d.description, d.notes or "", *d.tags]
                if any(q in x.lower() or q_noaccent in strip_accents(x.lower()) for x in fields):
                    return True
                if allow_fuzzy:
                    return fuzzy_word_match(q, d.title, 1) or any(
                        fuzzy_word_match(q, t, 1) for t in d.tags
                    )
                return False

            articles = [d for d in articles if _matches(d)]
        articles.sort(key=lambda d: (d.category, d.title))

        # Resultados de arquivo só valem se forem da busca ATUAL — enquanto o
        # worker de fundo ainda não respondeu pra essa query, não mostra
        # resultado velho de outra busca.
        file_matches = self._kb_file_matches if self._kb_file_matches_query == search_text else []
        # Uma demanda pode ter sido excluída/mudado de status entre a busca
        # (thread de fundo) e agora — descarta silenciosamente o que não bate mais.
        file_matches = [(did, name, path) for did, name, path in file_matches if did in demand_by_id]

        # Clear left list
        while self._kb_list_layout.count():
            item = self._kb_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not articles and not file_matches:
            empty = QLabel("Nenhuma demanda concluída encontrada.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {'#64748B' if dark else '#9CA3AF'}; font-size: 13px; padding: 40px;")
            self._kb_list_layout.addWidget(empty)
            self._kb_list_layout.addStretch()
            self._kb_show_placeholder()
            return

        active_bg = "#1E3A5F" if dark else "#DBEAFE"
        active_fg = "#60A5FA" if dark else "#1D4ED8"
        normal_fg = "#CBD5E1" if dark else "#334155"
        hover_bg  = "#1E293B" if dark else "#F1F5F9"
        muted_fg  = "#64748B" if dark else "#94A3B8"

        # Seção de arquivos encontrados (nome bate com a busca) — vem antes
        # da lista de demandas: é o caso de uso específico de "lembro que fiz
        # um documento assim, onde ele está?".
        if file_matches:
            files_lbl = QLabel("  ARQUIVOS")
            files_lbl.setStyleSheet(
                f"color: {'#3B82F6' if dark else '#2563EB'}; font-size: 10px;"
                " font-weight: 700; padding: 8px 4px 3px; letter-spacing: 1px;"
            )
            self._kb_list_layout.addWidget(files_lbl)

            for demand_id, filename, file_path in file_matches:
                demand = demand_by_id[demand_id]
                icon_char = DemandFileService.ICON_MAP.get(Path(filename).suffix.lower(), "📄")
                item_frame = QFrame()
                item_frame.setCursor(Qt.CursorShape.PointingHandCursor)
                item_frame.setStyleSheet(
                    "QFrame { background: transparent; border-radius: 6px; }"
                    f"QFrame:hover {{ background: {hover_bg}; }}"
                )
                il = QVBoxLayout(item_frame)
                il.setContentsMargins(8, 5, 8, 5)
                il.setSpacing(1)
                name_lbl = QLabel(f"{icon_char} " + _highlight_html(filename, search_text, dark))
                name_lbl.setWordWrap(True)
                name_lbl.setStyleSheet(f"color: {normal_fg}; font-size: 13px; background: transparent;")
                il.addWidget(name_lbl)
                sub_lbl = QLabel(f"em: {demand.title}")
                sub_lbl.setWordWrap(True)
                sub_lbl.setStyleSheet(f"color: {muted_fg}; font-size: 11px; background: transparent;")
                il.addWidget(sub_lbl)
                item_frame.mousePressEvent = lambda _, demand=demand: self._kb_select_demand(demand)
                item_frame.mouseDoubleClickEvent = (
                    lambda _, demand=demand, fp=file_path: self._open_demand_detail(demand, reveal_file_path=fp)
                )
                self._kb_list_layout.addWidget(item_frame)

        if not articles:
            self._kb_list_layout.addStretch()
            first_file_demand = demand_by_id[file_matches[0][0]]
            self._kb_select_demand(first_file_demand)
            return

        # Group by category
        for cat, grp in groupby(articles, key=lambda d: d.category):
            cat_items = list(grp)

            cat_lbl = QLabel(f"  {cat.upper()}")
            cat_lbl.setStyleSheet(
                f"color: {'#3B82F6' if dark else '#2563EB'}; font-size: 10px;"
                " font-weight: 700; padding: 8px 4px 3px; letter-spacing: 1px;"
            )
            self._kb_list_layout.addWidget(cat_lbl)

            for d in cat_items:
                selected = d.id == self._kb_selected_id
                item_frame = QFrame()
                item_frame.setObjectName(f"kb_item_{d.id}")
                item_frame.setCursor(Qt.CursorShape.PointingHandCursor)
                item_frame.setStyleSheet(
                    f"QFrame {{ background: {active_bg if selected else 'transparent'};"
                    f" border-radius: 6px; }}"
                    f"QFrame:hover {{ background: {hover_bg}; }}"
                )
                il = QVBoxLayout(item_frame)
                il.setContentsMargins(8, 5, 8, 5)
                il.setSpacing(0)
                item_lbl = QLabel(_highlight_html(d.title, search_text, dark))
                item_lbl.setWordWrap(True)
                item_lbl.setObjectName(f"kb_lbl_{d.id}")
                item_lbl.setStyleSheet(
                    f"color: {active_fg if selected else normal_fg}; font-size: 13px;"
                    f" font-weight: {'600' if selected else 'normal'}; background: transparent;"
                )
                il.addWidget(item_lbl)
                item_frame.mousePressEvent = lambda _, demand=d: self._kb_select_demand(demand)
                item_frame.mouseDoubleClickEvent = lambda _, demand=d: self._open_demand_detail(demand)
                self._kb_list_layout.addWidget(item_frame)

        self._kb_list_layout.addStretch()

        # Auto-select: keep existing selection or pick first
        sel = next((d for d in articles if d.id == self._kb_selected_id), None)
        if sel is None:
            self._kb_select_demand(articles[0])
        else:
            self._kb_select_demand(sel)

    def _kb_swap_content(self, new_widget: QWidget):
        """Replace right-panel content immediately (no deleteLater overlap)."""
        if self._kb_content is not None:
            self._kb_content.setParent(None)  # synchronous removal
        self._kb_content = new_widget
        self._kb_right_layout.addWidget(new_widget, 1)

    def _kb_show_placeholder(self):
        ph = QWidget()
        v = QVBoxLayout(ph)
        lbl = QLabel("Selecione um item para visualizar")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 14px;")
        v.addStretch()
        v.addWidget(lbl)
        v.addStretch()
        self._kb_swap_content(ph)

    def _kb_select_demand(self, demand):
        dark = self._dark
        self._kb_selected_id = demand.id

        # Sync selection highlight on left panel items
        active_bg = "#1E3A5F" if dark else "#DBEAFE"
        active_fg = "#60A5FA" if dark else "#1D4ED8"
        normal_fg = "#CBD5E1" if dark else "#334155"
        hover_bg  = "#1E293B" if dark else "#F1F5F9"
        for frame in self._kb_list_body.findChildren(QFrame):
            name = frame.objectName()
            if not name.startswith("kb_item_"):
                continue
            try:
                is_sel = int(name.split("_")[-1]) == demand.id
            except ValueError:
                continue
            frame.setStyleSheet(
                f"QFrame {{ background: {active_bg if is_sel else 'transparent'};"
                f" border-radius: 6px; }}"
                f"QFrame:hover {{ background: {hover_bg}; }}"
            )
            lbl = frame.findChild(QLabel)
            if lbl:
                lbl.setStyleSheet(
                    f"color: {active_fg if is_sel else normal_fg}; font-size: 13px;"
                    f" font-weight: {'600' if is_sel else 'normal'}; background: transparent;"
                )

        # Load full demand (with notes)
        full = self._uc.get(demand.id) or demand

        # Build new content widget (swap replaces old one synchronously)
        content = QWidget()
        v = QVBoxLayout(content)
        v.setContentsMargins(28, 16, 28, 16)
        v.setSpacing(10)

        # Header: category badge + completion date
        top_row = QHBoxLayout()
        cat_badge = BadgeLabel(full.category, "#DBEAFE", "#2563EB")
        top_row.addWidget(cat_badge)
        date_lbl = QLabel(full.last_activity.strftime("Concluída em %d/%m/%Y"))
        date_lbl.setStyleSheet(f"color: {'#64748B' if dark else '#9CA3AF'}; font-size: 12px;")
        top_row.addWidget(date_lbl)
        top_row.addStretch()
        if full.real_hours > 0:
            h_lbl = QLabel(f"{full.real_hours:.1f}h trabalhadas")
            h_lbl.setStyleSheet(f"color: {'#94A3B8' if dark else '#64748B'}; font-size: 12px;")
            top_row.addWidget(h_lbl)
        v.addLayout(top_row)

        # Title
        title_lbl = QLabel(full.title)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("font-size: 22px; font-weight: 700;")
        v.addWidget(title_lbl)

        # Meta
        meta_parts = []
        if full.responsible:
            meta_parts.append(f"Responsável: {full.responsible}")
        meta_parts.append(f"Prazo: {full.deadline.strftime('%d/%m/%Y')}")
        if full.client:
            meta_parts.append(f"Cliente: {full.client}")
        meta_lbl = QLabel("  ·  ".join(meta_parts))
        meta_lbl.setStyleSheet(f"color: {'#64748B' if dark else '#9CA3AF'}; font-size: 12px;")
        v.addWidget(meta_lbl)

        # Tags
        if full.tags:
            tags_row = QHBoxLayout()
            for t in full.tags:
                tl = QLabel(f"#{t}")
                tl.setStyleSheet(
                    f"background: {'#334155' if dark else '#F1F5F9'};"
                    f" color: {'#94A3B8' if dark else '#64748B'};"
                    " border-radius: 10px; padding: 2px 10px; font-size: 11px;"
                )
                tags_row.addWidget(tl)
            tags_row.addStretch()
            v.addLayout(tags_row)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {'#334155' if dark else '#E2E8F0'};")
        v.addWidget(sep)

        # Notes viewer (read-only rich text)
        notes_view = QTextEdit()
        notes_view.setReadOnly(True)
        notes_view.setFrameShape(QFrame.Shape.NoFrame)
        notes_view.setStyleSheet(
            f"QTextEdit {{ background: transparent;"
            f" color: {'#CBD5E1' if dark else '#1E293B'};"
            f" font-size: 14px; border: none; }}"
        )
        if full.notes and full.notes.strip():
            notes_view.setHtml(full.notes)
        elif full.description:
            notes_view.setPlainText(full.description)
        else:
            notes_view.setPlainText("Sem notas ou descrição registradas.")
        kb_query = self._kb_search.text().strip()
        if kb_query:
            highlight_matches_in_text_edit(notes_view, kb_query, dark)
        v.addWidget(notes_view, 1)

        # Open button
        btn_open = QPushButton("Abrir Detalhes")
        btn_open.setFixedHeight(34)
        btn_open.setStyleSheet(
            "QPushButton { background: #3B82F6; color: white; border: none;"
            " border-radius: 6px; padding: 0 16px; font-size: 13px; font-weight: 600; }"
            "QPushButton:hover { background: #2563EB; }"
        )
        btn_open.clicked.connect(lambda: self._open_demand_detail(full))
        bottom = QHBoxLayout()
        bottom.addStretch()
        bottom.addWidget(btn_open)
        v.addLayout(bottom)

        self._kb_swap_content(content)

    # ── Navigation ────────────────────────────────────────────────────────────

    def _show_view(self, view_key: str):
        if self._current_view == "planning" and view_key != "planning":
            self._flush_planning_history()
        if self._current_view == "demands" and view_key != "demands":
            # Cancela qualquer fade pendente/em andamento ao sair da aba.
            self._demands_fade_debounce.stop()
            if self._demands_fade_anim is not None:
                self._demands_fade_anim.stop()
                self._demands_fade_anim = None
            self._demands_fade_overlay.hide()
        for demand_id, frame in list(self._detail_windows.items()):
            try:
                if frame.isVisible():
                    frame.hide()
                    self._add_demand_pill(demand_id, frame._title)
            except RuntimeError:
                pass
        self._current_view = view_key

        for k, v in self._views.items():
            v.setVisible(k == view_key)
        if view_key == "reports":
            # Reposiciona sem animar (não é uma troca de período, é só a
            # aba aparecendo) — cobre tanto a primeira vez que a aba é
            # aberta na sessão (antes disso o botão nunca teve geometria
            # real) quanto o caso raro de o layout ter mudado enquanto a
            # aba estava escondida.
            QTimer.singleShot(0, lambda: self._move_period_indicator(animate=False))

        for k, btn in self._nav_buttons.items():
            btn.setProperty("active", k == view_key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        for k, wrap in self._nav_wrappers.items():
            wrap.set_active(k == view_key)
        self._refresh_nav_icons()

        titles = {
            "dashboard": "Dashboard",
            "demands":   "Demandas",
            "kanban":    "Kanban",
            "calendar":  "Calendário",
            "reports":   "Horas Trabalhadas",
            "planning":  "Planejamento",
            "knowledge": "Base de Conhecimento",
        }
        self.page_title.setText(titles.get(view_key, ""))
        # Só refaz o conteúdo se essa aba nunca foi carregada ainda, ou se
        # ficou "suja" (algo mudou enquanto o usuário estava em outra aba
        # e o refresh em segundo plano ainda não chegou nela — ver
        # _mark_data_changed) — senão, o conteúdo já está em dia (foi
        # montado no pré-carregamento inicial ou atualizado em segundo
        # plano depois da última mudança) e a troca de aba é só
        # mostrar/esconder, instantânea. Antes, TODA troca de aba refazia
        # o conteúdo do zero, e dava pra notar a lista "recarregando" toda
        # vez que se voltava pra ela.
        if view_key not in self._views_loaded or view_key in self._views_dirty:
            self._refresh_view(view_key)

    def _refresh_view(self, view_key: str = None):
        key = view_key or self._current_view
        if key == "dashboard":  self._refresh_dashboard()
        elif key == "demands":  self._refresh_demands()
        elif key == "kanban":   self._refresh_kanban()
        elif key == "planning": self._refresh_planning()
        elif key == "reports":  self._refresh_reports()
        elif key == "knowledge":self._refresh_knowledge()
        self._views_loaded.add(key)
        self._views_dirty.discard(key)
        self._refresh_alert_count()

    def _mark_data_changed(self):
        """Chamado sempre que alguma criação/edição/exclusão acontece (nova
        demanda, apontamento de horas, ajuste de planejamento, milestone,
        etc.) — em vez de só atualizar a aba que está na tela agora
        (quem chamou isso já cuidou disso separadamente, com seu próprio
        _refresh_view/_refresh_X síncrono, pra reagir na hora), marca
        TODAS AS OUTRAS abas como desatualizadas e agenda uma atualização
        delas em segundo plano — assim, quando o usuário for trocar de
        aba mais tarde, ela já está em dia, sem precisar recarregar na
        hora do clique (o objetivo original desse mecanismo).

        Calendário fica de fora do rastreio (não passa por _refresh_view —
        tem seu próprio refresh, chamado direto por quem edita
        milestone/lembrete) mas os marcadores são atualizados aqui do
        mesmo jeito, por garantia (idempotente, barato).

        Debounced: chamadas rápidas em sequência (ex.: arrastar pra
        ajustar horas no planejamento, gerando vários eventos seguidos)
        só disparam UM ciclo de atualização em segundo plano, depois que
        as mudanças pararem por 400ms — não uma leva inteira por evento."""
        for key in ("dashboard", "demands", "kanban", "reports", "planning", "knowledge"):
            if key != self._current_view:
                self._views_dirty.add(key)
        try:
            self._refresh_calendar_marks()
        except RuntimeError:
            pass
        self._bg_refresh_timer.start()

    def _refresh_dirty_views_in_background(self):
        """Processa self._views_dirty aos poucos (uma aba de cada vez, com
        um respiro entre elas, pra não competir tudo junto pelo
        processamento e travar o app bem na hora que o usuário fez a
        ação). Se o usuário trocar pra uma dessas abas antes da vez dela
        chegar aqui, _show_view já cuidou dela na hora e tirou a marca de
        'suja' — o laço relê self._views_dirty A CADA passo (não uma lista
        fixa tirada no início) — se alguma aba for suja de novo NO MEIO do
        processamento (ex.: trocar de tema bem nessa hora), ela ainda é
        pega antes do laço parar, em vez de ficar 'presa suja' até a
        próxima mudança de dado vir reativar tudo."""
        order = ["dashboard", "demands", "kanban", "reports", "planning", "knowledge"]

        def _run_next():
            remaining = [k for k in order if k in self._views_dirty]
            if not remaining:
                return
            key = remaining[0]
            try:
                self._refresh_view(key)   # já tira de _views_dirty, se der certo
            except RuntimeError:
                return  # janela já foi fechada nesse meio tempo
            except Exception:
                logger.exception("Falha ao atualizar aba '%s' em segundo plano", key)
                self._views_dirty.discard(key)  # não trava pra sempre numa aba que sempre falha
            QTimer.singleShot(250, _run_next)

        _run_next()

    def _refresh_alert_count(self):
        alerts = self._uc.get_alerts()
        due    = self._uc.get_due_reminders()
        n = len(alerts) + len(due)
        self._apply_btn_text(self.alert_btn, f"   {n} Alerta{'s' if n != 1 else ''}")
        if self._sidebar_collapsed:
            self.alert_btn.setToolTip(self.alert_btn.property("_full_text").strip())
        self.alert_btn.setStyleSheet(
            "background: #FEE2E2; color: #DC2626; font-weight: 600;" if n > 0 else ""
        )

    # ── Dialogs ───────────────────────────────────────────────────────────────

    def _client_suggestions(self) -> list:
        demands = self._uc.list_all()
        seen, result = set(), []
        for d in demands:
            v = (d.client or "").strip()
            if v and v not in seen:
                seen.add(v)
                result.append(v)
        return sorted(result, key=str.casefold)

    def _open_new_demand(self):
        dlg = DemandFormDialog(dark=self._dark, ai_service=self._ai,
                               clients=self._client_suggestions(), parent=self)
        if dlg.exec() and dlg.result_demand:
            data = dlg.result_demand
            d = self._uc.create(**data)
            if self._fs:
                self._fs.demand_root(d.id, d.title)   # cria pasta imediatamente
            self._refresh_view()
            self._mark_data_changed()
            self.statusBar().showMessage("Demanda criada com sucesso!", 3000)
            show_toast(self, "Demanda criada com sucesso!", kind="success", dark=self._dark)

    def _restore_open_demands(self):
        """Reabre as demandas que estavam abertas (janela flutuante ou
        minimizada em pílula) da última vez que o app foi fechado — ver
        closeEvent, que grava a lista. Reabre já minimizada (em pílula),
        não como janela flutuante ocupando a tela — quem quiser vê-la de
        novo clica na pílula pra restaurar."""
        _s = QSettings("DemandFlow", "DemandFlow")
        raw = _s.value("open_demands", "", type=str)
        if not raw:
            return
        try:
            ids = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return
        for demand_id in ids:
            try:
                demand = self._uc.get(int(demand_id))
            except (TypeError, ValueError):
                continue
            if demand:
                self._open_demand_detail(demand, start_minimized=True)

    def _open_demand_detail(self, demand: Demand, open_worklogs: bool = False, reveal_file_path: str = None,
                             start_minimized: bool = False):
        if demand.id in self._detail_windows:
            try:
                self._restore_demand_window(demand.id)
                if open_worklogs:
                    self._detail_windows[demand.id]._dlg.open_worklogs_tab()
                elif reveal_file_path:
                    self._detail_windows[demand.id]._dlg.open_files_tab(reveal_file_path)
                return
            except RuntimeError:
                del self._detail_windows[demand.id]

        full = self._uc.get(demand.id)
        if not full:
            return

        dlg = DemandDetailDialog(
            full, self._uc, self._fs, self._ai, self._dark,
            parent=None
        )
        dlg.demand_updated.connect(lambda d: (self._refresh_view(), self._mark_data_changed()))
        dlg.demand_deleted.connect(lambda id: (self._uc.delete(id), self._refresh_view(), self._mark_data_changed()))
        dlg.edit_requested.connect(self._open_edit_demand)
        dlg.calendar_refresh.connect(self._refresh_calendar_marks)

        if open_worklogs:
            dlg.open_worklogs_tab()
        elif reveal_file_path:
            dlg.open_files_tab(reveal_file_path)

        n   = len(self._detail_windows)
        w, h = 960, 700
        pw  = max(self.content_area.width(),  w + 60)
        ph  = max(self.content_area.height(), h + 60)
        x   = max(0, min((pw - w) // 2 + n * 30, pw - w))
        y   = max(0, min((ph - h) // 2 + n * 30, ph - h))

        frame = _DemandFrame(demand.id, demand.title, dlg, self._dark, parent=self.content_area)
        frame.closed.connect(self._on_frame_closed)
        frame.minimized.connect(self._on_frame_minimized)
        frame._original_geom = (x, y, w, h)
        self._detail_windows[demand.id] = frame

        if start_minimized:
            # Usado ao restaurar demandas que já estavam minimizadas quando
            # o app foi fechado (ver _restore_open_demands) — a janela nunca
            # chega a aparecer, vai direto pra pílula. Sem isso, dava pra ver
            # a janela inteira abrir e só depois encolher, mesmo ela nunca
            # tendo sido de fato "aberta" pelo usuário nessa sessão.
            frame.resize(w, h)
            frame.move(x, y)
            frame._pre_minimize_geom = frame.geometry()
            self._add_demand_pill(demand.id, frame._title)
        else:
            frame.resize(w, h)
            frame.move(x, y)
            frame.show()
            frame.raise_()

    def _on_frame_closed(self, demand_id: int):
        self._detail_windows.pop(demand_id, None)
        self._remove_demand_pill(demand_id)

    def _on_frame_minimized(self, demand_id: int):
        frame = self._detail_windows.get(demand_id)
        if not frame:
            return
        # Cria a pílula JÁ (antes de esconder a janela) pra saber exatamente
        # onde ela vai ficar na tela — a janela encolhe animada até esse
        # ponto, e só desaparece quando a animação termina, dando a sensação
        # de "descer pra pílula" em vez de simplesmente sumir.
        self._add_demand_pill(demand_id, frame._title)
        # A pílula acabou de entrar no layout — sua posição/tamanho ainda não
        # foram recalculados nesse instante (Qt só processa o pedido de
        # relayout de verdade no próximo passo do loop de eventos; nem
        # layout.activate() sozinho resolve, é a hierarquia INTEIRA até a
        # barra de título que precisa assentar). Sem isso, a animação mirava
        # numa posição antiga/errada — confirmado comparando a posição antes
        # e depois desse processEvents() com uma segunda pílula já existente.
        QApplication.processEvents()
        pill = self._demand_pills.get(demand_id)
        parent = frame.parentWidget()
        if pill is None or parent is None:
            frame.hide()
            return

        target_local = parent.mapFromGlobal(pill.mapToGlobal(QPoint(0, 0)))
        target_rect = QRect(target_local, pill.size())
        frame._pre_minimize_geom = frame.geometry()

        def _after_shrink():
            try:
                frame.hide()
                # Restaura a geometria "de verdade" em silêncio (já
                # escondida, sem efeito visual) — senão, ao restaurar depois,
                # a animação de crescer partiria do tamanho minúsculo da
                # pílula achando que esse É o tamanho normal da janela.
                if frame._pre_minimize_geom is not None:
                    frame.setGeometry(frame._pre_minimize_geom)
            except RuntimeError:
                pass  # a janela foi fechada/destruída no meio da animação

        frame._animate_geometry_to(target_rect, duration=180, on_finished=_after_shrink)

    def _add_demand_pill(self, demand_id: int, title: str):
        if demand_id in self._demand_pills:
            return
        dark  = self._dark
        # O número do chamado ServiceNow (ex.: "T2DMND0055860 - ") sozinho já
        # consome quase todo o espaço de 18 caracteres da pill, sem sobrar
        # nada do título de verdade — mostra só o resto (a tooltip completa,
        # com o número, continua disponível no hover).
        display_title = title
        sn_number = _servicenow_number(title)
        if sn_number:
            rest = title[len(sn_number):].lstrip(" -–—:")
            if rest:
                display_title = rest
        short = (display_title[:18] + "…") if len(display_title) > 18 else display_title

        bg     = "#0F172A" if dark else "#F8FAFC"   # tom levemente recuado do header
        bg_hov = "#1E293B" if dark else "#F1F5F9"
        fg     = "#CBD5E1" if dark else "#334155"
        brd    = "#334155" if dark else "#E2E8F0"

        # objectName único por demand_id evita que o Qt confunda seletores
        # ao avaliar múltiplas pills simultâneas com o mesmo nome.
        pill_name = f"dp_{demand_id}"
        wrap = QFrame()
        wrap.setObjectName(pill_name)
        wrap.setFixedHeight(30)
        wrap.setMaximumWidth(210)

        def _pill_ss(bg_val, brd_val):
            return (
                f"QFrame#{pill_name} {{"
                f" background: {bg_val};"
                f" border: 1px solid {brd_val};"
                f" border-bottom-width: 0px;"
                f" border-top-left-radius: 8px;"
                f" border-top-right-radius: 8px; }}"
            )

        wrap.setStyleSheet(_pill_ss(bg, brd))
        wrap.enterEvent = lambda _e, w=wrap: w.setStyleSheet(_pill_ss(bg_hov, "#3B82F6"))
        wrap.leaveEvent = lambda _e, w=wrap: w.setStyleSheet(_pill_ss(bg, brd))

        hl = QHBoxLayout(wrap)
        hl.setContentsMargins(2, 0, 2, 0)
        hl.setSpacing(0)

        restore_btn = QPushButton(f" {short}")
        restore_btn.setFlat(True)
        restore_btn.setToolTip(title)
        restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        restore_btn.setIcon(qta.icon("fa6s.window-restore", color="#94A3B8"))
        restore_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {fg};"
            f" border: none; padding: 2px 6px; font-size: 12px; }}"
        )
        restore_btn.clicked.connect(lambda: self._restore_demand_window(demand_id))
        # restore_btn ocupa quase a pílula inteira (stretch=1) — é nele que o
        # clique/arraste de verdade acontece. Property + eventFilter (não
        # lambda) pra poder diferenciar "clique" (restaura) de "pressionou e
        # arrastou" (reordena) ANTES do QPushButton decidir se foi clique.
        restore_btn.setProperty("pill_demand_id", demand_id)
        restore_btn.installEventFilter(self)
        hl.addWidget(restore_btn, 1)

        close_btn = QPushButton()
        close_btn.setFlat(True)
        close_btn.setFixedSize(18, 18)
        close_btn.setToolTip("Fechar")
        close_btn.setCursor(Qt.CursorShape.ArrowCursor)
        close_btn.setIcon(qta.icon("fa6s.xmark", color="#94A3B8"))
        _cb_ss_n = "QPushButton { background: transparent; border: none; border-radius: 9px; }"
        _cb_ss_h = "QPushButton { background: #EF4444;     border: none; border-radius: 9px; }"
        close_btn.setStyleSheet(_cb_ss_n)
        close_btn.enterEvent = lambda _e, b=close_btn: b.setStyleSheet(_cb_ss_h)
        close_btn.leaveEvent = lambda _e, b=close_btn: b.setStyleSheet(_cb_ss_n)
        close_btn.clicked.connect(lambda: self._close_minimized_pill(demand_id))
        hl.addWidget(close_btn)

        self._demand_pills[demand_id] = wrap
        self._demand_pills_layout.addWidget(wrap)

    def _close_minimized_pill(self, demand_id: int):
        frame = self._detail_windows.get(demand_id)
        if frame:
            frame.close()   # closeEvent -> closed signal -> _on_frame_closed limpa tudo
        else:
            self._remove_demand_pill(demand_id)

    def _remove_demand_pill(self, demand_id: int):
        pill = self._demand_pills.pop(demand_id, None)
        if pill:
            pill.setParent(None)
            pill.deleteLater()

    def _restore_demand_window(self, demand_id: int):
        frame = self._detail_windows.get(demand_id)
        if not frame:
            return
        try:
            pill = self._demand_pills.get(demand_id)
            parent = frame.parentWidget()
            target_geom = frame._pre_minimize_geom or frame.geometry()
            if pill is not None and parent is not None:
                # Começa exatamente do tamanho/posição da pílula (mesmo
                # ponto de partida do encolher, ao contrário) — sem isso
                # ficaria um "pulo" visível entre onde a pílula estava e
                # onde a janela aparece antes de crescer.
                start_local = parent.mapFromGlobal(pill.mapToGlobal(QPoint(0, 0)))
                frame.setGeometry(QRect(start_local, pill.size()))
            self._remove_demand_pill(demand_id)
            frame.show()
            frame.raise_()
            frame._animate_geometry_to(target_geom, duration=180)
        except RuntimeError:
            self._detail_windows.pop(demand_id, None)
            self._remove_demand_pill(demand_id)

    def _open_edit_demand(self, demand: Demand):
        dlg = DemandFormDialog(demand, self._dark, self._ai,
                               clients=self._client_suggestions(), parent=self)
        if dlg.exec() and dlg.result_demand:
            old_title = demand.title  # guarda título antigo antes de salvar
            saved = self._uc.update(dlg.result_demand)
            # Renomeia a pasta se o título mudou
            if self._fs and saved.title != old_title:
                self._fs.rename_demand_folder(demand.id, saved.title)
            # Atualiza a janela de detalhes já aberta (se houver) — senão ela
            # continua com o título antigo e, ao mover/criar arquivos depois,
            # recria por engano a pasta que acabou de ser renomeada.
            frame = self._detail_windows.get(demand.id)
            if frame:
                try:
                    frame._dlg.refresh_demand(saved)
                except RuntimeError:
                    pass
            self._refresh_view()
            self._mark_data_changed()
            self.statusBar().showMessage("Demanda atualizada!", 3000)
            show_toast(self, "Demanda atualizada!", kind="success", dark=self._dark)

    def _open_worklog_dialog(self, demand_id: int):
        demand = self._uc.get(demand_id)
        if not demand:
            return
        dlg = WorkLogDialog(demand, self._uc, self._dark, parent=self)
        dlg.logs_changed.connect(lambda: (self._refresh_view(), self._mark_data_changed()))
        dlg.show()

    def _show_alerts(self):
        alerts = self._uc.get_alerts()
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Alertas ({len(alerts)})")
        dlg.setMinimumWidth(520)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(10)

        hdr = QLabel(f"{len(alerts)} alerta{'s' if len(alerts) != 1 else ''} ativos")
        hdr.setStyleSheet("font-size: 18px; font-weight: 700;")
        v.addWidget(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        cont = QWidget()
        cl = QVBoxLayout(cont)
        cl.setSpacing(8)

        if not alerts:
            cl.addWidget(QLabel("Nenhum alerta no momento."))
        else:
            for a in alerts:
                d = a["demand"]
                frame = QFrame()
                frame.setStyleSheet(f"background: {'#0F172A' if self._dark else '#F8FAFC'}; border-radius: 8px;")
                frame.setCursor(Qt.CursorShape.PointingHandCursor)
                fl = QVBoxLayout(frame)
                fl.setContentsMargins(14, 10, 14, 10)
                title = QLabel(d.title)
                title.setStyleSheet("font-weight: 600; font-size: 13px;")
                msg   = QLabel(a["msg"])
                color = "#DC2626" if a["type"] == "overdue" else "#D97706" if a["type"] == "inactive" else "#7C3AED"
                msg.setStyleSheet(f"color: {color}; font-size: 12px;")
                fl.addWidget(title)
                fl.addWidget(msg)
                #frame.mousePressEvent = lambda ev, demand=d: (dlg.accept(), self._open_demand_detail(demand))
                def open_demand(event, demand=d):
                    dlg.accept()
                    self._open_demand_detail(demand)

                frame.mousePressEvent = open_demand

                cl.addWidget(frame)
        due_reminders = self._uc.get_due_reminders()
        for r in due_reminders:
            frame = QFrame()
            frame.setStyleSheet(f"background: {'#0F172A' if self._dark else '#FEF3C7'}; border-radius: 8px;")
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(14, 10, 14, 10)
            title = QLabel(r.title)
            title.setStyleSheet("font-weight: 600; font-size: 13px; color: #D97706;")
            msg = QLabel(f"Lembrete para {r.remind_at.strftime('%d/%m/%Y')}" + (f" — {r.note}" if r.note else ""))
            msg.setStyleSheet("color: #D97706; font-size: 12px;")
            fl.addWidget(title)
            fl.addWidget(msg)
            cl.addWidget(frame)

        cl.addStretch()
        scroll.setWidget(cont)
        v.addWidget(scroll)

        close = QPushButton("Fechar")
        close.setObjectName("btn_primary")
        close.clicked.connect(dlg.accept)
        v.addWidget(close)
        dlg.exec()

    def _show_assistant(self):
        if self._assistant_dialog is None:
            self._assistant_dialog = AssistantDialog(
                self._uc,
                self._dark,
                parent=self
            )
            self._assistant_dialog.ai_service_changed.connect(self._on_ai_service_changed)

        self._assistant_dialog.show()
        self._assistant_dialog.raise_()
        self._assistant_dialog.activateWindow()

    def _on_ai_service_changed(self, new_service):
        self._ai = new_service

    # ── Search ─────────────────────────────────────────────────────────────────

    def _on_search(self, text: str):
        if self._current_view == "demands":
            self._refresh_demands()

    # ── Theme ──────────────────────────────────────────────────────────────────

    def _toggle_theme(self):
        self._dark = not self._dark
        QSettings("DemandFlow", "DemandFlow").setValue("dark_mode", self._dark)
        self._apply_theme()
        self._refresh_icons()
        self._preview_panel.set_dark(self._dark)
        for frame in list(self._detail_windows.values()):
            try:
                frame.set_dark(self._dark)
                frame._dlg.set_dark(self._dark)
            except RuntimeError:
                pass
        self._refresh_view()
        self._refresh_demand_pills_theme()
        # Todas as abas têm cor calculada e "gravada" nos widgets no
        # momento em que são montadas (não reagem sozinhas a troca de
        # tema) — então, além da atual (já refeita acima), as outras
        # precisam ser marcadas como desatualizadas pra serem refeitas em
        # segundo plano, senão ficam com as cores do tema antigo até
        # alguma mudança de dado forçar uma atualização nelas.
        self._mark_data_changed()

    def _refresh_demand_pills_theme(self):
        """As pills de demandas minimizadas (barra de abas com nome+X) têm a
        cor calculada uma vez, na criação — ao trocar de tema, precisam ser
        recriadas, senão ficam com as cores do tema anterior indefinidamente."""
        for demand_id in list(self._demand_pills.keys()):
            frame = self._detail_windows.get(demand_id)
            if not frame:
                continue
            title = frame._title
            pill = self._demand_pills.pop(demand_id)
            pill.setParent(None)
            pill.deleteLater()
            self._add_demand_pill(demand_id, title)

    def _refresh_icons(self):
        c = "#94A3B8" if self._dark else "#64748B"
        self._collapse_btn.setIcon(qta.icon(
            "fa6s.angles-right" if self._sidebar_collapsed else "fa6s.angles-left", color=c))
        self.alert_btn.setIcon(qta.icon("fa6s.bell", color=c))
        self._theme_btn.setIcon(qta.icon("fa6s.sun" if self._dark else "fa6s.moon", color=c))
        self._apply_btn_text(self._theme_btn, "  Tema Claro" if self._dark else "  Tema Escuro")
        if self._sidebar_collapsed:
            self._theme_btn.setToolTip(self._theme_btn.property("_full_text").strip())
        self._assist_btn.setIcon(qta.icon("fa6s.robot", color=c))
        self._new_btn.setIcon(qta.icon("fa6s.plus", color="#FFFFFF"))
        if hasattr(self, "_export_pdf_btn"):
            self._export_pdf_btn.setIcon(qta.icon("fa6s.file", color="#FFFFFF"))
        if hasattr(self, "_export_xl_btn"):
            self._export_xl_btn.setIcon(qta.icon("fa6s.table", color=c))
        self._refresh_nav_icons()

    def _refresh_nav_icons(self):
        accent = "#60A5FA" if self._dark else "#3B82F6"
        normal = "#94A3B8" if self._dark else "#64748B"
        for key, btn in self._nav_buttons.items():
            color = accent if key == self._current_view else normal
            btn.setIcon(qta.icon(self._nav_icon_names[key], color=color))

    def _apply_theme(self):
        app = QApplication.instance()
        app.setStyleSheet(get_stylesheet(self._dark))
        # A tooltip preta (fundo transparente via QSS num widget ancestral
        # quebrando a cor de tooltips descendentes) já foi corrigida na
        # origem trocando por WA_NoSystemBackground (ver pills_container em
        # _build_topbar) — setPalette() aqui foi removido porque, com o
        # estilo nativo do Windows, uma paleta customizada faz o Qt abrir
        # mão da pintura nativa de popups (ex.: dropdown de combobox perde
        # cantos arredondados e cor de destaque, fica com visual genérico).

    # ── Auto-update ────────────────────────────────────────────────────────────

    def _build_update_banner(self) -> QFrame:
        banner = QFrame()
        banner.setObjectName("update_banner")
        banner.setFixedHeight(44)
        banner.hide()
        h = QHBoxLayout(banner)
        h.setContentsMargins(12, 4, 12, 4)
        h.setSpacing(10)

        import qtawesome as _qta
        ic = QLabel()
        ic.setPixmap(_qta.icon("fa6s.circle-arrow-up", color="#10B981").pixmap(16, 16))
        h.addWidget(ic)

        self._update_lbl = QLabel()
        self._update_lbl.setObjectName("update_banner_lbl")
        h.addWidget(self._update_lbl, 1)

        self._update_progress = QLabel("")
        self._update_progress.setObjectName("update_banner_lbl")
        self._update_progress.hide()
        h.addWidget(self._update_progress)

        btn = QPushButton("Atualizar")
        btn.setObjectName("btn_primary")
        btn.setAutoDefault(False)
        btn.clicked.connect(self._do_update)
        self._update_btn = btn
        h.addWidget(btn)

        dismiss = QPushButton("Ignorar")
        dismiss.setObjectName("btn_secondary")
        dismiss.setAutoDefault(False)
        dismiss.clicked.connect(banner.hide)
        h.addWidget(dismiss)

        return banner

    def _start_update_check(self):
        self._checker = UpdateChecker(self)
        self._checker.update_available.connect(self._on_update_available)
        self._checker.start()

    def _on_update_available(self, version: str, url: str, notes: str):
        self._update_url = url
        self._update_version = version
        self._update_notes = notes
        self._update_lbl.setText(f"Nova versão <b>{version}</b> disponível")
        self._update_banner.show()

    def _maybe_show_whats_new(self):
        pending = pop_pending_changelog()
        if not pending:
            return
        dlg = WhatsNewDialog(pending.get("version", ""), pending.get("notes", ""),
                             dark=self._dark, parent=self)
        dlg.exec()

    def _do_update(self):
        self._update_btn.setEnabled(False)
        self._update_btn.setText("Baixando...")
        self._update_progress.show()

        self._downloader = UpdateDownloader(self._update_url, self)
        self._downloader.progress.connect(
            lambda p: self._update_progress.setText(
                "Conectando..." if p < 0 else
                "Extraindo..." if p > 100 else f"{p}%"
            )
        )
        self._downloader.ready.connect(self._on_download_ready)
        self._downloader.failed.connect(self._on_download_failed)
        self._downloader.start()

    def _on_download_ready(self, source_dir: str):
        save_pending_changelog(self._update_version, self._update_notes)
        apply_update(source_dir)

    def _on_download_failed(self, error: str):
        self._update_btn.setEnabled(True)
        self._update_btn.setText("Tentar novamente")
        self._update_progress.setText("Falhou — clique em Tentar novamente")
        QMessageBox.warning(
            self,
            "Erro ao baixar atualização",
            f"Não foi possível baixar a atualização:\n\n{error}\n\n"
            "Verifique sua conexão e tente novamente.\n"
            "Se o problema persistir, baixe manualmente em:\n"
            "github.com/julimarmj/DemandFlow/releases",
        )

    # ── Alert Timer ────────────────────────────────────────────────────────────

    def _start_alert_timer(self):
        timer = QTimer(self)
        timer.timeout.connect(self._refresh_alert_count)
        timer.timeout.connect(self._check_date_rollover)
        timer.timeout.connect(self._maybe_check_missing_hours)
        timer.start(60_000)
        self._last_known_date = date.today()
        self._refresh_alert_count()

    def _check_date_rollover(self):
        """Detecta a virada do dia com o app aberto e atualiza tudo que só
        era calculado uma vez na inicialização (cabeçalho, marcações do
        calendário, view atual)."""
        today = date.today()
        if today == self._last_known_date:
            return
        self._last_known_date = today
        self.page_subtitle.setText(_format_date_pt(today))
        self._refresh_calendar_marks()
        self._refresh_view()
        # A virada do dia muda coisas calculadas por data em TODAS as abas
        # (atrasada, inativa, etc.), não só na atual.
        self._mark_data_changed()

    def _maybe_check_missing_hours(self):
        """Mostra o aviso de horas não registradas no dia útil anterior — uma
        vez por dia, a partir das 8h. Assim funciona tanto na abertura do
        programa quanto se ele ficar aberto durante a virada da noite."""
        now = datetime.now()
        if now.hour < 8:
            return
        today = now.date()
        if self._missing_hours_checked_date == today:
            return
        self._missing_hours_checked_date = today
        self._check_missing_hours()

    def closeEvent(self, event):
        _s = QSettings("DemandFlow", "DemandFlow")
        _s.setValue("window_geometry", self.saveGeometry())
        # Demandas abertas (janela flutuante OU minimizada em pílula — as
        # duas continuam em _detail_windows, só a minimizada fica escondida)
        # na próxima abertura do app. JSON em vez de gravar a lista direto
        # no QSettings: evita depender de como o backend (registro do
        # Windows) serializa/desserializa listas de int.
        _s.setValue("open_demands", json.dumps(list(self._detail_windows.keys())))
        event.accept()

    def changeEvent(self, event):
        super().changeEvent(event)
        # No Windows, a transição maximizado <-> restaurado às vezes não
        # repinta o conteúdo por conta própria (sobretudo dentro de um
        # QScrollArea, caso do Dashboard) — fica com o layout do tamanho
        # anterior "grudado" até algum outro evento (trocar de aba, rolar,
        # redimensionar de novo) forçar a atualização. QTimer.singleShot(0,
        # ...) força esse relayout/repaint logo depois que o próprio evento
        # de mudança de estado termina de ser processado.
        if event.type() == QEvent.Type.WindowStateChange:
            QTimer.singleShot(0, self._force_current_view_relayout)

    def _force_current_view_relayout(self):
        view = self._views.get(self._current_view)
        if view is not None:
            view.updateGeometry()
            view.update()
        central = self.centralWidget()
        if central is not None:
            central.updateGeometry()
        self.update()
