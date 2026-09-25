"""
DemandFlow - Widgets Reutilizáveis
Componentes visuais customizados para uso em toda a aplicação.
"""
import html as _html
import re as _re
from datetime import datetime as _dt, date as _date

import qtawesome as qta
from PyQt6.QtWidgets import (
    QProgressBar, QScrollArea, QWidget, QLabel, QFrame, QHBoxLayout, QVBoxLayout,
    QPushButton, QSizePolicy, QGraphicsDropShadowEffect, QLineEdit, QApplication,
    QStackedWidget, QDialog, QCheckBox, QDateEdit,
)
from PyQt6.QtCore import (
    Qt, QSize, QTimer, pyqtSignal, QPoint, QUrl, QEvent, QMimeData, QDate,
    QVariantAnimation, QPropertyAnimation, QEasingCurve,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPen, QBrush, QTextCursor, QTextCharFormat, QBitmap,
    QDesktopServices, QDrag,
)

from core.domain.entities import Demand, Status, Priority, Reminder
from core.domain.text_match import find_fuzzy_match_span, accent_insensitive_pattern
from core.servicenow import extract_number as _servicenow_number, demand_url as _servicenow_url
from infrastructure.services.file_service import DemandFileService
from presentation.widgets.spell_check import SpellCheckTextEdit


def animate_splitter_panel(splitter, panel_index: int, target_width: int, duration: int = 200, on_finished=None):
    """Anima suavemente o tamanho de UM painel dentro de um QSplitter — pra
    abrir/fechar um painel de preview "deslizando" em vez de aparecer/sumir
    na hora (mesma ideia das outras animações do app: minimizar/restaurar
    janela de demanda, arrastar pílula). QSplitter não tem uma propriedade
    de tamanho animável nativa do Qt, então isso interpola manualmente via
    QVariantAnimation, chamando setSizes() a cada passo.

    (Uma versão com QTimer + relógio próprios em vez de QVariantAnimation
    foi tentada — evitaria um efeito de "pulo" no primeiro quadro visto em
    alguns casos — mas causou um crash nativo real, reproduzido de forma
    consistente, quando chamada bem aninhada dentro de uma cadeia de
    sinal/slot no contexto completo do app. QVariantAnimation, mesmo com
    essa imperfeição ocasional, nunca crashou em nenhum teste — prudência
    acima de suavidade perfeita.)

    Guarda a animação num atributo do próprio splitter (não num dicionário
    à parte, que teria que ser gerenciado por quem chama) — assim ela vive
    exatamente enquanto o splitter viver, sem risco do Qt destruí-la
    sozinha enquanto uma referência Python antiga ainda aponta pra ela."""
    old = getattr(splitter, "_panel_reveal_anim", None)
    if old is not None:
        old.stop()

    sizes = splitter.sizes()
    if panel_index >= len(sizes):
        return None
    start_width = sizes[panel_index]

    anim = QVariantAnimation(splitter)
    anim.setDuration(duration)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.setStartValue(start_width)
    anim.setEndValue(target_width)

    def _apply(value):
        cur = splitter.sizes()
        if panel_index >= len(cur):
            return
        delta = value - cur[panel_index]
        cur[panel_index] = value
        # Tira/devolve a diferença do painel anterior (a lista/árvore
        # principal) — mantém a soma total igual, senão o splitter puxaria
        # largura de algum outro painel sem querer.
        other = panel_index - 1 if panel_index > 0 else panel_index + 1
        if 0 <= other < len(cur):
            cur[other] = max(0, cur[other] - delta)
        splitter.setSizes(cur)

    def _cleanup():
        if getattr(splitter, "_panel_reveal_anim", None) is anim:
            splitter._panel_reveal_anim = None

    anim.valueChanged.connect(_apply)
    anim.finished.connect(_cleanup)
    if on_finished:
        anim.finished.connect(on_finished)
    splitter._panel_reveal_anim = anim
    anim.start()
    return anim


def apply_card_shadow(widget, blur: int = 18, y_offset: int = 3, alpha: int = 35):
    """Sombra sutil de profundidade pra dar sensação de 'cartão elevado' em
    vez de chapado (mesma ideia de Notion/Linear/etc.) — troca a aparência
    "borda fina + fundo plano" por algo com um pouco mais de hierarquia
    visual. Estática (não anima no hover nem no clique): um efeito de sombra
    que muda de raio a cada quadro é visualmente melhor, mas
    QGraphicsDropShadowEffect é relativamente caro de repintar, e essa
    função é usada em elementos que podem se repetir várias vezes numa
    lista/kanban — então fica só no efeito estático, calculado uma vez na
    construção do widget, sem custo por quadro."""
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur)
    shadow.setOffset(0, y_offset)
    shadow.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(shadow)
    return shadow


class NavLiftWrapper(QWidget):
    """Envolve um botão de navegação da barra lateral e dá um efeito de
    'elevação' sutil: o botão sobe alguns pixels ao passar o mouse por cima,
    e permanece elevado enquanto for o item ativo (a aba atual) — solta e
    volta pra posição de repouso quando deixa de estar em hover e deixa de
    ser o ativo.

    Mesmo padrão de segurança das outras animações de item individual desse
    app (ver RiseInWrapper, usado antes pra entrada da lista de demandas):
    o invólucro tem ALTURA FIXA — o botão nunca sai da faixa que o
    QVBoxLayout da barra lateral já reservou pra ele — e só a POSIÇÃO do
    botão filho é animada via .move(), nunca nenhuma propriedade de
    layout."""

    _LIFT_PX = 4
    _DURATION_MS = 140

    def __init__(self, btn: QPushButton, btn_height: int, parent=None):
        super().__init__(parent)
        self._btn = btn
        self._btn_height = btn_height
        btn.setParent(self)
        self.setFixedHeight(btn_height + self._LIFT_PX)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn.move(0, self._LIFT_PX)

        self._is_active = False
        self._is_hover = False
        self._anim = None
        self._shadow_anim = None

        # Sombra que só aparece quando elevado (raio 0 em repouso) — reforça
        # a leitura de "levantou do chão" além do simples deslocamento.
        self._shadow = QGraphicsDropShadowEffect(btn)
        self._shadow.setOffset(0, 2)
        self._shadow.setColor(QColor(0, 0, 0, 60))
        self._shadow.setBlurRadius(0)
        # blurRadius 0 NÃO desliga o efeito — ele continua desenhando uma
        # cópia sólida deslocada (o offset) por baixo do texto/ícone o
        # tempo todo. Precisa desabilitar o efeito de verdade quando
        # inativo, senão sobra uma sombra "grudada" mesmo sem nenhum
        # desfoque.
        self._shadow.setEnabled(False)
        btn.setGraphicsEffect(self._shadow)

        btn.installEventFilter(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self._btn.resize(self.width(), self._btn_height)
        except RuntimeError:
            pass

    def eventFilter(self, obj, event):
        if obj is self._btn:
            et = event.type()
            if et == QEvent.Type.Enter:
                self._is_hover = True
                self._update_position()
            elif et == QEvent.Type.Leave:
                self._is_hover = False
                self._update_position()
        return super().eventFilter(obj, event)

    def set_active(self, active: bool):
        self._is_active = active
        self._update_position()

    def _update_position(self):
        # Se o mouse passa rápido (entra e sai antes da animação anterior
        # terminar), esse método é chamado de novo enquanto a animação
        # antiga ainda está rodando. Sem parar ela primeiro, as DUAS ficam
        # ativas ao mesmo tempo escrevendo na mesma propriedade (.pos()) —
        # qual delas "vence" cada quadro vira uma corrida, e dependendo do
        # timing o botão pode acabar preso elevado mesmo depois do mouse
        # ter saído. Parar a anterior antes de ler a posição atual garante
        # só uma animação rodando por vez, e o novo trajeto sempre começa de
        # onde o botão really está (mesmo no meio de um movimento).
        if self._anim is not None:
            self._anim.stop()
        if self._shadow_anim is not None:
            self._shadow_anim.stop()

        target_y = 0 if (self._is_active or self._is_hover) else self._LIFT_PX
        # A sombra só marca o item ATIVO (não qualquer um em hover) — com
        # hover também aparecendo, ficava "piscando" sombra em item que só
        # foi tocado de passagem, sem realmente ser selecionado.
        target_blur = 12 if self._is_active else 0
        try:
            cur = self._btn.pos()
        except RuntimeError:
            return

        if cur.y() != target_y:
            anim = QPropertyAnimation(self._btn, b"pos", self)
            anim.setDuration(self._DURATION_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(cur)
            anim.setEndValue(QPoint(0, target_y))
            self._anim = anim
            anim.start()

        if self._shadow.blurRadius() != target_blur:
            if target_blur > 0:
                self._shadow.setEnabled(True)   # liga ANTES de crescer

            sanim = QPropertyAnimation(self._shadow, b"blurRadius", self)
            sanim.setDuration(self._DURATION_MS)
            sanim.setEasingCurve(QEasingCurve.Type.OutCubic)
            sanim.setStartValue(self._shadow.blurRadius())
            sanim.setEndValue(target_blur)
            if target_blur == 0:
                # só desliga de vez DEPOIS de encolher até 0, senão a
                # sombra some de golpe no meio da transição.
                sanim.finished.connect(lambda: self._shadow.setEnabled(False))
            self._shadow_anim = sanim
            sanim.start()


class CardLiftWrapper(QWidget):
    """Mesma ideia do NavLiftWrapper (ver acima) — sobe um pouco no hover e
    fica 'selado' na posição elevada + sombra mais forte enquanto for o item
    selecionado — só que pra cartões de ALTURA VARIÁVEL (cada DemandListItem
    tem uma altura diferente dependendo do conteúdo: descrição, tags, barra
    de progresso etc.), em vez da altura fixa dos botões da barra lateral.

    Diferença de comportamento: o cartão já tem uma sombra sutil permanente
    (aplicada no próprio DemandListItem via apply_card_shadow) — em vez de
    ligar/desligar o efeito do zero, essa classe REAPROVEITA esse efeito já
    existente (um widget só aceita um efeito gráfico por vez) e só anima o
    raio dela entre o valor de repouso e um valor maior quando elevado.

    Como a lista inteira é reconstruída a cada busca/filtro, quem cria os
    wrappers (MainWindow) precisa chamar set_active(True) de novo no item
    certo depois de cada reconstrução, pra manter a seleção 'selada' mesmo
    trocando de instância de widget."""

    _LIFT_PX = 4
    _DURATION_MS = 160

    def __init__(self, item: QWidget, base_blur: int = 10, active_blur: int = 24, parent=None):
        super().__init__(parent)
        self._item = item
        self._base_blur = base_blur
        self._active_blur = active_blur
        item.setParent(self)
        self._item_height = max(1, item.sizeHint().height())
        self.setFixedHeight(self._item_height + self._LIFT_PX)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        item.move(0, self._LIFT_PX)

        self._is_active = False
        self._is_hover = False
        self._anim = None
        self._shadow_anim = None

        self._shadow = item.graphicsEffect()
        if not isinstance(self._shadow, QGraphicsDropShadowEffect):
            self._shadow = apply_card_shadow(item, blur=base_blur)

        item.installEventFilter(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self._item.resize(self.width(), self._item_height)
        except RuntimeError:
            pass

    def eventFilter(self, obj, event):
        if obj is self._item:
            et = event.type()
            if et == QEvent.Type.Enter:
                self._is_hover = True
                self._update()
            elif et == QEvent.Type.Leave:
                self._is_hover = False
                self._update()
        return super().eventFilter(obj, event)

    def set_active(self, active: bool):
        self._is_active = active
        self._update()

    def _update(self):
        # Mesma lição do NavLiftWrapper: parar a animação anterior antes de
        # começar outra, senão passadas rápidas do mouse deixam duas
        # animações brigando pela mesma propriedade e o cartão pode acabar
        # preso elevado.
        if self._anim is not None:
            self._anim.stop()
        if self._shadow_anim is not None:
            self._shadow_anim.stop()

        elevated = self._is_active or self._is_hover
        target_y = 0 if elevated else self._LIFT_PX
        target_blur = self._active_blur if elevated else self._base_blur

        try:
            cur = self._item.pos()
        except RuntimeError:
            return

        if cur.y() != target_y:
            anim = QPropertyAnimation(self._item, b"pos", self)
            anim.setDuration(self._DURATION_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(cur)
            anim.setEndValue(QPoint(0, target_y))
            self._anim = anim
            anim.start()

        if self._shadow is not None and self._shadow.blurRadius() != target_blur:
            sanim = QPropertyAnimation(self._shadow, b"blurRadius", self)
            sanim.setDuration(self._DURATION_MS)
            sanim.setEasingCurve(QEasingCurve.Type.OutCubic)
            sanim.setStartValue(self._shadow.blurRadius())
            sanim.setEndValue(target_blur)
            self._shadow_anim = sanim
            sanim.start()


class Toast(QFrame):
    """Notificação flutuante temporária ('toast'), no estilo Notion/Linear/
    Slack — usada pra confirmações que não pedem nenhuma decisão do usuário
    (ex.: 'Demanda salva'), que hoje só apareciam na barra de status (texto
    pequeno, fácil de não notar) e sem interromper com um diálogo modal
    (QMessageBox), que atrapalha o fluxo pra algo que é só um aviso.

    Desliza de baixo pra cima no canto inferior direito de `host`, fica
    visível por um tempo e desliza de volta sozinha. Só anima POSIÇÃO
    (.move() via QPropertyAnimation em b"pos") — de propósito não usa
    QGraphicsOpacityEffect junto (um widget só aceita um efeito gráfico por
    vez, e isso entraria em conflito com a sombra de profundidade aplicada
    via apply_card_shadow), então o "aparecer" é só o slide, sem fade."""

    _WIDTH = 300
    _MARGIN = 20
    _SLIDE_MS = 220

    def __init__(self, host: QWidget, message: str, kind: str = "success",
                 duration_ms: int = 3000, dark: bool = False):
        super().__init__(host)
        self._host = host
        self._duration_ms = duration_ms
        self._anim = None
        self.setObjectName("toast")
        self.setFixedWidth(self._WIDTH)

        icons = {
            "success": ("fa6s.circle-check",        "#10B981" if dark else "#059669"),
            "error":   ("fa6s.circle-exclamation",   "#EF4444" if dark else "#DC2626"),
            "info":    ("fa6s.circle-info",          "#60A5FA" if dark else "#3B82F6"),
        }
        icon_name, color = icons.get(kind, icons["success"])

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(qta.icon(icon_name, color=color).pixmap(18, 18))
        row.addWidget(ic, alignment=Qt.AlignmentFlag.AlignTop)
        lbl = QLabel(message)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(
            f"color: {'#E2E8F0' if dark else '#1E293B'}; font-size: 12px; "
            "font-weight: 500; background: transparent;"
        )
        row.addWidget(lbl, 1)

        self.setStyleSheet(f"""
            QFrame#toast {{
                background-color: {'#1E293B' if dark else '#FFFFFF'};
                border: 1px solid {'#334155' if dark else '#E2E8F0'};
                border-left: 3px solid {color};
                border-radius: 10px;
            }}
        """)
        apply_card_shadow(self, blur=24, y_offset=4, alpha=45)
        self.adjustSize()

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self._slide_out)

    def show_animated(self, stack_offset: int = 0):
        try:
            host_rect = self._host.rect()
        except RuntimeError:
            return
        x = host_rect.width() - self.width() - self._MARGIN
        y_final = host_rect.height() - self.height() - self._MARGIN - stack_offset
        y_start = host_rect.height() + 10
        self.move(x, y_start)
        self.show()
        self.raise_()

        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(self._SLIDE_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(QPoint(x, y_start))
        anim.setEndValue(QPoint(x, y_final))
        self._anim = anim
        anim.start()
        self._dismiss_timer.start(self._duration_ms)

    def _slide_out(self):
        try:
            host_rect = self._host.rect()
        except RuntimeError:
            return
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(self._SLIDE_MS)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.setStartValue(self.pos())
        anim.setEndValue(QPoint(self.x(), host_rect.height() + 10))
        anim.finished.connect(self.deleteLater)
        self._anim = anim
        anim.start()


def show_toast(host: QWidget, message: str, kind: str = "success",
                duration_ms: int = 3000, dark: bool = False) -> Toast:
    """Mostra um Toast sobre `host` (a janela/página onde ele deve
    aparecer — se posiciona relativo ao `host.rect()`). Empilha acima de
    toasts já visíveis no mesmo host, em vez de sobrepor."""
    stack = getattr(host, "_active_toasts", None)
    if stack is None:
        stack = []
        host._active_toasts = stack

    offset = sum(t.height() + 10 for t in stack if t is not None)
    toast = Toast(host, message, kind=kind, duration_ms=duration_ms, dark=dark)
    stack.append(toast)

    def _remove():
        if toast in stack:
            stack.remove(toast)
    toast.destroyed.connect(_remove)

    toast.show_animated(stack_offset=offset)
    return toast


def _plain_text(html: str) -> str:
    """Remove tags HTML e decodifica entidades, retornando texto simples."""
    text = _re.sub(r'<[^>]+>', ' ', html)
    text = _html.unescape(text)
    return _re.sub(r'\s+', ' ', text).strip()


def _highlight_html(text: str, query: str, dark: bool) -> str:
    """Escapa `text` e destaca a parte que bateu com a busca: ocorrências
    exatas (case-insensitive) do texto digitado, ou — se não houver nenhuma —
    só o trecho da palavra que bateu por correspondência aproximada (mesmo
    critério tolerante a erro de digitação usado no filtro da lista), não a
    palavra inteira — deixa claro qual pedaço realmente casou com a busca."""
    if not query:
        return text  # sem destaque: texto puro, QLabel renderiza sem escapar

    # Tom suave (não um amarelo berrante) + negrito — destaca sem gritar,
    # mantendo a cor de texto original do label.
    bg = "#5C3A0A" if dark else "#FEF3C7"

    def _wrap(s: str) -> str:
        return f'<span style="background-color:{bg}; font-weight:600; border-radius:2px;">{_html.escape(s)}</span>'

    matches = list(_re.finditer(accent_insensitive_pattern(query), text, _re.IGNORECASE))
    if matches:
        out, last = [], 0
        for m in matches:
            out.append(_html.escape(text[last:m.start()]))
            out.append(_wrap(m.group(0)))
            last = m.end()
        out.append(_html.escape(text[last:]))
        return "".join(out)

    if len(query) >= 6:
        found = find_fuzzy_match_span(query, text, 1)
        if found:
            m, span_len = found
            end = m.start() + span_len
            return (
                _html.escape(text[:m.start()]) + _wrap(text[m.start():end]) + _html.escape(text[end:])
            )

    return text  # busca sem match: texto puro, evita exibir &quot; etc. literalmente


def highlight_matches_in_text_edit(text_edit, query: str, dark: bool):
    """Destaca ocorrências de `query` dentro de um QTextEdit que já tem
    conteúdo (possivelmente HTML rico — negrito, links, imagens) carregado.
    Diferente de `_highlight_html`, opera no QTextDocument já parseado via
    QTextCursor — não mexe na string HTML, então nunca corrompe formatação
    existente. Se não achar nenhuma ocorrência exata, tenta destacar só o
    trecho que bate por correspondência aproximada (não a palavra inteira)."""
    if not query:
        return
    doc = text_edit.document()
    fmt = QTextCharFormat()
    fmt.setBackground(QColor("#5C3A0A" if dark else "#FEF3C7"))
    fmt.setFontWeight(QFont.Weight.DemiBold)

    # Regex accent-insensitive em vez de doc.find() (que só ignora
    # maiúscula/minúscula) — "gas" precisa achar "gás" no texto.
    found_any = False
    plain = doc.toPlainText()
    for m in _re.finditer(accent_insensitive_pattern(query), plain, _re.IGNORECASE):
        hcursor = QTextCursor(doc)
        hcursor.setPosition(m.start())
        hcursor.setPosition(m.end(), QTextCursor.MoveMode.KeepAnchor)
        hcursor.mergeCharFormat(fmt)
        found_any = True

    if not found_any and len(query) >= 6:
        found = find_fuzzy_match_span(query, doc.toPlainText(), 1)
        if found:
            m, span_len = found
            hcursor = QTextCursor(doc)
            hcursor.setPosition(m.start())
            hcursor.setPosition(m.start() + span_len, QTextCursor.MoveMode.KeepAnchor)
            hcursor.mergeCharFormat(fmt)


# ─── Badge Label ──────────────────────────────────────────────────────────────

class BadgeLabel(QLabel):
    """Pill badge com cor de fundo e texto."""

    def __init__(self, text: str, bg: str, fg: str, parent=None):
        super().__init__(text, parent)
        self.setStyleSheet(f"""
            QLabel {{
                background-color: {bg};
                color: {fg};
                border-radius: 10px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: 600;
            }}
        """)
        self.setFixedHeight(20)


def status_badge(status: Status) -> BadgeLabel:
    bgs = {
        Status.NAO_INICIADA: "#F3F4F6", Status.EM_ANDAMENTO: "#DBEAFE",
        Status.AGUARDANDO:   "#FEF3C7", Status.BLOQUEADA:    "#FEE2E2",
        Status.CONCLUIDA:    "#D1FAE5", Status.CANCELADA:    "#F9FAFB",
    }
    return BadgeLabel(
        f"{status.icon} {status.label}",
        bgs.get(status, "#F3F4F6"),
        status.color,
    )


def priority_badge(priority: Priority) -> BadgeLabel:
    bgs = {
        Priority.BAIXA:   "#F3F4F6", Priority.MEDIA:   "#DBEAFE",
        Priority.ALTA:    "#FEF3C7", Priority.CRITICA: "#FEE2E2",
    }
    return BadgeLabel(priority.label, bgs.get(priority, "#F3F4F6"), priority.color)


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    """'#60A5FA' + 0.15 -> 'rgba(96,165,250,0.15)' — QSS aceita alpha via
    #AARRGGBB (alpha PRIMEIRO), não #RRGGBBAA como CSS web, então só colar
    os dois hex dá uma cor errada; rgba() evita essa pegadinha."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r},{g},{b},{alpha})"


# ─── Stat Card ────────────────────────────────────────────────────────────────

class StatCard(QFrame):
    clicked = pyqtSignal()

    def __init__(self, label: str, value: str, color: str,
                 icon: str = "", dark: bool = False, clickable: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setFixedHeight(90)
        self._clickable = clickable
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("Clique para ver essas demandas")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(0)

        lbl = QLabel(label)
        lbl.setStyleSheet(f"color: {'#94A3B8' if dark else '#64748B'}; font-size: 12px; font-weight: 500;")
        top.addWidget(lbl)
        top.addStretch()

        if icon:
            # Chip com fundo translúcido da cor do card + ícone qtawesome —
            # antes era um emoji cru (📋/⚠️/✅/🔴), que rendeiza diferente
            # (e destoa do resto, flat/vetorial) em cada sistema.
            ico = QLabel()
            ico.setFixedSize(32, 32)
            ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ico.setPixmap(qta.icon(icon, color=color).pixmap(16, 16))
            ico.setStyleSheet(f"""
                QLabel {{
                    background-color: {_hex_to_rgba(color, 0.16 if dark else 0.12)};
                    border-radius: 8px;
                }}
            """)
            top.addWidget(ico)

        layout.addLayout(top)

        val_lbl = QLabel(str(value))
        val_lbl.setStyleSheet(f"color: {color}; font-size: 28px; font-weight: 700;")
        layout.addWidget(val_lbl)
        layout.addStretch()

        # border-top-left-radius/border-bottom-left-radius zerados: sem
        # isso, a faixa colorida da esquerda segue a curva INTEIRA do
        # border-radius de 12px do card (herdado de QFrame#card no
        # stylesheet.py) e vira um "gancho" curvo em cada ponta — parece
        # um colchete "[" em vez de uma faixa reta. Zerar só os dois
        # cantos da esquerda deixa a faixa reta de cima a baixo, mantendo
        # os cantos da direita arredondados normalmente.
        hover_rule = f"""
            QFrame#card:hover {{
                background-color: {_hex_to_rgba(color, 0.07 if dark else 0.05)};
            }}
        """ if clickable else ""
        self.setStyleSheet(self.styleSheet() + f"""
            QFrame#card {{
                border-left: 4px solid {color};
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
            }}
            {hover_rule}
        """)
        apply_card_shadow(self, blur=14, y_offset=2, alpha=16)

    def mousePressEvent(self, event):
        if self._clickable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ─── Mini Bar Chart ───────────────────────────────────────────────────────────

class MiniBarChart(QWidget):
    bar_clicked = pyqtSignal(object)   # emite item["key"] (ou item["label"] se não houver key)

    def __init__(self, data: list[dict], title: str = "", dark: bool = False, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        if title:
            t = QLabel(title)
            t.setStyleSheet(f"color: {'#94A3B8' if dark else '#64748B'}; font-size: 12px; font-weight: 600;")
            layout.addWidget(t)

        max_val = max((d["value"] for d in data), default=1) or 1

        for item in data:
            item_frame = QFrame()
            item_frame.setObjectName("mbc_item")
            item_frame.setCursor(Qt.CursorShape.PointingHandCursor)
            # Policy "Minimum" em vez do padrão "Preferred": sem isso, quando a
            # janela fica pequena demais pra caber todas as linhas do card
            # (ex: "Por Status" com 6 itens), o layout comprime cada linha
            # abaixo do que o texto precisa em vez de deixar o card crescer /
            # rolar — o resultado é texto cortado/sobreposto.
            item_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            item_frame.setStyleSheet(
                "QFrame#mbc_item { background: transparent; border-radius: 4px; }"
                f"QFrame#mbc_item:hover {{ background: {'#1E293B' if dark else '#F8FAFC'}; }}"
            )
            row = QVBoxLayout(item_frame)
            row.setContentsMargins(4, 3, 4, 3)
            row.setSpacing(3)

            header = QHBoxLayout()
            name_lbl = QLabel()
            name_lbl.setStyleSheet(f"font-size: 12px; color: {'#E2E8F0' if dark else '#1E293B'}; background: transparent;")
            # Elide em vez de word-wrap: um nome de categoria comprido (texto
            # livre, digitado pelo usuário — bem diferente dos rótulos curtos
            # e fixos de Status/Prioridade) com wrap ainda PODE inflar o
            # sizeHint do card e empurrar a linha toda dos 3 gráficos além do
            # viewport, precisando de scroll horizontal. Elidido, o label
            # nunca pede mais largura do que a que ele de fato recebeu.
            full_label = item["label"]
            def _elide_mbc_name(event, lbl=name_lbl, text=full_label):
                fm = QFontMetrics(lbl.font())
                lbl.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, lbl.width()))
                QLabel.resizeEvent(lbl, event)
            name_lbl.resizeEvent = _elide_mbc_name
            name_lbl.setToolTip(full_label)
            val_lbl  = QLabel(str(item["value"]))
            val_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {'#94A3B8' if dark else '#64748B'}; background: transparent;")
            val_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            header.addWidget(name_lbl, 1)
            header.addWidget(val_lbl)
            row.addLayout(header)

            track = QFrame()
            track.setFixedHeight(6)
            track.setStyleSheet(f"background: {'#334155' if dark else '#F1F5F9'}; border-radius: 3px;")

            bar_w = QWidget(track)
            bar_w.setFixedHeight(6)
            pct = int(item["value"] / max_val * 100)
            color = item.get("color", "#3B82F6")
            bar_w.setStyleSheet(f"background: {color}; border-radius: 3px;")

            def resize_bar(ev=None, bw=bar_w, tr=track, p=pct):
                w = tr.width()
                if w > 0:
                    bw.setFixedWidth(max(4, int(w * p / 100)))
            track.resizeEvent = resize_bar
            resize_bar()

            row.addWidget(track)

            key = item.get("key", item["label"])
            item_frame.mouseDoubleClickEvent = lambda _, k=key: self.bar_clicked.emit(k)

            layout.addWidget(item_frame)

        layout.addStretch()


# ─── Demand List Item ─────────────────────────────────────────────────────────

class DemandListItem(QFrame):
    selected      = pyqtSignal(object)
    double_clicked = pyqtSignal(object)

    def __init__(self, demand: Demand, dark: bool = False, parent=None, search_query: str = ""):
        super().__init__(parent)
        self.demand = demand
        self._dark = dark
        self._search_query = search_query.strip()
        self.setObjectName("card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._build()

    def _build(self):
        d = self.demand
        root = QVBoxLayout(self)
        # Card mais compacto (margem/espaçamento menores + descrição fora da
        # lista, ver abaixo) — pedido do usuário pra caber mais demandas na
        # tela sem rolar tanto. Fácil de reverter: é só isso e o bloco da
        # descrição comentado logo abaixo.
        root.setContentsMargins(16, 9, 16, 9)
        root.setSpacing(5)

        # ── Top row: badges ──────────────────────────────────────────────────
        badges = QHBoxLayout()
        badges.setSpacing(6)
        badges.addWidget(status_badge(d.status))
        badges.addWidget(priority_badge(d.priority))

        if d.is_overdue:
            badges.addWidget(BadgeLabel("Atrasada", "#FEE2E2", "#F87171"))
        if d.is_inactive:
            days = d.days_since_activity
            badges.addWidget(BadgeLabel(f"Inativa {days}d", "#FEF3C7", "#FBBF24"))
        badges.addStretch()

        sn_number = _servicenow_number(d.title)
        if sn_number:
            sn_btn = QPushButton()
            sn_btn.setIcon(qta.icon("fa6s.arrow-up-right-from-square",
                                    color="#64748B" if self._dark else "#94A3B8"))
            sn_btn.setIconSize(QSize(15, 15))
            sn_btn.setFixedSize(26, 26)
            sn_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            sn_btn.setToolTip(f"Abrir {sn_number} no ServiceNow")
            sn_btn.setStyleSheet(f"""
                QPushButton {{ border: none; border-radius: 4px; background: transparent; padding: 0; }}
                QPushButton:hover {{ background: {'#334155' if self._dark else '#E2E8F0'}; }}
            """)
            sn_btn.clicked.connect(
                lambda _, n=sn_number: QDesktopServices.openUrl(QUrl(_servicenow_url(n)))
            )
            badges.addWidget(sn_btn)

        root.addLayout(badges)

        # ── Title ────────────────────────────────────────────────────────────
        title = QLabel(_highlight_html(d.title, self._search_query, self._dark))
        title.setStyleSheet(f"font-weight: 600; font-size: 14px; color: {'#E2E8F0' if self._dark else '#0F172A'};")
        title.setWordWrap(True)
        root.addWidget(title)

        # Descrição tirada da lista (fica só no detalhe da demanda) — numa
        # lista o objetivo é escanear rápido, e ela só somava altura sem
        # ajudar muito nisso. Pra voltar: descomentar este bloco.
        # if d.description:
        #     plain = _plain_text(d.description)
        #     desc_text = plain[:250] + ("…" if len(plain) > 250 else "")
        #     desc = QLabel(_highlight_html(desc_text, self._search_query, self._dark))
        #     desc.setStyleSheet(f"color: {'#94A3B8' if self._dark else '#64748B'}; font-size: 12px;")
        #     desc.setWordWrap(True)
        #     root.addWidget(desc)

        # ── Meta row ─────────────────────────────────────────────────────────
        meta = QHBoxLayout()
        meta.setSpacing(10)
        _ic = "#64748B" if self._dark else "#9CA3AF"
        for icon_name, val in [
            ("fa6s.user",     d.responsible or "—"),
            ("fa6s.building", d.client or "—"),
            ("fa6s.folder",   d.category),
            ("fa6s.clock",    f"{d.real_hours}/{d.estimated_hours}h"),
            ("fa6s.calendar", d.deadline.strftime("%d/%m/%Y")),
        ]:
            item_row = QHBoxLayout()
            item_row.setSpacing(3)
            item_row.setContentsMargins(0, 0, 0, 0)
            ic = QLabel()
            ic.setPixmap(qta.icon(icon_name, color=_ic).pixmap(11, 11))
            vl = QLabel(val)
            vl.setStyleSheet(f"color: {_ic}; font-size: 11px;")
            item_row.addWidget(ic)
            item_row.addWidget(vl)
            meta.addLayout(item_row)
        meta.addStretch()
        root.addLayout(meta)

        # ── Tags ─────────────────────────────────────────────────────────────
        if d.tags:
            tags_row = QHBoxLayout()
            tags_row.setSpacing(4)
            for t in d.tags[:6]:
                tl = QLabel(f"#{t}")
                tl.setStyleSheet(f"""
                    background: {'#334155' if self._dark else '#F1F5F9'};
                    color: {'#94A3B8' if self._dark else '#64748B'};
                    border-radius: 10px; padding: 1px 8px; font-size: 11px;
                """)
                tags_row.addWidget(tl)
            tags_row.addStretch()
            root.addLayout(tags_row)

        # ── Progress bar ─────────────────────────────────────────────────────
        if d.estimated_hours > 0:
            real_pct = d.real_hours / d.estimated_hours * 100
            pct = min(100, int(real_pct))

            pb = QProgressBar()
            pb.setRange(0, 100)
            pb.setValue(pct)
            pb.setTextVisible(False)
            pb.setFixedHeight(4)

            color = "#DC2626" if real_pct > 100 else "#3B82F6"

            pb.setStyleSheet(f"""
                QProgressBar {{
                    border: none;
                    border-radius: 2px;
                    background: {'#334155' if self._dark else '#E2E8F0'};
                }}

                QProgressBar::chunk {{
                    background: {color};
                    border-radius: 2px;
                }}
            """)

            root.addWidget(pb)

        # left-border color based on urgency (tons pastéis)
        if d.is_overdue:
            bg      = "#2D0A0A" if self._dark else "#FFF5F5"
            border  = "#F87171"
            bg_hover= "#3D1010" if self._dark else "#FEE2E2"
        elif d.is_inactive:
            bg      = "#2D1F00" if self._dark else "#FFFBEB"
            border  = "#FBBF24"
            bg_hover= "#3D2A00" if self._dark else "#FEF3C7"
        else:
            # Sem alarme: faixa reflete a cor do status em vez de sumir.
            bg      = "#1E293B" if self._dark else "#FFFFFF"
            border  = d.status.color
            bg_hover= "#1E2D40" if self._dark else "#F8FAFC"

        # Cantos da esquerda retos: sem isso, a faixa de urgência segue a
        # curva do border-radius do card e vira um "gancho" tipo colchete
        # "[" em vez de uma faixa reta (ver mesmo comentário em StatCard).
        self.setStyleSheet(f"""
            QFrame#card {{
                background-color: {bg};
                border-left: 4px solid {border};
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
                margin-bottom: 2px;
            }}
            QFrame#card:hover {{
                background-color: {bg_hover};
            }}
        """)
        apply_card_shadow(self, blur=8, y_offset=1, alpha=10)

    def mousePressEvent(self, event):
        self.selected.emit(self.demand)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Guard: widget may be deleted between single and double click
        # (e.g. if _on_demand_selected triggered a list rebuild)
        try:
            demand = self.demand
        except RuntimeError:
            return
        self.double_clicked.emit(demand)
        try:
            super().mouseDoubleClickEvent(event)
        except RuntimeError:
            pass



# ─── Kanban Card ──────────────────────────────────────────────────────────────

# Tipo MIME usado só entre KanbanCard (fonte do arraste) e as colunas do
# Kanban (alvo do drop, em main_window.py) — string arbitrária, só precisa
# ser única o bastante pra não colidir com um drag de outro widget/app.
KANBAN_CARD_MIME = "application/x-demandflow-kanban-card"


class KanbanCard(QFrame):
    clicked      = pyqtSignal(object)

    def __init__(self, demand: Demand, dark: bool = False, parent=None):
        super().__init__(parent)
        self.demand = demand
        self._dark  = dark
        self.setObjectName("kanban_card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # False de propósito: o card não é ele mesmo um alvo de drop — isso
        # deixa o evento borbulhar pra coluna (QFrame#kanban_column), que é
        # quem realmente aceita o card sendo solto em cima.
        self.setAcceptDrops(False)
        self._drag_start_pos = None
        self._build()

    def _build(self):
        d = self.demand

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Título
        title = QLabel(d.title)
        title.setWordWrap(True)
        title.setObjectName("kanban_title")
        root.addWidget(title)

        # Prioridade
        root.addWidget(priority_badge(d.priority))

        # Espaçador
        root.addStretch()

        # Responsável
        resp = QLabel(d.responsible or "Sem responsável")
        resp.setObjectName("kanban_meta")
        root.addWidget(resp)

        # Rodapé
        footer = QHBoxLayout()

        deadline = QLabel(
            d.deadline.strftime("%d/%m")
        )
        deadline.setObjectName("kanban_deadline")

        progress = QLabel(
            f"{d.real_hours:.0f}/{d.estimated_hours:.0f}h"
        )
        progress.setObjectName("kanban_meta")

        footer.addWidget(deadline)
        footer.addStretch()
        footer.addWidget(progress)

        root.addLayout(footer)

        # Indicador atraso
        if d.is_overdue:
            overdue = QLabel("ATRASADA")
            overdue.setObjectName("kanban_overdue")
            root.insertWidget(1, overdue)

        if d.is_overdue:
            bg     = "#2D0A0A" if self._dark else "#FFF5F5"
            border = "1px solid #F87171"
            left   = "4px solid #F87171"
        elif d.is_inactive:
            bg     = "#2D1F00" if self._dark else "#FFFBEB"
            border = "1px solid #FBBF24"
            left   = "4px solid #FBBF24"
        else:
            # Sem alarme: faixa reflete a cor do status em vez de sumir.
            bg     = "#1E293B" if self._dark else "#FFFFFF"
            border = f"1px solid {'#334155' if self._dark else '#E2E8F0'}"
            left   = f"4px solid {d.status.color}"

        # Cantos da esquerda retos quando tem faixa de urgência (mesmo
        # motivo do StatCard/DemandListItem) — sem isso ela segue a curva
        # do border-radius e vira um "gancho" tipo colchete "[".
        left_radius = "0px" if left != "none" else "8px"
        self.setStyleSheet(f"""
            QFrame#kanban_card {{
                background: {bg};
                border: {border};
                border-left: {left};
                border-radius: 8px;
                border-top-left-radius: {left_radius};
                border-bottom-left-radius: {left_radius};
                margin-bottom: 2px;
            }}
            QFrame#kanban_card:hover {{
                background: {'#2D3748' if self._dark else '#F8FAFC'};
            }}
        """)
        apply_card_shadow(self, blur=10, y_offset=1, alpha=14)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        # Só inicia o arraste depois de passar do threshold padrão do SO —
        # sem isso um clique com a mão levemente trêmula já dispararia um
        # drag em vez de deixar o duplo-clique (abrir a demanda) acontecer.
        if (self._drag_start_pos is not None
                and event.buttons() & Qt.MouseButton.LeftButton
                and (event.pos() - self._drag_start_pos).manhattanLength()
                    >= QApplication.startDragDistance()):
            self._start_drag()
            return
        super().mouseMoveEvent(event)

    def _start_drag(self):
        start_pos = self._drag_start_pos
        self._drag_start_pos = None

        mime = QMimeData()
        mime.setData(KANBAN_CARD_MIME, str(self.demand.id).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        pixmap = self.grab()
        drag.setPixmap(pixmap)
        drag.setHotSpot(start_pos or QPoint(pixmap.width() // 2, pixmap.height() // 2))

        # Esconde o card original enquanto arrasta — o QDrag já mostra uma
        # cópia (pixmap) seguindo o cursor; sem isso os dois apareciam ao
        # mesmo tempo, o original "parado" e a cópia se movendo por cima.
        self.setVisible(False)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            # Se o drop foi aceito, a coluna já reconstruiu o board inteiro
            # e este widget pode já ter sido destruído (deleteLater) — só
            # reexibe se ele sobreviveu (drag cancelado / solto fora de um
            # alvo válido / solto na mesma coluna).
            try:
                self.setVisible(True)
            except RuntimeError:
                pass

    def mouseDoubleClickEvent(self, event):
        try:
            self.clicked.emit(self.demand)
        except Exception as e:
            print(e)
        super().mouseDoubleClickEvent(event)

class AITextEdit(QWidget):
    """
    QTextEdit com botão ✨ de reescrita por IA ao lado.
    Uso: substitui QTextEdit/QPlainTextEdit nos formulários.
    """
    def __init__(self, placeholder: str = "", context: str = "",
                 ai_service=None, dark: bool = False,
                 fixed_height: int = 80, parent=None):
        super().__init__(parent)
        self._ai_service = ai_service
        self._context    = context
        self._dark       = dark

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.editor = SpellCheckTextEdit()
        self.editor.setPlaceholderText(placeholder)
        self.editor.setFixedHeight(fixed_height)
        layout.addWidget(self.editor, alignment=Qt.AlignmentFlag.AlignTop)

        self._btn = QPushButton()
        self._btn.setIcon(qta.icon("fa6s.wand-magic-sparkles", color="white"))
        self._btn.setToolTip("Reescrever com IA")
        self._btn.setFixedSize(28, 28)
        self._btn.setAutoDefault(False)
        self._btn.setStyleSheet("""
            QPushButton {
                background: #8B5CF6;
                color: white;
                border: none;
                border-radius: 6px;
            }
            QPushButton:hover { background: #7C3AED; }
            QPushButton:disabled { background: #6B7280; }
        """)
        self._btn.clicked.connect(self._rewrite)
        self._btn.setVisible(bool(ai_service and ai_service.is_configured()))
        layout.addWidget(self._btn, alignment=Qt.AlignmentFlag.AlignTop)

    def set_ai_service(self, ai_service):
        self._ai_service = ai_service
        self._btn.setVisible(bool(ai_service and ai_service.is_configured()))

    def toPlainText(self) -> str:
        return self.editor.toPlainText()

    def setPlainText(self, text: str):
        self.editor.setPlainText(text)

    def clear(self):
        self.editor.clear()

    def _rewrite(self):
        if not self.editor.toPlainText().strip():
            return
        if not (self._ai_service and self._ai_service.is_configured()):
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
        btn_global = self._btn.mapToGlobal(QPoint(0, 0))
        x = btn_global.x() - popup.width() + self._btn.width()
        y = btn_global.y() - popup.height() - 6
        popup.move(x, y)
        popup.show()
        inp.setFocus()

    def _run_rewrite(self, instruction: str):
        text = self.editor.toPlainText().strip()
        if not text:
            return
        self._btn.setEnabled(False)
        QApplication.processEvents()
        try:
            rewritten = self._ai_service.rewrite_text(text, instruction)
            self.editor.setPlainText(rewritten)
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Erro IA", str(e))
        finally:
            self._btn.setEnabled(True)


class MilestoneCalendarItem(QFrame):
    clicked = pyqtSignal(object)

    def __init__(self, demand, milestone, dark=False, parent=None):
        super().__init__(parent)

        self.demand = demand
        self.milestone = milestone

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("card")

        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)

        title = QLabel(demand.title)
        title.setStyleSheet("font-weight: 700;")
        title.setWordWrap(True)

        status_ic = QLabel()
        status_color = "#22C55E" if milestone.done else "#3B82F6"
        status_ic.setPixmap(
            qta.icon(
                "fa6s.circle-check" if milestone.done else "fa6s.circle",
                color=status_color
            ).pixmap(14, 14)
        )
        lbl = QLabel(f"Milestone: {milestone.title}")
        lbl.setWordWrap(True)
        milestone_row = QHBoxLayout()
        milestone_row.setSpacing(6)
        milestone_row.addWidget(status_ic)
        milestone_row.addWidget(lbl, 1)

        v.addWidget(title)
        v.addLayout(milestone_row)
        apply_card_shadow(self, blur=12, y_offset=2, alpha=25)

    def mouseDoubleClickEvent(self, event):
        self.clicked.emit(self.demand)
        super().mouseDoubleClickEvent(event)


class ReminderCalendarItem(QFrame):
    clicked = pyqtSignal(object)  # emite a demand

    def __init__(self, demand, reminder, dark=False, parent=None):
        super().__init__(parent)
        self.demand   = demand
        self.reminder = reminder
        self._dark    = dark
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._build()

    def _build(self):
        self.setObjectName("reminder_cal_item")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(8)

        icon = QLabel()
        icon.setPixmap(qta.icon("fa6s.bell", color="#7C3AED").pixmap(16, 16))
        layout.addWidget(icon)

        info = QVBoxLayout()
        info.setSpacing(1)

        title = QLabel(self.reminder.title)
        title.setWordWrap(True)
        title.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {'#C084FC' if self._dark else '#7C3AED'};")
        info.addWidget(title)

        # Mostra de qual demanda é
        demand_lbl = QLabel(f"↳ {self.demand.title}")
        demand_lbl.setStyleSheet(
            f"font-size: 11px; color: {'#94A3B8' if self._dark else '#9CA3AF'};"
        )
        demand_lbl.setWordWrap(True)
        info.addWidget(demand_lbl)

        if self.reminder.note:
            note = QLabel(self.reminder.note)
            note.setStyleSheet(
                f"font-size: 11px; color: {'#94A3B8' if self._dark else '#9CA3AF'};"
            )
            note.setWordWrap(True)
            info.addWidget(note)

        layout.addLayout(info, 1)
        apply_card_shadow(self, blur=12, y_offset=2, alpha=20)

    def mouseDoubleClickEvent(self, event):
        self.clicked.emit(self.demand)
        super().mouseDoubleClickEvent(event)

class DemandPreviewPanel(QFrame):
    open_requested        = pyqtSignal(object)
    # Emitido quando algo muda a partir de uma ação rápida feita DENTRO do
    # próprio preview (ex.: novo lembrete pelo atalho) — quem incorporou o
    # painel (MainWindow) escuta pra atualizar contadores/badges em outras
    # telas (Kanban, lista), mesmo padrão do demand_updated do diálogo de
    # detalhes completo.
    demand_updated         = pyqtSignal(object)
    # Emitido quando set_demand() termina de montar TUDO (inclusive a parte
    # pesada, adiada — ver _build_file_manager) — quem for animar a abertura
    # desse painel deve esperar esse sinal antes de começar a animação, senão
    # a montagem pesada (mexe em disco, relayout de uma árvore de arquivos)
    # compete com os primeiros quadros da animação e ela sai "pulando".
    content_ready         = pyqtSignal()

    def __init__(self, dark=False, parent=None):
        super().__init__(parent)
        self._dark    = dark
        self._demand  = None
        self._fs      = None
        self._uc      = None
        self.setObjectName("card")
        self.setMinimumWidth(260)
        self.setMaximumWidth(500)
        self._build()
        apply_card_shadow(self, blur=24, y_offset=0, alpha=25)

    def _build(self):
        # QStackedWidget com duas páginas: o conteúdo de verdade, e uma
        # página de "carregando" (ícone girando) — quem abre esse painel
        # (MainWindow) mostra a página de carregando ENQUANTO o painel ainda
        # está deslizando pra abrir, e só troca pra página de conteúdo
        # depois que a animação termina E o conteúdo (inclusive a parte
        # pesada, a lista de arquivos recentes) já está pronto. Sem isso, o
        # conteúdo real ficava sendo "revelado" aos poucos conforme o painel
        # abria, em vez de aparecer de uma vez já formado — mesmo padrão já
        # usado no preview de arquivo (ver show_loading em file_preview.py).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._stack = QStackedWidget()
        outer.addWidget(self._stack)

        # Conteúdo dentro de um QScrollArea: virou um "resumo" com várias
        # seções (descrição, info, horas, arquivos recentes) — em vez de só
        # a árvore de arquivos (que sozinha esticava pra preencher o painel
        # inteiro), a altura total agora varia com o que cada demanda tem, e
        # pode passar do que cabe num painel estreito/janela baixa.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        # WA_NoSystemBackground em vez de QSS "background: transparent" —
        # com Fusion + stylesheet de app, um ancestral com fundo
        # transparente via QSS quebra o QSS de certos descendentes (mesmo
        # bug já visto com tooltips em pills_container, em main_window.py —
        # aqui apareceu no #btn_primary "Detalhes": o texto branco pintava,
        # mas o fundo azul sumia, ficando ilegível). Este atributo consegue
        # o mesmo efeito visual (deixa o fundo do pai aparecer) sem QSS.
        content.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        content.setAutoFillBackground(False)
        self._layout = QVBoxLayout(content)
        self._layout.setContentsMargins(14, 14, 14, 14)
        self._layout.setSpacing(10)

        # ── Header ────────────────────────────────────────────────────────
        hdr = QHBoxLayout()
        self._title_lbl = QLabel("—")

        self._title_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; "
        )
        self._title_lbl.setWordWrap(True)
        hdr.addWidget(self._title_lbl, 1)

        _ic = "#94A3B8" if self._dark else "#64748B"
        close_btn = QPushButton()
        close_btn.setIcon(qta.icon("fa6s.xmark", color=_ic))
        close_btn.setFixedSize(24, 24)
        close_btn.setStyleSheet("border: none; background: transparent;")
        close_btn.setAutoDefault(False)
        close_btn.clicked.connect(lambda: self.setVisible(False))
        hdr.addWidget(close_btn)
        self._layout.addLayout(hdr)

        # ── Badges ────────────────────────────────────────────────────────
        self._badges_row = QHBoxLayout()
        self._badges_row.setSpacing(4)
        self._layout.addLayout(self._badges_row)

        # ── Descrição — resumo de contexto, o preview não tinha nenhum ────
        self._desc_lbl = QLabel()
        self._desc_lbl.setWordWrap(True)
        # PlainText explícito: sem isso, o texto escapado (_html.escape lá
        # embaixo) às vezes não batia com a heurística de "isto é rich
        # text" do Qt (precisa parecer HTML de verdade, com uma tag) — daí
        # os "&quot;" apareciam literais na tela em vez de virar aspas.
        self._desc_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._desc_lbl.setStyleSheet(
            f"font-size: 12px; color: {'#94A3B8' if self._dark else '#64748B'}; background: transparent;"
        )
        self._desc_lbl.hide()
        self._layout.addWidget(self._desc_lbl)

        sep0 = QFrame()
        sep0.setFrameShape(QFrame.Shape.HLine)
        sep0.setStyleSheet(f"color: {'#334155' if self._dark else '#E2E8F0'};")
        self._layout.addWidget(sep0)

        # ── Info ──────────────────────────────────────────────────────────
        self._info_widget = QWidget()
        self._info_widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._info_widget.setAutoFillBackground(False)
        self._info_layout = QVBoxLayout(self._info_widget)
        self._info_layout.setContentsMargins(0, 0, 0, 0)
        self._info_layout.setSpacing(4)
        self._layout.addWidget(self._info_widget)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {'#334155' if self._dark else '#E2E8F0'};")
        self._layout.addWidget(sep)

        # ── Status (milestones & lembretes) — resumo rápido (nenhum dos
        # dois aparecia no preview antes), com atalho pra criar um
        # lembrete sem precisar abrir os Detalhes completos. Fica ACIMA de
        # Horas — é o resumo de "onde a demanda está", vem antes do
        # detalhe de apontamento.
        mr_hdr = QHBoxLayout()
        mr_lbl = QLabel("STATUS")
        mr_lbl.setObjectName("label_section")
        mr_hdr.addWidget(mr_lbl, 1)
        self._add_reminder_btn = QPushButton()
        self._add_reminder_btn.setIcon(qta.icon("fa6s.plus", color="#94A3B8" if self._dark else "#64748B"))
        self._add_reminder_btn.setToolTip("Novo lembrete")
        self._add_reminder_btn.setFixedSize(20, 20)
        self._add_reminder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_reminder_btn.setStyleSheet(f"""
            QPushButton {{ border: none; background: transparent; border-radius: 5px; }}
            QPushButton:hover {{ background: {'#334155' if self._dark else '#E2E8F0'}; }}
            QPushButton:pressed {{ background: {'#475569' if self._dark else '#CBD5E1'}; }}
        """)
        self._add_reminder_btn.setAutoDefault(False)
        self._add_reminder_btn.clicked.connect(self._quick_add_reminder)
        mr_hdr.addWidget(self._add_reminder_btn)
        self._layout.addLayout(mr_hdr)

        self._mr_layout = QVBoxLayout()
        self._mr_layout.setSpacing(4)
        self._layout.addLayout(self._mr_layout)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {'#334155' if self._dark else '#E2E8F0'};")
        self._layout.addWidget(sep2)

        # ── Horas — resumo do apontamento, não tinha nada disso antes ─────
        hours_lbl = QLabel("HORAS")
        hours_lbl.setObjectName("label_section")
        self._layout.addWidget(hours_lbl)

        self._hours_row = QHBoxLayout()
        self._hours_row.setSpacing(20)
        self._layout.addLayout(self._hours_row)

        sep3 = QFrame()
        sep3.setFrameShape(QFrame.Shape.HLine)
        sep3.setStyleSheet(f"color: {'#334155' if self._dark else '#E2E8F0'};")
        self._layout.addWidget(sep3)

        # ── Arquivos recentes — no lugar do gerenciador de arquivos completo
        # (árvore navegável inteira) que tinha antes: só os últimos
        # modificados, pra abrir com um clique. Ver todos continua sendo
        # papel do botão "Detalhes" (tela cheia, com o gerenciador de
        # verdade) — o preview é resumo, não substituto.
        files_lbl = QLabel("ARQUIVOS RECENTES")
        files_lbl.setObjectName("label_section")
        self._layout.addWidget(files_lbl)

        self._files_col = QVBoxLayout()
        self._files_col.setSpacing(2)
        self._layout.addLayout(self._files_col)

        self._layout.addStretch()

        # ── Botão abrir ───────────────────────────────────────────────────
        btns_row = QHBoxLayout()
        btns_row.setSpacing(8)

        open_btn = QPushButton("  Detalhes")
        open_btn.setIcon(qta.icon("fa6s.arrow-up-right-from-square", color="white"))
        open_btn.setObjectName("btn_primary")
        open_btn.setAutoDefault(False)
        open_btn.clicked.connect(lambda: self.open_requested.emit(self._demand) if self._demand else None)
        btns_row.addWidget(open_btn, 1)

        self._layout.addLayout(btns_row)

        scroll.setWidget(content)
        self._content_page_idx = self._stack.addWidget(scroll)

        # ── Página de carregamento ───────────────────────────────────────
        loading = QWidget()
        loading.setStyleSheet("background: transparent;")
        l_layout = QVBoxLayout(loading)
        l_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l_layout.setSpacing(12)
        spin_icon = qta.IconWidget("fa6s.circle-notch", color="#94A3B8", size=QSize(32, 32))
        # autostart=False: só gira enquanto essa página está de fato
        # visível (start/stop em _on_stack_changed), sem timer rodando à
        # toa no fundo enquanto o usuário olha outra coisa.
        self._loading_spin = qta.Spin(spin_icon, interval=16, step=6, autostart=False)
        spin_icon.setIcon(qta.icon("fa6s.circle-notch", color="#94A3B8", animation=self._loading_spin))
        spin_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l_layout.addWidget(spin_icon)
        l_msg = QLabel("Carregando...")
        l_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l_msg.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        l_layout.addWidget(l_msg)
        self._loading_page_idx = self._stack.addWidget(loading)

        self._stack.currentChanged.connect(self._on_stack_changed)

    def _on_stack_changed(self, index: int):
        if index == self._loading_page_idx:
            self._loading_spin.start()
        else:
            self._loading_spin.stop()

    def show_loading(self):
        """Mostra a página de 'carregando' sem trocar o conteúdo — usado por
        quem abre esse painel (MainWindow) ENQUANTO o painel ainda está
        deslizando. Ver comentário em _build()."""
        self._stack.setCurrentIndex(self._loading_page_idx)

    def show_content(self):
        """Revela o conteúdo já montado — só deve ser chamado depois que a
        animação de abrir terminou E o conteúdo (content_ready) já está
        pronto, senão volta a acontecer o efeito de 'revelar aos poucos'
        que essa página de carregamento existe pra evitar."""
        self._stack.setCurrentIndex(self._content_page_idx)

    def set_demand(self, demand, file_service=None, use_cases=None):
        self._demand = demand
        self._fs     = file_service
        self._uc     = use_cases

        # Faixa colorida na lateral — mesma linguagem visual dos cards de
        # lista/Kanban (urgência > cor do status), esse painel era o único
        # "card" do app sem ela. Cantos da esquerda retos pelo mesmo motivo
        # de sempre: o border-radius do QFrame#card faz a faixa virar um
        # colchete "[" em vez de uma linha reta.
        if demand.is_overdue:
            accent = "#F87171"
        elif demand.is_inactive:
            accent = "#FBBF24"
        else:
            accent = demand.status.color
        self.setStyleSheet(f"""
            QFrame#card {{
                border-left: 4px solid {accent};
                border-top-left-radius: 0px;
                border-bottom-left-radius: 0px;
            }}
        """)

        # Título
        self._title_lbl.setText(demand.title)

        # Badges
        # hide() antes do deleteLater(): takeAt() tira o widget do layout,
        # mas não o esconde — ele continua visível na posição antiga até a
        # exclusão de verdade rodar (próximo tick do loop de eventos). Sem
        # o hide(), aparecia um quadro com o widget velho "grudado" por
        # cima do novo, um piscar visível ao trocar de demanda com o
        # painel já aberto.
        while self._badges_row.count():
            item = self._badges_row.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self._badges_row.addWidget(status_badge(demand.status))
        self._badges_row.addWidget(priority_badge(demand.priority))
        if demand.is_overdue:
            self._badges_row.addWidget(BadgeLabel("Atrasada", "#FEE2E2", "#F87171"))
        elif demand.is_inactive:
            self._badges_row.addWidget(
                BadgeLabel(f"Inativa {demand.days_since_activity}d", "#FEF3C7", "#FBBF24")
            )
        self._badges_row.addStretch()

        # Descrição — contexto rápido do que é a demanda, o preview antes
        # não mostrava isso em lugar nenhum.
        if demand.description:
            plain = _plain_text(demand.description)
            text = plain[:220] + ("…" if len(plain) > 220 else "")
            self._desc_lbl.setText(text)
            self._desc_lbl.show()
        else:
            self._desc_lbl.hide()

        # Info
        while self._info_layout.count():
            item = self._info_layout.takeAt(0)

            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

            elif item.layout():
                self._clear_layout(item.layout())

        _ic = "#94A3B8" if self._dark else "#64748B"
        # Prazo destacado na mesma cor da urgência — antes ficava neutro
        # mesmo com a badge "Atrasada" logo acima, sem reforçar o motivo.
        deadline_color = accent if (demand.is_overdue or demand.is_inactive) else None
        for icon_name, val, color_override in [
            ("fa6s.user",     demand.responsible or "—", None),
            ("fa6s.building", demand.client or "—", None),
            ("fa6s.calendar", demand.deadline.strftime("%d/%m/%Y"), deadline_color),
        ]:
            row = QHBoxLayout()
            row.setSpacing(6)
            k = QLabel()
            k.setPixmap(qta.icon(icon_name, color=color_override or _ic).pixmap(14, 14))
            k.setFixedWidth(18)
            vl = QLabel(str(val))
            if color_override:
                vl.setStyleSheet(f"color: {color_override}; font-size: 11px; font-weight: 700; letter-spacing: 1px;")
            else:
                vl.setObjectName("label_section")
            row.addWidget(k)
            row.addWidget(vl, 1)
            self._info_layout.addLayout(row)

        # Status (milestones & lembretes) — populado ANTES de Horas, na
        # mesma ordem em que aparece na tela agora.
        self._refresh_milestones_reminders()

        # Horas — resumo do apontamento. O "Estimado" (antes um campo
        # solto lá em cima, junto de responsável/cliente/prazo) veio pra
        # cá, no mesmo estilo dos outros dois blocos — os três juntos dão
        # o resumo completo (trabalhado / sessões / orçado) num só lugar.
        # Consulta rápida (só as sessões dessa demanda), não precisa adiar.
        while self._hours_row.count():
            item = self._hours_row.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

        stats = use_cases.get_worklog_stats(demand.id) if use_cases else None
        hours_items = [
            ("Total apontado", f"{(stats['total_hours'] if stats else 0):.1f}h", "#60A5FA"),
            ("Sessões",        str(stats["sessions"] if stats else 0),           "#A78BFA"),
            ("Estimado",       f"{demand.estimated_hours:.1f}h",                 "#34D399"),
        ]
        for lbl_text, val_text, color in hours_items:
            block = QWidget()
            block.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            block.setAutoFillBackground(False)
            bl = QVBoxLayout(block)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(1)
            l = QLabel(lbl_text)
            l.setStyleSheet(f"font-size: 10px; color: {'#94A3B8' if self._dark else '#64748B'}; background: transparent;")
            v = QLabel(val_text)
            v.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {color}; background: transparent;")
            bl.addWidget(l)
            bl.addWidget(v)
            self._hours_row.addWidget(block)
        self._hours_row.addStretch()

        # Arquivos recentes
        while self._files_col.count():
            item = self._files_col.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

        if not file_service:
            empty = QLabel("Sem arquivos.")
            empty.setStyleSheet(f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 12px;")
            self._files_col.addWidget(empty)
            self.content_ready.emit()
            return

        # Escanear os arquivos é caro de verdade (mexe em disco, percorre a
        # árvore inteira pra depois ordenar por data) — medido na prática
        # com o antigo gerenciador de arquivos completo. Adia pro próximo
        # tick do loop de eventos em vez de bloquear set_demand() até isso
        # terminar. Confere se ainda é a mesma demanda quando roda — se o
        # usuário já trocou de seleção nesse meio tempo, descarta (senão os
        # arquivos de uma demanda "atrasada" apareceriam por cima do preview
        # de outra). content_ready só é emitido depois que essa parte pesada
        # também termina — quem for animar a abertura desse painel precisa
        # esperar esse sinal (ver MainWindow._on_demand_selected), senão
        # essa varredura compete com os primeiros quadros da animação e ela
        # sai "pulando" em vez de deslizar suave.
        QTimer.singleShot(0, lambda d=demand, fs=file_service: self._build_recent_files(d, fs))

    def _build_recent_files(self, demand, file_service):
        if self._demand is None or self._demand.id != demand.id:
            return

        def _flatten(node, out):
            if not node.get("is_dir"):
                out.append(node)
            for child in node.get("children", []):
                _flatten(child, out)

        all_files = []
        try:
            for root_node in file_service.list_tree(demand.id, demand.title):
                _flatten(root_node, all_files)
        except Exception:
            all_files = []

        def _mtime(node):
            try:
                return _dt.strptime(node["modified"], "%d/%m/%Y %H:%M")
            except (ValueError, KeyError):
                return _dt.min

        all_files.sort(key=_mtime, reverse=True)
        recent = all_files[:5]

        if not recent:
            empty = QLabel("Nenhum arquivo ainda.")
            empty.setStyleSheet(f"color: {'#64748B' if self._dark else '#9CA3AF'}; font-size: 12px;")
            self._files_col.addWidget(empty)
        else:
            for node in recent:
                row_frame = QFrame()
                row_frame.setCursor(Qt.CursorShape.PointingHandCursor)
                row_frame.setToolTip(node["name"])
                row_frame.setStyleSheet(f"""
                    QFrame {{ background: transparent; border-radius: 6px; }}
                    QFrame:hover {{ background: {'#1E293B' if self._dark else '#F8FAFC'}; }}
                """)
                row = QHBoxLayout(row_frame)
                row.setContentsMargins(4, 3, 4, 3)
                row.setSpacing(8)
                icon_lbl = QLabel()
                icon_lbl.setPixmap(node["icon"].pixmap(16, 16))
                icon_lbl.setFixedWidth(18)
                name_lbl = QLabel(node["name"])
                name_lbl.setWordWrap(True)
                name_lbl.setStyleSheet(
                    f"font-size: 12px; color: {'#E2E8F0' if self._dark else '#1E293B'}; background: transparent;"
                )
                mod_lbl = QLabel(node["modified"].split(" ")[0])
                mod_lbl.setStyleSheet(
                    f"font-size: 10px; color: {'#64748B' if self._dark else '#9CA3AF'}; background: transparent;"
                )
                row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
                row.addWidget(name_lbl, 1)
                row.addWidget(mod_lbl, 0, Qt.AlignmentFlag.AlignTop)
                path = node["path"]
                row_frame.mouseDoubleClickEvent = lambda _, p=path: DemandFileService.open_file(p)
                self._files_col.addWidget(row_frame)

        self.content_ready.emit()

    def _refresh_milestones_reminders(self):
        """Preenche o resumo de milestones/lembretes — chamado tanto por
        set_demand() quanto depois de criar um lembrete pelo atalho rápido
        (sem precisar re-escanear arquivos nem esperar o próximo tick)."""
        while self._mr_layout.count():
            item = self._mr_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

        if not self._demand or not self._uc:
            return

        milestones = self._uc.get_milestones(self._demand.id)
        reminders  = self._uc.get_reminders(self._demand.id)

        ms_done    = sum(1 for m in milestones if m.done)
        ms_total   = len(milestones)
        ms_pending = sorted((m for m in milestones if not m.done), key=lambda m: m.deadline)
        ms_next    = ms_pending[0] if ms_pending else None

        rm_pending = sorted((r for r in reminders if not r.done), key=lambda r: r.remind_at)
        rm_next    = rm_pending[0] if rm_pending else None

        _ic2 = "#94A3B8" if self._dark else "#64748B"

        def _mr_row(icon_name: str, text: str, color: str = None):
            row = QHBoxLayout()
            row.setSpacing(6)
            k = QLabel()
            k.setPixmap(qta.icon(icon_name, color=color or _ic2).pixmap(14, 14))
            k.setFixedWidth(18)
            v = QLabel(text)
            v.setWordWrap(True)
            v.setStyleSheet(
                f"font-size: 12px; color: {'#E2E8F0' if self._dark else '#1E293B'}; background: transparent;"
            )
            row.addWidget(k, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(v, 1)
            self._mr_layout.addLayout(row)

        if ms_total == 0:
            _mr_row("fa6s.flag", "Nenhum milestone")
        elif ms_next:
            _mr_row(
                "fa6s.flag",
                f"{ms_done}/{ms_total} concluídos · próximo: {ms_next.title} "
                f"({ms_next.deadline.strftime('%d/%m')})",
            )
        else:
            _mr_row("fa6s.flag", f"{ms_done}/{ms_total} concluídos", "#34D399")

        if not rm_pending:
            _mr_row("fa6s.bell", "Nenhum lembrete pendente")
        else:
            plural = "s" if len(rm_pending) != 1 else ""
            _mr_row(
                "fa6s.bell",
                f"{len(rm_pending)} pendente{plural} · próximo: {rm_next.title} "
                f"({rm_next.remind_at.strftime('%d/%m')})",
            )

    def _quick_add_reminder(self):
        """Atalho pra criar um lembrete sem sair do preview e abrir os
        Detalhes completos — mesmo formulário de lá (ver _add_reminder em
        demand_detail.py), só que auto-contido aqui."""
        if not self._demand or not self._uc:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Novo Lembrete")
        dlg.setMinimumWidth(340)
        dlg.setModal(True)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)

        v.addWidget(QLabel("Título *"))
        inp_title = QLineEdit()
        inp_title.setPlaceholderText("ex: Ligar para o cliente")
        v.addWidget(inp_title)

        chk_daily = QCheckBox("Repetir diariamente (sem data fixa)")
        v.addWidget(chk_daily)

        lbl_date = QLabel("Data do lembrete")
        v.addWidget(lbl_date)
        inp_date = QDateEdit()
        inp_date.setCalendarPopup(True)
        inp_date.setDisplayFormat("dd/MM/yyyy")
        inp_date.setDate(QDate.currentDate().addDays(1))
        v.addWidget(inp_date)

        def _toggle_daily(checked):
            lbl_date.setVisible(not checked)
            inp_date.setVisible(not checked)
        chk_daily.toggled.connect(_toggle_daily)

        btns = QHBoxLayout()
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(dlg.reject)
        btn_save = QPushButton("Salvar")
        btn_save.setObjectName("btn_primary")
        btn_save.setAutoDefault(False)
        btn_save.clicked.connect(dlg.accept)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        v.addLayout(btns)

        if dlg.exec():
            title = inp_title.text().strip()
            if not title:
                return
            is_daily = chk_daily.isChecked()
            qd = inp_date.date()
            new_r = Reminder(
                id=0, demand_id=self._demand.id,
                title=title,
                remind_at=_date.today() if is_daily else _date(qd.year(), qd.month(), qd.day()),
                daily=is_daily,
            )
            self._uc.save_reminder(new_r)
            self._refresh_milestones_reminders()
            self.demand_updated.emit(self._demand)

    def set_dark(self, dark: bool):
        """Atualiza o tema do painel."""
        self._dark = dark
        self._title_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; "
            f"color: {'#E2E8F0' if dark else '#0F172A'}; background: transparent;"
        )

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)

            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

            elif item.layout():
                self._clear_layout(item.layout())
        
    def hide(self):
        self.setVisible(False)