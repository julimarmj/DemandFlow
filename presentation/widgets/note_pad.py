"""
NotePad — editor de texto rico estilo Word integrado ao DemandFlow.
Inclui toolbar de formatação, spell-check e reescrita por IA (seleção-aware).
"""
import html as _html

import qtawesome as qta
from PyQt6.QtWidgets import (
    QWidget, QFrame, QHBoxLayout, QVBoxLayout, QGridLayout,
    QPushButton, QComboBox, QColorDialog, QLabel,
    QApplication, QFileDialog, QLineEdit, QGraphicsDropShadowEffect,
    QListWidget, QListWidgetItem, QSplitter, QScrollBar, QTextEdit,
    QDialog, QSpinBox, QMenu,
)
from PyQt6.QtGui import (
    QTextCharFormat, QTextListFormat, QColor, QFont, QTextCursor,
    QPainter, QBitmap, QTextBlockFormat, QFontMetrics, QBrush,
    QTextTableFormat, QTextFrameFormat,
)
from PyQt6.QtCore import (
    Qt, QTimer, pyqtSignal, QPoint, QEvent, QSize, QRect,
    QVariantAnimation, QEasingCurve,
)

from presentation.widgets.spell_check import SpellCheckTextEdit

# (size_pt, margin_top, margin_bottom)
_HEADING_STYLES = {1: (22, 14, 6), 2: (16, 10, 4), 3: (13, 8, 2)}


# ── Toolbar de formatação ─────────────────────────────────────────────────────

class _Sep(QFrame):
    """Separador vertical entre grupos da toolbar — cor adaptada ao tema
    (antes era um cinza fixo que, no escuro, saía IDÊNTICO à cor dos
    ícones ao redor, sumindo como divisória) e com uma margem horizontal
    própria, dando mais respiro entre os grupos sem precisar espaçar os
    botões DENTRO de um mesmo grupo."""
    def __init__(self, dark: bool = False, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedWidth(1)
        color = "#334155" if dark else "#E2E8F0"
        self.setStyleSheet(f"background-color: {color}; margin: 5px 6px;")


class _ToolBtn(QPushButton):
    def __init__(self, icon_name: str, tooltip: str, checkable=False, dark=False, parent=None):
        super().__init__(parent)
        ic_color   = "#94A3B8" if dark else "#475569"
        hover_bg   = "#1E3A5F" if dark else "#E2E8F0"
        checked_bg = "#1E3A5F" if dark else "#DBEAFE"
        self.setIcon(qta.icon(icon_name, color=ic_color))
        self.setToolTip(tooltip)
        self.setFixedSize(28, 28)
        self.setCheckable(checkable)
        self.setAutoDefault(False)
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none; border-radius: 5px; padding: 2px;
            }}
            QPushButton:hover {{ background: {hover_bg}; }}
            QPushButton:checked {{ background: {checked_bg}; border: 1px solid #3B82F6; }}
        """)


class _ColorSwatchPopup(QWidget):
    """Paleta rápida de cores + "Mais cores..." — some ao clicar na seta ao
    lado dos botões de cor do texto/destaque, em vez de abrir direto o
    seletor completo (QColorDialog), que agora só aparece se a paleta
    rápida não tiver a cor desejada."""
    color_picked          = pyqtSignal(QColor)
    more_colors_requested = pyqtSignal()

    def __init__(self, colors: list, dark: bool, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        bg  = "#1E293B" if dark else "#FFFFFF"
        brd = "#334155" if dark else "#E2E8F0"
        self.setStyleSheet(f"QWidget {{ background:{bg}; border:1px solid {brd}; border-radius:8px; }}")

        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(6)
        cols = 6
        for i, c in enumerate(colors):
            btn = QPushButton()
            btn.setFixedSize(22, 22)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(c)
            btn.setStyleSheet(
                f"QPushButton {{ background:{c}; border:1px solid rgba(100,116,139,90); border-radius:4px; }}"
                f"QPushButton:hover {{ border:2px solid #3B82F6; }}"
            )
            btn.clicked.connect(lambda _, col=c: self._pick(QColor(col)))
            grid.addWidget(btn, i // cols, i % cols)
        v.addLayout(grid)

        more_btn = QPushButton("Mais cores...")
        more_btn.setAutoDefault(False)
        more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        fg = "#94A3B8" if dark else "#3B82F6"
        more_btn.setStyleSheet(f"""
            QPushButton {{
                background:transparent; border:none; color:{fg};
                font-size:11px; font-weight:600; text-align:left; padding:2px 0;
            }}
            QPushButton:hover {{ text-decoration:underline; }}
        """)
        more_btn.clicked.connect(self._more)
        v.addWidget(more_btn)

    def _pick(self, color: QColor):
        self.color_picked.emit(color)
        self.close()

    def _more(self):
        self.more_colors_requested.emit()
        self.close()


class _ColorSplitButton(QWidget):
    """Botão principal (aplica a cor atual na seleção com 1 clique) + seta
    estreita do lado (abre a paleta rápida / "Mais cores..."). Antes, o
    único jeito de aplicar QUALQUER cor era abrir o QColorDialog toda vez,
    mesmo pra repetir a última cor usada."""
    color_applied = pyqtSignal(QColor)   # clique no botão principal
    color_changed = pyqtSignal(QColor)   # escolhida na paleta ou no "Mais cores..."

    def __init__(self, icon_name: str, tooltip: str, initial_color: QColor,
                 palette_colors: list, dark: bool = False, parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self._color     = initial_color
        self._palette   = palette_colors
        self._dark      = dark

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(1)

        self._main_btn = QPushButton()
        self._main_btn.setFixedSize(24, 28)
        self._main_btn.setToolTip(tooltip)
        self._main_btn.setAutoDefault(False)
        self._main_btn.clicked.connect(lambda: self.color_applied.emit(self._color))
        row.addWidget(self._main_btn)

        self._arrow_btn = QPushButton()
        self._arrow_btn.setIcon(qta.icon("fa6s.chevron-down", color="#94A3B8" if dark else "#64748B"))
        self._arrow_btn.setIconSize(QSize(8, 8))
        self._arrow_btn.setFixedSize(14, 28)
        self._arrow_btn.setToolTip("Mais cores")
        self._arrow_btn.setAutoDefault(False)
        self._arrow_btn.clicked.connect(self._show_popup)
        row.addWidget(self._arrow_btn)

        self._apply_style()

    def set_color(self, color: QColor):
        self._color = color
        self._apply_style()

    def _apply_style(self):
        hover_bg = "#334155" if self._dark else "#E2E8F0"
        self._main_btn.setIcon(qta.icon(self._icon_name, color="#94A3B8" if self._dark else "#475569"))
        # Faixa colorida embaixo do ícone indica a cor/destaque atual — mesma
        # ideia do "A_" sublinhado de cor do Word, adaptada pra ícone.
        self._main_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none;
                border-bottom: 3px solid {self._color.name()};
                border-top-left-radius: 5px; border-bottom-left-radius: 0px;
                padding: 2px;
            }}
            QPushButton:hover {{ background: {hover_bg}; }}
        """)
        self._arrow_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none;
                border-top-right-radius: 5px; border-bottom-right-radius: 5px;
                padding: 0;
            }}
            QPushButton:hover {{ background: {hover_bg}; }}
        """)

    def _show_popup(self):
        popup = _ColorSwatchPopup(self._palette, self._dark, parent=self)
        popup.color_picked.connect(self._on_picked)
        popup.more_colors_requested.connect(self._open_dialog)
        pos = self.mapToGlobal(QPoint(0, self.height()))
        popup.move(pos)
        popup.show()

    def _open_dialog(self):
        color = QColorDialog.getColor(self._color, parent=self)
        if color.isValid():
            self._on_picked(color)

    def _on_picked(self, color: QColor):
        self.set_color(color)
        self.color_changed.emit(color)
        self.color_applied.emit(color)


class _FormattingToolbar(QFrame):
    def __init__(self, editor: SpellCheckTextEdit, ai_service=None, dark=False, parent=None):
        super().__init__(parent)
        self._editor = editor
        self._ai_service = ai_service
        self._dark = dark

        bg  = "#1E293B" if dark else "#F8FAFC"
        brd = "#334155" if dark else "#E2E8F0"
        self.setStyleSheet(f"QFrame {{ background:{bg}; border-bottom:1px solid {brd}; }}")

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(3)

        # Estilo de parágrafo (Normal / Título 1/2/3) — primeiro grupo da
        # barra, igual Google Docs/Word: primeiro decide QUE TIPO de texto
        # é o bloco atual, só depois como estilizar o texto dentro dele.
        # Antes eram 4 botões H1/H2/H3/¶ soltos, jogados no FINAL da barra
        # (depois de inserir/limpar formatação), sem nenhuma lógica de uso.
        self._style_combo = QComboBox()
        self._style_combo.setObjectName("note_style_combo")
        self._style_combo.setFixedWidth(100)
        self._style_combo.setFixedHeight(26)
        self._style_combo.addItems(["Normal", "Título 1", "Título 2", "Título 3"])
        self._style_combo.activated.connect(self._on_style_combo_changed)
        row.addWidget(self._style_combo)

        # Tamanho de fonte — ao lado do estilo de parágrafo (mesma família
        # de decisão: "que tipo de texto"), não mais isolado no meio da
        # barra entre cor/destaque e listas.
        self._size_combo = QComboBox()
        self._size_combo.setObjectName("font_size_combo")
        self._size_combo.setFixedWidth(62)
        self._size_combo.setFixedHeight(26)
        for s in ["8","9","10","11","12","14","16","18","20","24","28","32","36","48","72"]:
            self._size_combo.addItem(s)
        self._size_combo.setCurrentText("12")
        self._size_combo.activated.connect(self._change_size)
        row.addWidget(self._size_combo)

        row.addWidget(_Sep(dark))

        # Negrito / Itálico / Sublinhado
        self._bold_btn = _ToolBtn("fa6s.bold", "Negrito (Ctrl+B)", checkable=True, dark=dark)
        self._ital_btn = _ToolBtn("fa6s.italic", "Itálico (Ctrl+I)", checkable=True, dark=dark)
        self._ulin_btn = _ToolBtn("fa6s.underline", "Sublinhado (Ctrl+U)", checkable=True, dark=dark)
        self._bold_btn.clicked.connect(
            lambda c: editor.setFontWeight(QFont.Weight.Bold if c else QFont.Weight.Normal))
        self._ital_btn.clicked.connect(editor.setFontItalic)
        self._ulin_btn.clicked.connect(editor.setFontUnderline)
        for b in (self._bold_btn, self._ital_btn, self._ulin_btn):
            row.addWidget(b)

        row.addWidget(_Sep(dark))

        # Cor do texto — botão principal aplica a cor atual direto (1
        # clique); a seta abre uma paleta rápida + "Mais cores..." (só aí
        # que o seletor completo ainda aparece). Antes, TODO clique abria
        # o seletor — mesmo pra repetir a última cor.
        _TEXT_COLOR_PALETTE = [
            "#0F172A", "#475569", "#94A3B8", "#FFFFFF",
            "#F87171", "#FB923C", "#FBBF24", "#34D399",
            "#2DD4BF", "#60A5FA", "#A78BFA", "#F472B6",
        ]
        self._color_btn = _ColorSplitButton(
            "fa6s.font", "Cor do texto", QColor("#1E293B"), _TEXT_COLOR_PALETTE, dark=dark)
        self._color_btn.color_applied.connect(self._apply_text_color)
        row.addWidget(self._color_btn)

        # Destaque (marca-texto) — mesmo esquema, só que mexe no fundo
        # (setTextBackgroundColor) em vez da frente. "Limpar formatação"
        # já remove isso também, sem precisar de botão separado pra tirar.
        _HIGHLIGHT_PALETTE = [
            "#FEF08A", "#BBF7D0", "#BFDBFE", "#FBCFE8",
            "#FED7AA", "#E9D5FF", "#FECACA", "#E5E7EB",
        ]
        self._highlight_btn = _ColorSplitButton(
            "fa6s.highlighter", "Destacar texto (marca-texto)", QColor("#FEF08A"),
            _HIGHLIGHT_PALETTE, dark=dark)
        self._highlight_btn.color_applied.connect(self._apply_highlight_color)
        row.addWidget(self._highlight_btn)

        row.addWidget(_Sep(dark))

        # Listas
        self._blist_btn = _ToolBtn("fa6s.list-ul", "Lista com marcadores", checkable=True, dark=dark)
        self._nlist_btn = _ToolBtn("fa6s.list-ol", "Lista numerada", checkable=True, dark=dark)
        self._blist_btn.clicked.connect(
            lambda: self._toggle_list(QTextListFormat.Style.ListDisc))
        self._nlist_btn.clicked.connect(
            lambda: self._toggle_list(QTextListFormat.Style.ListDecimal))
        row.addWidget(self._blist_btn)
        row.addWidget(self._nlist_btn)

        # Checklist — não é uma QTextList nativa do Qt (não tem suporte a
        # caixinha clicável embutido); usa "☐ "/"☑ " como texto literal no
        # início da linha, e o clique nesse glifo (ver eventFilter em
        # NotePad) alterna marcado/desmarcado e risca a linha.
        self._check_btn = _ToolBtn("fa6s.list-check", "Lista de tarefas", dark=dark)
        self._check_btn.clicked.connect(lambda: self._toggle_checklist())
        row.addWidget(self._check_btn)

        row.addWidget(_Sep(dark))

        # Alinhamento
        self._align_left_btn    = _ToolBtn("fa6s.align-left",    "Alinhar à esquerda", checkable=True, dark=dark)
        self._align_center_btn  = _ToolBtn("fa6s.align-center",  "Centralizar",        checkable=True, dark=dark)
        self._align_right_btn   = _ToolBtn("fa6s.align-right",   "Alinhar à direita",  checkable=True, dark=dark)
        self._align_justify_btn = _ToolBtn("fa6s.align-justify", "Justificar",         checkable=True, dark=dark)
        self._align_btns = {
            self._align_left_btn:    Qt.AlignmentFlag.AlignLeft,
            self._align_center_btn:  Qt.AlignmentFlag.AlignHCenter,
            self._align_right_btn:   Qt.AlignmentFlag.AlignRight,
            self._align_justify_btn: Qt.AlignmentFlag.AlignJustify,
        }
        for btn, align in self._align_btns.items():
            btn.clicked.connect(lambda _, a=align: self._set_alignment(a))
            row.addWidget(btn)

        row.addWidget(_Sep(dark))

        # Inserir: imagem, link, tabela, bloco de código — agrupados num
        # único botão com menu (antes eram 4 ícones soltos, com o mesmo
        # peso visual de negrito/itálico apesar de serem ações bem mais
        # raras de usar).
        self._insert_btn = _ToolBtn("fa6s.square-plus", "Inserir (imagem, link, tabela, código)", dark=dark)
        _ins_ic = "#94A3B8" if dark else "#475569"
        insert_menu = QMenu(self._insert_btn)
        insert_menu.addAction(qta.icon("fa6s.image", color=_ins_ic), "Imagem", self._insert_image)
        insert_menu.addAction(qta.icon("fa6s.link", color=_ins_ic), "Link", self._insert_link)
        insert_menu.addAction(qta.icon("fa6s.table", color=_ins_ic), "Tabela", self._insert_table)
        insert_menu.addAction(qta.icon("fa6s.code", color=_ins_ic), "Bloco de código", self._toggle_code_block)
        self._insert_btn.setMenu(insert_menu)
        row.addWidget(self._insert_btn)

        row.addWidget(_Sep(dark))

        # Limpar formatação (seleção) — volta negrito/itálico/cor/link etc.
        # ao padrão, útil depois de colar texto de outro lugar.
        self._clear_fmt_btn = _ToolBtn("fa6s.eraser", "Limpar formatação da seleção", dark=dark)
        self._clear_fmt_btn.clicked.connect(self._clear_formatting)
        row.addWidget(self._clear_fmt_btn)

        row.addStretch()

        # Botão IA (só aparece se configurado)
        self._ai_btn = QPushButton("  Reescrever")
        self._ai_btn.setIcon(qta.icon("fa6s.wand-magic-sparkles", color="white"))
        self._ai_btn.setToolTip("Reescrever texto selecionado com IA")
        self._ai_btn.setFixedHeight(26)
        self._ai_btn.setAutoDefault(False)
        self._ai_btn.setStyleSheet(
            "QPushButton { background:#8B5CF6; color:white; border:none; border-radius:6px;"
            " padding:0 10px; font-size:12px; font-weight:600; }"
            "QPushButton:hover { background:#7C3AED; }"
            "QPushButton:disabled { background:#6B7280; }"
        )
        self._ai_btn.clicked.connect(self._ai_rewrite)
        self._ai_btn.setVisible(bool(ai_service and ai_service.is_configured()))
        row.addWidget(self._ai_btn)

        # Sincroniza estado com o cursor e seleção
        editor.currentCharFormatChanged.connect(self._sync_format)
        editor.cursorPositionChanged.connect(self._sync_format_from_cursor)
        editor.selectionChanged.connect(self._sync_format_from_cursor)
        editor.cursorPositionChanged.connect(self._sync_list_state)
        editor.cursorPositionChanged.connect(self._sync_alignment)
        self._sync_alignment()

    # ── Sync ─────────────────────────────────────────────────────────────────

    def _fmt_at_pos(self, pos: int) -> QTextCharFormat:
        """Retorna o QTextCharFormat do caractere na posição absoluta pos."""
        block = self._editor.document().findBlock(pos)
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.position() <= pos < frag.position() + frag.length():
                return frag.charFormat()
            it += 1
        return self._editor.currentCharFormat()

    def _sync_format_from_cursor(self):
        cursor = self._editor.textCursor()
        pos = cursor.selectionStart() if cursor.hasSelection() else max(0, cursor.position() - 1)
        self._sync_format(self._fmt_at_pos(pos))
        state = cursor.block().userState()
        self._sync_style_combo(state if state >= 0 else 0)

    def _sync_style_combo(self, state: int):
        idx = state if 0 <= state <= 3 else 0
        self._style_combo.blockSignals(True)
        self._style_combo.setCurrentIndex(idx)
        self._style_combo.blockSignals(False)

    def _sync_format(self, fmt: QTextCharFormat):
        self._bold_btn.setChecked(fmt.fontWeight() >= QFont.Weight.Bold)
        self._ital_btn.setChecked(fmt.fontItalic())
        self._ulin_btn.setChecked(fmt.fontUnderline())
        # O indicador do botão NÃO acompanha a cor do texto embaixo do
        # cursor — fica fixo na última cor escolhida manualmente, igual o
        # botão de destaque já fazia. Antes ele "seguia o mouse" (mudava
        # sozinho conforme o texto por baixo do cursor), o que fazia o
        # botão nunca representar de forma confiável "qual cor um clique
        # vai aplicar".
        size = fmt.fontPointSize()
        if size <= 0:
            # texto colado de fontes externas pode usar pixels em vez de pontos
            px = fmt.font().pixelSize()
            if px > 0:
                dpi = QApplication.primaryScreen().logicalDotsPerInch()
                size = px * 72.0 / dpi
            else:
                size = self._editor.document().defaultFont().pointSize()
        if size > 0:
            self._size_combo.blockSignals(True)
            target = str(round(size))
            idx = self._size_combo.findText(target)
            if idx >= 0:
                self._size_combo.setCurrentIndex(idx)
            else:
                # tamanho não está na lista — insere temporariamente
                self._size_combo.insertItem(0, target)
                self._size_combo.setCurrentIndex(0)
            self._size_combo.blockSignals(False)

    def _sync_alignment(self):
        align = self._editor.alignment()
        for btn, a in self._align_btns.items():
            btn.setChecked(align == a)

    def _sync_list_state(self):
        cur_list = self._editor.textCursor().currentList()
        if cur_list:
            style = cur_list.format().style()
            self._blist_btn.setChecked(style == QTextListFormat.Style.ListDisc)
            self._nlist_btn.setChecked(style == QTextListFormat.Style.ListDecimal)
        else:
            self._blist_btn.setChecked(False)
            self._nlist_btn.setChecked(False)

    # ── Ações ─────────────────────────────────────────────────────────────────

    def _apply_text_color(self, color: QColor):
        self._editor.setTextColor(color)

    def _apply_highlight_color(self, color: QColor):
        self._editor.setTextBackgroundColor(color)

    def _change_size(self, _index: int = 0):
        try:
            size = float(self._size_combo.currentText())
            if size > 0:
                self._editor.setFontPointSize(size)
                self._editor.setFocus()
        except ValueError:
            pass

    def _toggle_list(self, style: QTextListFormat.Style):
        cursor = self._editor.textCursor()
        cur_list = cursor.currentList()
        fmt = QTextListFormat()
        if cur_list and cur_list.format().style() == style:
            # Remove list — reset block format
            block_fmt = cursor.blockFormat()
            block_fmt.setIndent(0)
            cursor.setBlockFormat(block_fmt)
            cursor.setBlockCharFormat(QTextCharFormat())
        else:
            fmt.setStyle(style)
            fmt.setIndent(1)
            cursor.createList(fmt)
        self._editor.setTextCursor(cursor)
        self._sync_list_state()

    def _set_alignment(self, align: Qt.AlignmentFlag):
        self._editor.setAlignment(align)
        self._sync_alignment()

    def _clear_formatting(self):
        """Remove negrito/itálico/sublinhado/cor/fonte/link da seleção,
        voltando ao estilo padrão — útil pra "limpar" texto colado de fora."""
        cursor = self._editor.textCursor()
        if not cursor.hasSelection():
            return
        cursor.setCharFormat(QTextCharFormat())

    def _apply_heading(self, level: int, toggle: bool = True):
        cursor = self._editor.textCursor()
        # Toggle: clicar o mesmo nível novamente vira parágrafo normal —
        # só faz sentido pra um botão que já mostra o estado marcado; o
        # combo de estilo (ver _on_style_combo_changed) já deixa o nível
        # explícito na própria seleção, então não alterna sozinho.
        if toggle and level != 0 and cursor.block().userState() == level:
            level = 0

        doc = self._editor.document()
        default_size = doc.defaultFont().pointSize()
        if default_size <= 0:
            default_size = 11
        sel_start = cursor.selectionStart()
        sel_end   = cursor.selectionEnd()

        cursor.beginEditBlock()
        block = doc.findBlock(sel_start)
        while block.isValid():
            char_fmt  = QTextCharFormat()
            block_fmt = QTextBlockFormat()
            if level == 0:
                char_fmt.setFontPointSize(default_size)
                char_fmt.setFontWeight(QFont.Weight.Normal)
            else:
                size, mt, mb = _HEADING_STYLES[level]
                char_fmt.setFontPointSize(size)
                char_fmt.setFontWeight(QFont.Weight.Bold)
                block_fmt.setTopMargin(mt)
                block_fmt.setBottomMargin(mb)

            bc = QTextCursor(block)
            bc.setBlockFormat(block_fmt)
            bc.setBlockCharFormat(char_fmt)
            bc.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            bc.movePosition(QTextCursor.MoveOperation.EndOfBlock,
                            QTextCursor.MoveMode.KeepAnchor)
            bc.setCharFormat(char_fmt)
            block.setUserState(level)

            if block.position() + block.length() - 1 >= sel_end:
                break
            block = block.next()
        cursor.endEditBlock()
        self._sync_style_combo(level)

    def _on_style_combo_changed(self, idx: int):
        self._apply_heading(idx, toggle=False)
        self._editor.setFocus()

    def _ai_rewrite(self):
        if not (self._ai_service and self._ai_service.is_configured()):
            return
        cursor = self._editor.textCursor()
        text = (
            cursor.selectedText().replace(" ", "\n").strip()
            if cursor.hasSelection()
            else self._editor.toPlainText().strip()
        )
        if not text:
            return
        self._show_prompt_popup()

    def _show_prompt_popup(self):
        popup = QFrame(self, Qt.WindowType.Popup)
        popup.setObjectName("ai_prompt_popup")

        v = QVBoxLayout(popup)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)

        lbl = QLabel("O que a IA deve fazer?")
        v.addWidget(lbl)

        inp = QLineEdit()
        inp.setPlaceholderText("Ex: Resumir, melhorar, corrigir...")
        inp.setFixedWidth(260)
        v.addWidget(inp)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(4)
        for chip_label in ("Resumir", "Melhorar", "Formalizar", "Corrigir"):
            chip = QPushButton(chip_label)
            chip.setObjectName("btn_chip")
            chip.setAutoDefault(False)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _, t=chip_label: inp.setText(t))
            chips_row.addWidget(chip)
        chips_row.addStretch()
        v.addLayout(chips_row)

        apply_btn = QPushButton("Aplicar")
        apply_btn.setObjectName("btn_primary")
        apply_btn.setAutoDefault(False)

        def _apply():
            instruction = inp.text().strip()
            popup.close()
            if instruction:
                self._run_rewrite(instruction)

        apply_btn.clicked.connect(_apply)
        inp.returnPressed.connect(_apply)
        v.addWidget(apply_btn, alignment=Qt.AlignmentFlag.AlignRight)

        popup.adjustSize()
        bmp = QBitmap(popup.size())
        bmp.fill(Qt.GlobalColor.color0)
        p = QPainter(bmp)
        p.setBrush(Qt.GlobalColor.color1)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(popup.rect(), 8, 8)
        p.end()
        popup.setMask(bmp)
        btn_global = self._ai_btn.mapToGlobal(QPoint(0, 0))
        x = btn_global.x() - popup.width() + self._ai_btn.width()
        y = btn_global.y() - popup.height() - 6
        popup.move(x, y)
        popup.show()
        inp.setFocus()

    def _run_rewrite(self, instruction: str):
        cursor = self._editor.textCursor()
        text = (
            cursor.selectedText().replace(" ", "\n").strip()
            if cursor.hasSelection()
            else self._editor.toPlainText().strip()
        )
        if not text:
            return
        self._ai_btn.setEnabled(False)
        QApplication.processEvents()
        try:
            rewritten = self._ai_service.rewrite_text(text, instruction)
            if cursor.hasSelection():
                cursor.insertText(rewritten)
            else:
                self._editor.setPlainText(rewritten)
        except Exception as exc:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self._editor, "Erro IA", str(exc))
        finally:
            self._ai_btn.setEnabled(True)

    def set_ai_service(self, ai_service):
        self._ai_service = ai_service
        self._ai_btn.setVisible(bool(ai_service and ai_service.is_configured()))

    def set_dark(self, dark: bool):
        self._dark = dark
        bg  = "#1E293B" if dark else "#F8FAFC"
        brd = "#334155" if dark else "#E2E8F0"
        self.setStyleSheet(f"QFrame {{ background:{bg}; border-bottom:1px solid {brd}; }}")

    def _insert_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Inserir imagem", "",
            "Imagens (*.png *.jpg *.jpeg *.bmp *.gif *.webp)"
        )
        if path:
            self._editor.insert_image_from_path(path)

    def _toggle_checklist(self):
        """Liga/desliga "☐ " no início de cada linha selecionada. Não é uma
        QTextList nativa — é só o glifo como texto mesmo; o clique nele
        (ver NotePad._toggle_checkbox_at) alterna pra "☑ " e risca a linha."""
        cursor = self._editor.textCursor()
        doc = self._editor.document()
        first_block = doc.findBlock(cursor.selectionStart())
        last_block_num = doc.findBlock(cursor.selectionEnd()).blockNumber()
        turning_on = not first_block.text().startswith(("☐ ", "☑ "))

        cursor.beginEditBlock()
        block = first_block
        while block.isValid() and block.blockNumber() <= last_block_num:
            text = block.text()
            bc = QTextCursor(block)
            if turning_on and not text.startswith(("☐ ", "☑ ")):
                bc.setPosition(block.position())
                bc.insertText("☐ ")
            elif not turning_on and text.startswith(("☐ ", "☑ ")):
                bc.setPosition(block.position())
                bc.setPosition(block.position() + 2, QTextCursor.MoveMode.KeepAnchor)
                bc.removeSelectedText()
            block = block.next()
        cursor.endEditBlock()

    def _toggle_code_block(self):
        """Fonte monoespaçada + fundo, linha a linha — útil pra colar SQL/
        trecho de config sem virar um parágrafo corrido ilegível."""
        cursor = self._editor.textCursor()
        doc = self._editor.document()
        first_block = doc.findBlock(cursor.selectionStart())
        last_block_num = doc.findBlock(cursor.selectionEnd()).blockNumber()
        turning_on = first_block.charFormat().font().family() != "Consolas"

        default_font = doc.defaultFont()
        default_size = default_font.pointSize() if default_font.pointSize() > 0 else 11
        code_bg = QColor("#1E293B" if self._dark else "#F1F5F9")

        cursor.beginEditBlock()
        block = first_block
        while block.isValid() and block.blockNumber() <= last_block_num:
            char_fmt  = QTextCharFormat()
            block_fmt = QTextBlockFormat()
            if turning_on:
                char_fmt.setFontFamily("Consolas")
                char_fmt.setFontPointSize(default_size)
                char_fmt.setBackground(code_bg)
                block_fmt.setLeftMargin(10)
                block_fmt.setTopMargin(1)
                block_fmt.setBottomMargin(1)
            else:
                char_fmt.setFontFamily(default_font.family())
                char_fmt.setFontPointSize(default_size)
                char_fmt.setBackground(QBrush())
                block_fmt.setLeftMargin(0)

            bc = QTextCursor(block)
            bc.setBlockFormat(block_fmt)
            bc.setBlockCharFormat(char_fmt)
            bc.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            bc.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            bc.mergeCharFormat(char_fmt)

            block = block.next()
        cursor.endEditBlock()

    def _insert_link(self):
        cursor = self._editor.textCursor()
        selected_text = cursor.selectedText()

        dlg = QDialog(self)
        dlg.setWindowTitle("Inserir link")
        dlg.setMinimumWidth(360)
        dlg.setModal(True)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)

        v.addWidget(QLabel("Texto"))
        inp_text = QLineEdit(selected_text)
        v.addWidget(inp_text)

        v.addWidget(QLabel("URL"))
        inp_url = QLineEdit()
        inp_url.setPlaceholderText("https://...")
        v.addWidget(inp_url)

        btns = QHBoxLayout()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = QPushButton("Inserir")
        btn_ok.setObjectName("btn_primary")
        btn_ok.setAutoDefault(False)
        btn_ok.clicked.connect(dlg.accept)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        v.addLayout(btns)

        if dlg.exec():
            url = inp_url.text().strip()
            if not url:
                return
            text = inp_text.text().strip() or url
            fmt = QTextCharFormat()
            fmt.setForeground(QColor("#3B82F6"))
            fmt.setFontUnderline(True)
            fmt.setAnchor(True)
            fmt.setAnchorHref(url)
            cursor = self._editor.textCursor()
            if cursor.hasSelection():
                cursor.removeSelectedText()
            cursor.insertText(text, fmt)
            self._editor.setTextCursor(cursor)

    def _insert_table(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Inserir tabela")
        dlg.setMinimumWidth(280)
        dlg.setModal(True)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)

        grid = QHBoxLayout()
        grid.addWidget(QLabel("Linhas"))
        spin_rows = QSpinBox()
        spin_rows.setRange(1, 20)
        spin_rows.setValue(3)
        grid.addWidget(spin_rows)
        grid.addSpacing(12)
        grid.addWidget(QLabel("Colunas"))
        spin_cols = QSpinBox()
        spin_cols.setRange(1, 10)
        spin_cols.setValue(3)
        grid.addWidget(spin_cols)
        v.addLayout(grid)

        btns = QHBoxLayout()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = QPushButton("Inserir")
        btn_ok.setObjectName("btn_primary")
        btn_ok.setAutoDefault(False)
        btn_ok.clicked.connect(dlg.accept)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        v.addLayout(btns)

        if dlg.exec():
            fmt = QTextTableFormat()
            fmt.setBorder(1)
            fmt.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
            fmt.setBorderBrush(QColor("#334155" if self._dark else "#CBD5E1"))
            fmt.setCellPadding(6)
            fmt.setCellSpacing(0)
            cursor = self._editor.textCursor()
            cursor.insertTable(spin_rows.value(), spin_cols.value(), fmt)


# ── Marcadores na scrollbar ──────────────────────────────────────────────────

class _MatchMarks(QWidget):
    """Widget filho da QScrollBar vertical, transparente para o mouse,
    que pinta pequenos ticks amarelos nas posições dos matches de busca."""

    def __init__(self, scrollbar: QScrollBar):
        super().__init__(scrollbar)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._fracs: list[float] = []
        self._color = QColor("#F59E0B")
        scrollbar.installEventFilter(self)
        self.setGeometry(scrollbar.rect())
        self.raise_()
        self.show()

    def set_fracs(self, fracs: list[float]):
        self._fracs = fracs
        self.setGeometry(self.parent().rect())
        self.raise_()
        self.update()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
            self.raise_()
        return False

    def paintEvent(self, event):
        if not self._fracs:
            return
        p = QPainter(self)
        h = self.height()
        w = self.width()
        for frac in self._fracs:
            y = int(frac * h)
            p.fillRect(1, max(0, y - 1), w - 2, 2, self._color)
        p.end()


def _elide_two_lines(text: str, fm: QFontMetrics, max_width: int) -> str:
    """Encaixa `text` em até 2 linhas (quando desenhado com word-wrap na
    largura `max_width`), elidindo o final com "…" só se realmente sobrar
    texto depois da 2ª linha — em vez de deixar crescer pra 3+ linhas."""
    words = text.split(" ")

    def _fill_line(start: int) -> tuple:
        line = ""
        i = start
        while i < len(words):
            candidate = f"{line} {words[i]}".strip()
            if not line or fm.horizontalAdvance(candidate) <= max_width:
                line = candidate
                i += 1
            else:
                break
        return line, i

    line1, i = _fill_line(0)
    if i >= len(words):
        return line1

    line2, j = _fill_line(i)
    if j < len(words):
        rest = f"{line2} {' '.join(words[j:])}".strip()
        line2 = fm.elidedText(rest, Qt.TextElideMode.ElideRight, max_width)
    return f"{line1}\n{line2}"


# ── Painel TOC ───────────────────────────────────────────────────────────────

class _TocPanel(QFrame):
    """Painel lateral com índice de títulos (H1/H2/H3) do editor."""

    heading_clicked = pyqtSignal(int)   # posição do bloco no documento
    search_changed  = pyqtSignal(str)   # query de busca digitada pelo usuário
    next_match      = pyqtSignal()
    prev_match      = pyqtSignal()

    def __init__(self, dark=False, parent=None):
        super().__init__(parent)
        self._dark = dark
        self._all_headings: list[tuple[int, str, int]] = []
        self._apply_styles()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 4)
        layout.setSpacing(4)

        # Linha de busca: campo + botões ↑ ↓
        search_row = QHBoxLayout()
        search_row.setSpacing(2)

        self._search = QLineEdit()
        self._search.setObjectName("search_input")
        self._search.setPlaceholderText("🔍  Buscar nas notas...")
        self._search.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self._search, 1)

        ic = "#94A3B8" if dark else "#475569"
        hov = "#1E3A5F" if dark else "#E2E8F0"
        _nav_style = (
            f"QPushButton {{ background:transparent; border:none; border-radius:4px; padding:1px; }}"
            f"QPushButton:hover {{ background:{hov}; }}"
            f"QPushButton:disabled {{ opacity:0.35; }}"
        )
        self._prev_btn = QPushButton()
        self._prev_btn.setIcon(qta.icon("fa6s.chevron-up", color=ic))
        self._prev_btn.setFixedSize(24, 24)
        self._prev_btn.setToolTip("Ocorrência anterior (Shift+Enter)")
        self._prev_btn.setEnabled(False)
        self._prev_btn.setAutoDefault(False)
        self._prev_btn.setStyleSheet(_nav_style)
        self._prev_btn.clicked.connect(self.prev_match)
        search_row.addWidget(self._prev_btn)

        self._next_btn = QPushButton()
        self._next_btn.setIcon(qta.icon("fa6s.chevron-down", color=ic))
        self._next_btn.setFixedSize(24, 24)
        self._next_btn.setToolTip("Próxima ocorrência (Enter)")
        self._next_btn.setEnabled(False)
        self._next_btn.setAutoDefault(False)
        self._next_btn.setStyleSheet(_nav_style)
        self._next_btn.clicked.connect(self.next_match)
        search_row.addWidget(self._next_btn)

        # Enter / Shift+Enter navegam enquanto o campo tem foco
        self._search.returnPressed.connect(self.next_match)

        layout.addLayout(search_row)

        self._list = QListWidget()
        self._list.setFrameShape(QFrame.Shape.NoFrame)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Cada linha usa um QLabel como itemWidget (ver _apply_filter) —
        # nessa combinação o Qt insiste em desenhar uma decoração nativa de
        # "item atual" por baixo do widget embutido (uma moldura mal
        # encaixada, sobrando uma tira visível em volta do rótulo) que nem
        # outline:0 nem focusPolicy(NoFocus) conseguem suprimir de forma
        # confiável. Em vez de brigar com o estilo nativo, desliga a seleção
        # embutida de vez (NoSelection) e controla o destaque "na mão":
        # _set_active_toc_item colore só o QLabel da linha ativa, sem
        # nenhuma decoração de fundo por trás pra vazar.
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._active_toc_item: QListWidgetItem = None
        # A quebra em si é feita manualmente em _apply_filter (no máximo 2
        # linhas, com "…" se ainda sobrar texto) — wordWrap fica desligado
        # pra não quebrar de novo por cima e passar de 2 linhas.
        self._list.setWordWrap(False)
        self._list.itemClicked.connect(self._on_toc_item_clicked)
        layout.addWidget(self._list, 1)

    def _apply_styles(self):
        dark = self._dark
        # Antes era só 1 tom mais claro que o fundo (#F8FAFC vs. branco do
        # editor) — quase imperceptível. Um tom mais forte aqui (mesmo
        # registro usado nas "bandejas" do Kanban) deixa claro onde o
        # painel termina e o texto começa, sem depender só da linha fina
        # do splitter (ver _splitter.setStyleSheet em NotePad.__init__).
        self._bg   = "#18233A" if dark else "#F1F5F9"
        self._fg   = "#94A3B8" if dark else "#64748B"
        self._hov  = "#1E3A5F" if dark else "#E2E8F0"
        self._sel  = "#1E3A5F" if dark else "#DBEAFE"
        self._selc = "#93C5FD" if dark else "#1D4ED8"
        self.setStyleSheet(f"""
            QFrame {{ background:{self._bg}; border:none; }}
            QListWidget {{ background:{self._bg}; border:none; outline:0; }}
            QListWidget::item {{ border:none; outline:0; }}
        """)

    def update_headings(self, doc):
        self._all_headings = []
        block = doc.begin()
        while block.isValid():
            state = block.userState()
            if state in (1, 2, 3):
                text = block.text().strip()
                if text:
                    self._all_headings.append((state, text, block.position()))
            block = block.next()
        self._apply_filter(self._search.text())

    def _label_style(self, selected: bool) -> str:
        bg = self._sel if selected else self._bg
        fg = self._selc if selected else self._fg
        return f"QLabel {{ background:{bg}; color:{fg}; border-radius:3px; border:none; padding:3px 6px; }}"

    def _apply_filter(self, query: str):
        self._list.clear()
        self._active_toc_item = None
        q = query.strip().lower()
        for state, text, pos in self._all_headings:
            if q and q not in text.lower():
                continue
            full_text = "  " * (state - 1) + text
            f = self._list.font()
            f.setBold(state == 1)
            f.setPointSize(11 if state <= 2 else 10)
            fm = QFontMetrics(f)
            line_h = fm.lineSpacing()

            # QListWidgetItem nativo não respeita bem quebra manual de linha
            # (o Qt tenta elidir de novo por cima) — usa um QLabel como
            # itemWidget, igual à lista de "Demandas Recentes" do dashboard,
            # que re-elide pro tamanho real toda vez que é redimensionado.
            # O item em si fica sem seleção nativa (ver setSelectionMode em
            # __init__) — quem pinta fundo/hover/"ativo" é só o QLabel,
            # direto, sem depender do delegate do QListWidget.
            row_h = line_h * 2 + 8
            lbl = QLabel(full_text)
            lbl.setFont(f)
            lbl.setWordWrap(True)
            lbl.setFixedHeight(row_h)
            lbl.setAutoFillBackground(True)
            lbl.setStyleSheet(self._label_style(False))

            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, pos)
            item.setSizeHint(QSize(0, row_h))

            def _elide(event, w=lbl, t=full_text, metrics=fm):
                avail = max(20, w.width() - 4 - 12)   # desconta o padding:3px 6px
                w.setText(_elide_two_lines(t, metrics, avail))
                QLabel.resizeEvent(w, event)
            lbl.resizeEvent = _elide

            def _enter(event, w=lbl, it=item):
                if it is not self._active_toc_item:
                    w.setStyleSheet(
                        f"QLabel {{ background:{self._hov}; color:{self._fg}; "
                        f"border-radius:3px; border:none; padding:3px 6px; }}"
                    )
                QLabel.enterEvent(w, event)

            def _leave(event, w=lbl, it=item):
                if it is not self._active_toc_item:
                    w.setStyleSheet(self._label_style(False))
                QLabel.leaveEvent(w, event)

            lbl.enterEvent = _enter
            lbl.leaveEvent = _leave

            self._list.addItem(item)
            self._list.setItemWidget(item, lbl)

    def _on_toc_item_clicked(self, item: QListWidgetItem):
        if self._active_toc_item is not None:
            prev_lbl = self._list.itemWidget(self._active_toc_item)
            if prev_lbl:
                prev_lbl.setStyleSheet(self._label_style(False))
        self._active_toc_item = item
        lbl = self._list.itemWidget(item)
        if lbl:
            lbl.setStyleSheet(self._label_style(True))
        self.heading_clicked.emit(item.data(Qt.ItemDataRole.UserRole))

    def _on_search_changed(self, query: str):
        self._apply_filter(query)
        self.search_changed.emit(query)

    def current_search(self) -> str:
        return self._search.text()

    def clear_search(self):
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._apply_filter("")

    def set_match_count(self, n: int):
        enabled = n > 0
        self._prev_btn.setEnabled(enabled)
        self._next_btn.setEnabled(enabled)

    def set_dark(self, dark: bool):
        self._dark = dark
        self._apply_styles()
        # _apply_styles só recalcula as cores/QSS do painel — os itens já
        # criados têm a cor "assada" no próprio QLabel (ver _apply_filter),
        # então precisam ser repintados um a um pra acompanhar o tema.
        for i in range(self._list.count()):
            item = self._list.item(i)
            lbl = self._list.itemWidget(item)
            if lbl:
                lbl.setStyleSheet(self._label_style(item is self._active_toc_item))


# ── Widget público ────────────────────────────────────────────────────────────

class NotePad(QWidget):
    """
    Editor de texto rico com toolbar de formatação, spell-check e IA.
    Emite `notes_changed(html)` após 2s de inatividade.
    """

    notes_changed = pyqtSignal(str)

    def __init__(self, ai_service=None, dark: bool = False, parent=None):
        super().__init__(parent)
        self._dark = dark
        self._toc_open = True

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._editor = SpellCheckTextEdit()
        self._editor.setObjectName("note_editor")
        self._editor.setAcceptRichText(True)
        self._apply_editor_bg()
        self._apply_bottom_margin()
        self._match_marks = _MatchMarks(self._editor.verticalScrollBar())
        # Clique no glifo "☐"/"☑" de uma linha de checklist alterna marcado/
        # desmarcado — via event filter no viewport em vez de sobrescrever
        # mousePressEvent do SpellCheckTextEdit (usado em vários outros
        # lugares do app, não só aqui; não queria mudar o comportamento dele
        # de forma geral só por causa do checklist).
        self._editor.viewport().installEventFilter(self)

        self._toolbar = _FormattingToolbar(self._editor, ai_service, dark)
        root.addWidget(self._toolbar)

        # ── Área de conteúdo: coluna TOC + editor ──────────────────────────
        # Coluna esquerda: botão de toggle + painel TOC
        self._toc_col = QWidget()
        self._toc_col.setMinimumWidth(32)
        self._toc_open_width = 200
        toc_col_v = QVBoxLayout(self._toc_col)
        toc_col_v.setContentsMargins(0, 0, 0, 0)
        toc_col_v.setSpacing(0)

        self._toc_toggle_btn = QPushButton("◀  Índice")
        self._toc_toggle_btn.setFixedHeight(28)
        self._toc_toggle_btn.setAutoDefault(False)
        self._toc_toggle_btn.clicked.connect(self._toggle_toc)
        self._set_toc_btn_open(True)
        # AlignTop explícito — sem isso, com o painel de baixo escondido
        # (índice retraído), o Qt recalcula o layout como se só sobrasse
        # esse botão sozinho e o centraliza verticalmente na coluna inteira
        # em vez de deixar ele grudado no topo como fica quando expandido.
        toc_col_v.addWidget(self._toc_toggle_btn, 0, Qt.AlignmentFlag.AlignTop)

        self._toc_panel = _TocPanel(dark=dark)
        self._toc_panel.heading_clicked.connect(self._goto_heading)
        self._toc_panel.search_changed.connect(self._search_in_notes)
        self._toc_panel.next_match.connect(lambda: self._go_match(+1))
        self._toc_panel.prev_match.connect(lambda: self._go_match(-1))
        toc_col_v.addWidget(self._toc_panel, 1)

        self._match_cursors: list[QTextCursor] = []
        self._match_idx = -1

        # Splitter permite arrastar para redimensionar a coluna do índice.
        # Handle mais grosso e com cor própria (em vez de herdar a linha de
        # 1px genérica do resto do app) — essa é a única divisória real
        # entre o índice e o texto, então precisa ficar clara por si só, e
        # o hover avisa que dá pra arrastar.
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(3)
        self._splitter.addWidget(self._toc_col)
        self._splitter.addWidget(self._editor)
        self._splitter.setSizes([200, 800])
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._apply_splitter_style()

        root.addWidget(self._splitter, 1)

        # Auto-save com debounce de 2s.
        # Usa contentsChange (com args position/removed/added) em vez de
        # textChanged — o spell checker dispara textChanged para mudanças de
        # formatação (underlines), mas contentsChange com removed==added==0
        # indica formatação pura; só inicia o timer quando há texto real alterado.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(2000)
        self._save_timer.timeout.connect(self._emit_changed)

        self._toc_timer = QTimer(self)
        self._toc_timer.setSingleShot(True)
        self._toc_timer.setInterval(400)
        self._toc_timer.timeout.connect(self._update_toc)

        self._editor.document().contentsChange.connect(self._on_content_change)

    def _on_content_change(self, _pos: int, removed: int, added: int):
        if removed > 0 or added > 0:
            self._save_timer.start()
            self._toc_timer.start()

    def _emit_changed(self):
        self.notes_changed.emit(self._editor.toHtml())

    def eventFilter(self, obj, event):
        if (obj is self._editor.viewport()
                and event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            if self._toggle_checkbox_at(event.pos()):
                return True
        return super().eventFilter(obj, event)

    def _toggle_checkbox_at(self, pos: QPoint) -> bool:
        """Clique em cima do glifo "☐"/"☑" no início de uma linha de
        checklist alterna o estado e risca/desrisca a linha inteira.
        Retorna True quando o clique foi de fato sobre o glifo (pra o
        eventFilter engolir o evento; clique no resto da linha continua
        posicionando o cursor normalmente)."""
        cursor = self._editor.cursorForPosition(pos)
        block = cursor.block()
        text = block.text()
        if not (text.startswith("☐ ") or text.startswith("☑ ")):
            return False

        c0 = QTextCursor(block)
        c0.setPosition(block.position())
        c1 = QTextCursor(block)
        c1.setPosition(block.position() + 1)
        r0 = self._editor.cursorRect(c0)
        r1 = self._editor.cursorRect(c1)
        glyph_rect = QRect(r0.left() - 2, r0.top(), max(18, r1.left() - r0.left() + 4), r0.height())
        if not glyph_rect.contains(pos):
            return False

        new_char = "☑" if text[0] == "☐" else "☐"
        glyph = QTextCursor(block)
        glyph.setPosition(block.position())
        glyph.setPosition(block.position() + 1, QTextCursor.MoveMode.KeepAnchor)
        glyph.insertText(new_char)

        line = QTextCursor(block)
        line.setPosition(block.position())
        line.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        strike_fmt = QTextCharFormat()
        strike_fmt.setFontStrikeOut(new_char == "☑")
        line.mergeCharFormat(strike_fmt)
        return True

    def _set_toc_btn_open(self, open_: bool):
        ic_color = "#94A3B8" if self._dark else "#475569"
        # Mesmo par de ícones (e mesmo sentido: "angles-left" = recolher
        # pra esquerda, "angles-right" = expandir de volta) do botão de
        # retrair a sidebar em main_window.py — antes usava chevron simples
        # aqui, um ícone diferente pra uma ação idêntica em espírito.
        if open_:
            self._toc_toggle_btn.setIcon(
                qta.icon("fa6s.angles-left", color=ic_color))
            self._toc_toggle_btn.setText(" Índice")
        else:
            self._toc_toggle_btn.setIcon(
                qta.icon("fa6s.angles-right", color=ic_color))
            self._toc_toggle_btn.setText("")
        self._apply_toc_toggle_style(open_)

    def _apply_toc_toggle_style(self, open_: bool = True):
        dark = self._dark
        bg  = "#18233A" if dark else "#F1F5F9"
        brd = "#334155" if dark else "#E2E8F0"
        fg  = "#94A3B8" if dark else "#475569"
        hov = "#1E3A5F" if dark else "#E2E8F0"
        # Sempre à esquerda com o mesmo padding, aberto ou fechado — antes
        # centralizava quando fechado, então a seta "pulava" de lugar (e
        # ficava andando sozinha durante a animação, já que o botão vai
        # encolhendo enquanto ela tenta recentralizar a cada quadro).
        self._toc_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background:{bg}; border:none;
                border-bottom:1px solid {brd};
                color:{fg}; font-size:11px; font-weight:600;
                text-align:left; padding-left:6px;
            }}
            QPushButton:hover {{ background:{hov}; }}
        """)

    def _restore_heading_states(self):
        """Infere nível de título a partir do formato do primeiro fragmento do bloco."""
        doc = self._editor.document()
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            if not it.atEnd():
                fmt  = it.fragment().charFormat()
                size = fmt.fontPointSize()
                bold = fmt.fontWeight() >= QFont.Weight.Bold
                if bold and size >= 20:
                    block.setUserState(1)
                elif bold and size >= 14:
                    block.setUserState(2)
                elif bold and size >= 12:
                    block.setUserState(3)
                else:
                    block.setUserState(0)
            else:
                block.setUserState(0)
            block = block.next()

    def _update_toc(self):
        self._toc_panel.update_headings(self._editor.document())

    def _toggle_toc(self):
        self._toc_open = not self._toc_open
        # Conteúdo (busca + lista) troca de visível na hora — só a LARGURA
        # da coluna é que desliza — mesma receita do recolher da sidebar em
        # main_window.py (_refresh_sidebar_collapsed_state troca o texto
        # dos botões na hora, só _animate_sidebar_width anima a largura).
        self._toc_panel.setVisible(self._toc_open)
        self._set_toc_btn_open(self._toc_open)
        sizes = self._splitter.sizes()
        if self._toc_open:
            target = max(self._toc_open_width, 120)
        else:
            self._toc_open_width = sizes[0]  # guarda largura atual
            target = 32
        self._animate_toc_width(target)

    def _animate_toc_width(self, target: int):
        if getattr(self, "_toc_width_anim", None) is not None:
            self._toc_width_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(200)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self._splitter.sizes()[0])
        anim.setEndValue(target)
        anim.valueChanged.connect(self._set_toc_col_width)
        self._toc_width_anim = anim
        anim.start()

    def _set_toc_col_width(self, value):
        total = sum(self._splitter.sizes())
        w = int(value)
        self._splitter.setSizes([w, max(0, total - w)])

    def _goto_heading(self, pos: int):
        cursor = self._editor.textCursor()
        cursor.setPosition(pos)
        self._editor.setTextCursor(cursor)
        self._editor.ensureCursorVisible()
        self._editor.setFocus()

    def _search_in_notes(self, query: str):
        doc = self._editor.document()
        selections: list[QTextEdit.ExtraSelection] = []
        fracs: list[float] = []
        self._match_cursors = []
        self._match_idx = -1
        q = query.strip()

        if q:
            fmt = QTextCharFormat()
            fmt.setBackground(QColor("#5C3A0A" if self._dark else "#FEF3C7"))
            fmt.setForeground(QColor("#F59E0B" if self._dark else "#92400E"))
            fmt.setFontWeight(QFont.Weight.DemiBold)

            cursor  = QTextCursor(doc)
            layout  = doc.documentLayout()
            doc_h   = doc.size().height()

            while True:
                cursor = doc.find(q, cursor)
                if cursor.isNull():
                    break
                self._match_cursors.append(QTextCursor(cursor))
                sel = QTextEdit.ExtraSelection()
                sel.cursor = cursor
                sel.format  = fmt
                selections.append(sel)
                if doc_h > 0:
                    top = layout.blockBoundingRect(cursor.block()).top()
                    fracs.append(top / doc_h)

        self._editor.setExtraSelections(selections)
        self._match_marks.set_fracs(fracs)
        self._toc_panel.set_match_count(len(self._match_cursors))

    def _go_match(self, direction: int):
        if not self._match_cursors:
            return
        n = len(self._match_cursors)
        if self._match_idx < 0:
            self._match_idx = 0 if direction > 0 else n - 1
        else:
            self._match_idx = (self._match_idx + direction) % n
        self._editor.setTextCursor(self._match_cursors[self._match_idx])
        self._editor.ensureCursorVisible()
        self._editor.setFocus()

    # ── API pública ───────────────────────────────────────────────────────────

    def _apply_editor_bg(self):
        # QTextEdit global (stylesheet.py) usa bg_secondary — o mesmo tom
        # recessado do fundo da página, pensado pra caixinhas de input
        # pequenas. Aqui é a superfície de escrita em si (o "papel"), então
        # fica mais clara acompanhando o mesmo degrau dos cards (bg_primary)
        # em vez do fundo mais escuro por trás de tudo.
        bg = "#1E293B" if self._dark else "#FFFFFF"
        self._editor.setStyleSheet(f"QTextEdit#note_editor {{ background-color: {bg}; }}")

    def _apply_bottom_margin(self):
        line_h = self._editor.fontMetrics().lineSpacing()
        fmt = self._editor.document().rootFrame().frameFormat()
        fmt.setBottomMargin(line_h * 5)
        self._editor.document().rootFrame().setFrameFormat(fmt)

    def set_html(self, html: str):
        # Bloqueia sinais do documento (não só do widget) para que o setHtml
        # não dispare contentsChange e inicie o timer de save indevidamente.
        self._editor._deselect_image()
        doc = self._editor.document()
        doc.blockSignals(True)
        self._editor.setHtml(html)
        self._apply_bottom_margin()
        doc.blockSignals(False)
        self._save_timer.stop()
        self._restore_heading_states()
        self._update_toc()
        self._search_in_notes(self._toc_panel.current_search())

    def get_html(self) -> str:
        return self._editor.toHtml()

    def set_ai_service(self, ai_service):
        self._toolbar.set_ai_service(ai_service)

    def set_dark(self, dark: bool):
        self._dark = dark
        self._toolbar.set_dark(dark)
        self._toc_panel.set_dark(dark)
        self._set_toc_btn_open(self._toc_open)
        self._apply_splitter_style()
        self._apply_editor_bg()

    def _apply_splitter_style(self):
        dark = self._dark
        handle    = "#475569" if dark else "#CBD5E1"
        handle_hv = "#60A5FA" if dark else "#3B82F6"
        self._splitter.setStyleSheet(f"""
            QSplitter::handle {{ background-color: {handle}; }}
            QSplitter::handle:hover {{ background-color: {handle_hv}; }}
        """)

    def import_comments(self, comments: list) -> str:
        """Converte lista de Comment em HTML e carrega no editor. Retorna o HTML."""
        if not comments:
            return ""
        parts = ['<p style="color:#94A3B8;font-size:11px"><i>Importado dos comentários</i></p><hr/>']
        for c in comments:
            dt = c.created_at.strftime("%d/%m/%Y %H:%M")
            text_html = _html.escape(c.text).replace("\n", "<br>")
            parts.append(
                f'<p><b>{_html.escape(c.author)}</b>'
                f' <span style="color:#94A3B8;font-size:11px">· {dt}</span></p>'
                f'<p>{text_html}</p><hr/>'
            )
        result = "".join(parts)
        self.set_html(result)
        return result
