"""
Ferramentas de marca-d'água T41 — v2 (robusta, à prova de falhas).

Melhorias sobre a v1 (que quebrava no material v7+):

O material novo pinta um fundo opaco na página inteira antes do conteúdo.
Na v1 o modo "atrás" (under) inseria a marca atrás DE TUDO — inclusive atrás
desse fundo — e a marca ficava invisível; o modo "frente" cobria imagens com
um véu translúcido. A v2 resolve isso com:

- **Modo inteligente (auto, padrão):** analisa o content stream de cada página
  e detecta fundos opacos de página inteira (retângulo, imagem, Form XObject
  ou shading). Página com fundo -> frente MESCLADA (blend Multiply); página
  limpa -> atrás do conteúdo.
- **Blend Multiply:** a marca na frente se comporta como tinta impressa —
  aparece sobre fundos claros e se mistura às imagens sem escondê-las.
- **Rotação e tamanhos mistos:** páginas /Rotate 90/180/270 e de tamanhos
  diferentes recebem a marca alinhada corretamente.
- **Estilos:** diagonal, faixa de rodapé, grade repetida e cantos.
- **Seleção de páginas**, opacidade e tamanho ajustáveis.
- **Bloqueio de edição opcional** (senha de proprietário; abrir continua livre).
- **Camadas anti-cópia preservadas:** esteganografia quase branca (o preset do
  revelador de imagens do navegador depende do passo renderizado de 1 nível —
  ver _STEG_RGB; não alterar sem atualizar o front), microtexto invisível e
  metadados + XMP de licença.
"""

import hashlib
import io
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone

import logging

from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    ContentStream,
    DictionaryObject,
    FloatObject,
    NameObject,
    StreamObject,
)

from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

from reportlab.lib.colors import Color
from reportlab.pdfgen import canvas as pdf_canvas

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

# Camada esteganográfica: NÃO alterar estes valores sem recalibrar o preset do
# revelador (static/js/main.js). O passo renderizado é 1 nível (255->254,
# 239->238), o piso do canal de 8 bits.
# Por que 0.998 e não 254/255: o Multiply do PDF é feito em LUZ LINEAR, então a
# conta não é dst*src em 8 bits. Medido no MuPDF (e vale para qualquer
# renderizador conforme a spec), varrendo o componente:
#   <= 0.9960  -> 2 níveis    0.9962 .. 0.9995 -> 1 nível    1.0 -> 0 nível
# 254/255 = 0.996078 cai justo na borda do degrau e rende 2 níveis. 0.998 fica
# no meio do platô de 1 nível, com folga dos dois lados.
_STEG_RGB = (0.998, 0.998, 0.998)
_STEG_STEP = 150
_STEG_ANGLE = 30
_STEG_FONT_SIZE = 14

# As camadas pequenas repetidas (grade esteganográfica e microtexto) são
# INDEPENDENTES do slider: o slider controla só a marca principal.
# A grade é desenhada SEMPRE em Multiply com ca=1, então quem define a
# diferença é o passo de cor, não o alpha. Abaixo de 1 nível o valor é truncado
# a zero e o rastreio por imagem morre; em cima de figuras escuras o Multiply
# já colapsa a diferença, então a grade nunca aparece sobre imagens.
# Nota: 1 nível sobrevive a print de tela e PDF sem perdas; em foto de tela
# comprimida em JPEG o passo de 2 níveis (0.9960) é mais robusto.

# Cor da marca visível (cinza "grafite" — aparece em fundos claros e some
# elegantemente em áreas escuras quando mesclada com Multiply).
_MARK_RGB = (0.52, 0.52, 0.56)
_LICENSE_LINE = "LICENÇA DE USO PESSOAL E INTRANSFERÍVEL"

_MODES = ("auto", "under", "over", "multiply", "sandwich")
_STYLES = ("diagonal", "footer", "tile", "corners")

_OPACITY_MIN, _OPACITY_MAX = 0.003, 0.30
_OPACITY_DEFAULT_POS = 56  # posição do slider; rende ~4,0% reais
_SCALE_MIN, _SCALE_MAX, _SCALE_DEFAULT = 0.5, 2.0, 1.0

# Conjunto travado: usado sempre que a requisição NÃO vem do bloco "opções
# avançadas". Fica no servidor de propósito — o visitante pode adulterar o
# formulário à vontade que estes valores prevalecem.
_LOCKED_DEFAULTS = {
    "mode": "auto",
    "style": "diagonal",
    "pages": "2-",
    "opacity_pos": _OPACITY_DEFAULT_POS,
    "scale": _SCALE_DEFAULT,
    "protect": False,
}


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _sanitize_winansi(text):
    """Torna o texto desenhável nas fontes embutidas (WinAnsi/cp1252)."""
    if not text:
        return ""
    cleaned = "".join(ch for ch in text if ch.isprintable() or ch == " ")
    try:
        cleaned.encode("cp1252")
        return cleaned
    except UnicodeEncodeError:
        return cleaned.encode("cp1252", "replace").decode("cp1252")


# ---------------------------------------------------------------------------
# Texto da marca em CONTORNOS (não é texto no PDF)
# ---------------------------------------------------------------------------
# A marca visível e a grade fantasma são desenhadas como curvas preenchidas,
# não como operadores de texto. Assim não dá para selecionar, copiar, buscar
# nem extrair a marca, e os removedores automáticos que procuram strings
# deixam de encontrá-la. O documento em si mantém as fontes originais.
# Fonte: Bitstream Vera (licença livre, incluída em assets/fonts), com os
# mesmos avanços em todas as páginas. O preenchimento e o /WMSO não mudam, então
# a calibração de 1 nível do revelador continua idêntica.

_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")

# Tolerância da conversão quadrática->cúbica (em unidades da fonte: 1/1000 em).
# 2 unidades = 0,09pt no maior tamanho — invisível, e corta ~20% do peso.
_OUTLINE_ERR = 2.0
_OUTLINE_PREC = 2  # casas decimais das coordenadas (0,01pt)


class _CubicPen:
    """Coleta contornos cúbicos (já deslocados pelo avanço) em unidades da fonte."""

    def __init__(self):
        self.contours = []
        self.current = None

    def moveTo(self, pt):
        self.current = [("m", pt)]
        self.contours.append(self.current)

    def lineTo(self, pt):
        self.current.append(("l", pt))

    def curveTo(self, *pts):
        self.current.append(("c", pts))

    def closePath(self):
        self.current = None

    def endPath(self):
        self.current = None


class _OutlineFont:
    def __init__(self, path):
        self._tt = TTFont(path)
        self.cmap = self._tt.getBestCmap()
        self.glyphs = self._tt.getGlyphSet()
        self.metrics = self._tt["hmtx"].metrics
        self.upem = self._tt["head"].unitsPerEm
        self._cache = {}

    def _glyph_name(self, ch):
        name = self.cmap.get(ord(ch))
        if name is None:
            name = self.cmap.get(ord("?"))
        return name

    def advance(self, text):
        """Largura do texto em unidades de 1 em (multiplique pelo tamanho)."""
        total = 0
        for ch in text:
            name = self._glyph_name(ch)
            if name is not None:
                total += self.metrics[name][0]
        return total / self.upem

    def contours(self, text):
        """Contornos do texto em unidades da fonte, com o avanço já aplicado."""
        if text in self._cache:
            return self._cache[text]
        contours = []
        x = 0
        for ch in text:
            name = self._glyph_name(ch)
            if name is None:
                continue
            pen = _CubicPen()
            recording = DecomposingRecordingPen(self.glyphs)
            self.glyphs[name].draw(recording)
            recording.replay(Qu2CuPen(pen, max_err=_OUTLINE_ERR, all_cubic=True))
            for contour in pen.contours:
                shifted = []
                for op, pts in contour:
                    if op == "c":
                        shifted.append((op, [(px + x, py) for px, py in pts]))
                    else:
                        shifted.append((op, (pts[0] + x, pts[1])))
                contours.append(shifted)
            x += self.metrics[name][0]
        self._cache[text] = contours
        return contours


_OUTLINE_FONTS = {}


def _outline_font(bold):
    key = "bold" if bold else "regular"
    if key not in _OUTLINE_FONTS:
        _OUTLINE_FONTS[key] = _OutlineFont(
            os.path.join(_FONT_DIR, "VeraBd.ttf" if bold else "Vera.ttf")
        )
    return _OUTLINE_FONTS[key]


def _outline_width(text, bold, size):
    return _outline_font(bold).advance(text) * size


def _outline_path(c, text, bold, size, x, y):
    """Desenha o texto como caminho preenchido; devolve a largura em pontos."""
    font = _outline_font(bold)
    scale = size / font.upem
    path = c.beginPath()
    for contour in font.contours(text):
        for op, pts in contour:
            if op == "m":
                path.moveTo(round(x + pts[0] * scale, _OUTLINE_PREC), round(y + pts[1] * scale, _OUTLINE_PREC))
            elif op == "l":
                path.lineTo(round(x + pts[0] * scale, _OUTLINE_PREC), round(y + pts[1] * scale, _OUTLINE_PREC))
            else:
                coords = []
                for px, py in pts:
                    coords.extend((round(x + px * scale, _OUTLINE_PREC), round(y + py * scale, _OUTLINE_PREC)))
                path.curveTo(*coords)
        path.close()
    c.drawPath(path, stroke=0, fill=1)
    return font.advance(text) * size


def _draw_outline_string(c, text, bold, size, x, y, align="left"):
    width = _outline_width(text, bold, size)
    if align == "center":
        x -= width / 2
    elif align == "right":
        x -= width
    _outline_path(c, text, bold, size, x, y)
    return width


def _fit_outline_size(text, bold, desired_size, max_width):
    """Reduz o tamanho até o texto caber em max_width."""
    if not text:
        return desired_size
    width = _outline_width(text, bold, desired_size)
    if width <= max_width or width == 0:
        return desired_size
    return max(6.0, desired_size * max_width / width)


def _parse_number(raw, default, lo, hi, percent_above):
    """Aceita '14', '0.14', '14%' — valores acima de percent_above viram %."""
    try:
        v = float(str(raw).replace(",", ".").replace("%", "").strip())
    except (TypeError, ValueError):
        return default
    if v > percent_above:
        v /= 100.0
    return max(lo, min(hi, v))


def opacity_from_position(raw):
    """Curva exponencial 0-100 -> opacidade real em [_OPACITY_MIN, _OPACITY_MAX].

    O slider deixa de ser linear: as primeiras posições cobrem a faixa sutil
    (0,3% a ~3%), onde a marca quase não interfere, e o fim da escala vai até
    30%. Isso dá controle fino onde o olho humano distingue melhor.
    Aceita também fração direta (ex.: '0.02') para uso via API.
    """
    s = str(raw).replace(",", ".").replace("%", "").strip()
    try:
        v = float(s)
    except ValueError:
        v = _OPACITY_DEFAULT_POS
    if 0 < v <= 1 and "." in s:  # fração explícita via API (0.02 = 2%)
        real = v
    else:
        pos = max(0.0, min(100.0, v)) / 100.0
        real = _OPACITY_MIN * (_OPACITY_MAX / _OPACITY_MIN) ** pos
    return max(_OPACITY_MIN, min(_OPACITY_MAX, real))


def mask_document(value, doc_type="cpf"):
    """Versão da marca GRANDE: CPF com os 3 primeiros dígitos mascarados.

    Na grade pequena o valor continua completo (ver _draw_steg_layer); só a
    marca grande esconde o começo do CPF para não expor o dado de bandeja num
    documento que circula. E-mail não tem o que mascarar — sai como digitado.
    """
    v = (value or "").strip()
    if not v:
        return ""
    if doc_type == "email" or "@" in v:
        return v
    digits = re.sub(r"\D", "", v)
    if len(digits) == 11:
        return f"***.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
    return ("***" + v[3:]) if len(v) > 3 else "***"


# ---------------------------------------------------------------------------
# Geração da página de marca-d'água
# ---------------------------------------------------------------------------

def _steg_entries(buyer_name, buyer_doc):
    """Blocos de texto que se alternam célula a célula na grade fantasma.

    Célula par = nome (em até 2 linhas), célula ímpar = documento completo
    (CPF como digitado ou e-mail). Sem documento, sobra só o nome.
    """
    name = buyer_name.upper().strip()
    words = name.split()
    if len(words) > 2:
        mid = (len(words) + 1) // 2
        name_lines = [" ".join(words[:mid]), " ".join(words[mid:])]
    else:
        name_lines = [name]
    entries = [name_lines]
    doc = (buyer_doc or "").strip()
    if doc:
        entries.append([doc])
    return entries


def _draw_steg_layer(c, w, h, buyer_name, buyer_doc=""):
    """Grade repetida quase branca alternando nome e documento (invisível).

    Desenhada dentro do ExtGState /WMSO (BM=Multiply, ca=1) em TODOS os modos:
    sobre fundo claro deixa o passo de 1 nível que o revelador procura; sobre
    figuras escuras o Multiply colapsa a diferença a ~0, então nunca obstruct.
    Cada bloco vira uma Form XObject desenhada uma vez e reutilizada nas
    células — sem isso, contornar o texto em 60+ células incharia o PDF.
    """
    entries = _steg_entries(buyer_name, buyer_doc)
    step = _STEG_STEP
    max_w = step * 0.9

    # Tamanho por bloco: documento longo (e-mail) encolhe para não invadir a
    # célula vizinha e bagunçar a leitura da grade no revelador.
    sizes = []
    for lines in entries:
        size = _STEG_FONT_SIZE
        widest = max(_outline_width(t, True, size) for t in lines)
        if widest > max_w:
            size = max(6.0, size * max_w / widest)
        sizes.append(size)

    # Nomes de forma únicos por página: dois tamanhos de página diferentes
    # podem compartilhar o mesmo canvas em builds separados, mas nunca colidem
    # dentro da mesma página.
    form_names = []
    for idx, lines in enumerate(entries):
        name = f"WMSt{idx}"
        width = max(_outline_width(t, True, sizes[idx]) for t in lines)
        c.beginForm(name, -20, -len(lines) * 14 - 10, width + 20, sizes[idx] * 1.4)
        for i, line in enumerate(lines):
            _outline_path(c, line, True, sizes[idx], 0, -i * 14)
        c.endForm()
        form_names.append(name)

    c.saveState()
    c.addLiteral("/WMSO gs")
    c.setFillColor(Color(*_STEG_RGB))
    cell = 0
    for x in range(-200, int(w) + 200, step):
        for y in range(-200, int(h) + 200, step):
            form_name = form_names[cell % len(entries)]
            cell += 1
            c.saveState()
            c.translate(x, y)
            c.rotate(_STEG_ANGLE)
            c.doForm(form_name)
            c.restoreState()
    c.restoreState()


def _draw_hidden_layer(c, w, h, tx_hash, buyer_name, buyer_doc):
    """Microtexto 1pt com o hash de rastreio (alpha fixo 0,01 — forense).

    Não obstrui a leitura e não integra as camadas "menores repetidas" visíveis:
    baixar este alpha abaixo de 0,01 tornaria o rastreio irrecuperável.
    """
    c.saveState()
    c.setFillColor(Color(1, 1, 1, alpha=0.01))
    c.setFont("Helvetica", 1)
    hidden = f"TRACKING_ID=[{tx_hash}] LICENSED_TO=[{buyer_name}] DOC=[{buyer_doc}]"
    for x in range(0, int(w), 100):
        for y in range(0, int(h), 100):
            c.drawString(x, y, hidden)
    for x, y in ((5, 5), (w - 150, 5), (5, h - 5), (w - 150, h - 5)):
        c.drawString(x, y, hidden)
    c.restoreState()


def _set_mark_fill(c, multiply, opacity):
    # Com Multiply a opacidade vem do ExtGState (/ca); o fill precisa ficar
    # sem alpha para o reportlab não emitir um gs próprio que sobrescreva /ca.
    if multiply:
        c.setFillColor(Color(*_MARK_RGB))
    else:
        c.setFillColor(Color(*_MARK_RGB, alpha=opacity))


def _draw_diagonal(c, vw, vh, name, doc, scale, multiply, opacity):
    c.saveState()
    if multiply:
        c.addLiteral("/WMS gs")
    _set_mark_fill(c, multiply, opacity)
    c.translate(vw / 2, vh / 2)
    c.rotate(45)

    name_size = _fit_outline_size(
        name, True, 44 * scale, (vw + vh) * 0.52
    )
    _draw_outline_string(c, name, True, name_size, 0, 0, align="center")

    lic_size = _fit_outline_size(
        _LICENSE_LINE, False, 23 * scale, (vw + vh) * 0.55
    )
    _draw_outline_string(
        c, _LICENSE_LINE, False, lic_size, 0,
        -(name_size * 0.85 + 14 * scale), align="center"
    )

    if doc:
        id_text = f"ID: {doc}"
        id_size = _fit_outline_size(id_text, False, 19 * scale, (vw + vh) * 0.5)
        _draw_outline_string(
            c, id_text, False, id_size, 0,
            -(name_size * 0.85 + 14 * scale + lic_size + 10 * scale),
            align="center",
        )
    c.restoreState()


def _draw_footer(c, vw, vh, name, doc, scale, multiply, opacity):
    c.saveState()
    if multiply:
        c.addLiteral("/WMS gs")
    _set_mark_fill(c, multiply, opacity)

    parts = [f"Exemplar licenciado a {name}"]
    if doc:
        parts.append(f"ID {doc}")
    parts.append("uso pessoal e intransferível")
    text = "  ·  ".join(parts)

    size = _fit_outline_size(text, False, 9.5 * scale, vw * 0.88)
    _draw_outline_string(c, text, False, size, vw / 2, 24 * scale, align="center")

    c.setLineWidth(0.7)
    if multiply:
        c.setStrokeColor(Color(*_MARK_RGB))
    else:
        c.setStrokeColor(Color(*_MARK_RGB, alpha=opacity))
    c.line(vw * 0.06, 24 * scale + size * 1.15, vw * 0.94, 24 * scale + size * 1.15)
    c.restoreState()


def _draw_tile(c, vw, vh, name, doc, scale, multiply, opacity):
    text = f"{name} · uso licenciado"
    size = 10.5 * scale
    step_x = max(120 * scale, _outline_width(text, False, size) + 46 * scale)
    step_y = 88 * scale
    width = _outline_width(text, False, size)
    c.beginForm("WMTile", -10, -20, width + 10, size * 1.4)
    _outline_path(c, text, False, size, 0, 0)
    c.endForm()
    c.saveState()
    if multiply:
        c.addLiteral("/WMS gs")
    _set_mark_fill(c, multiply, opacity)
    x = -40
    row = 0
    while x < vw + 60:
        y = -30 + (row % 2) * step_y / 2
        while y < vh + 60:
            c.saveState()
            c.translate(x, y)
            c.rotate(30)
            c.doForm("WMTile")
            c.restoreState()
            y += step_y
        x += step_x
        row += 1
    c.restoreState()


def _draw_corners(c, vw, vh, name, doc, scale, multiply, opacity):
    c.saveState()
    if multiply:
        c.addLiteral("/WMS gs")
    _set_mark_fill(c, multiply, opacity)
    text = f"{name} · uso licenciado"
    if doc:
        text = f"{name} · {doc} · uso licenciado"
    size = _fit_outline_size(text, False, 8 * scale, vw * 0.4)
    margin = 14
    _draw_outline_string(c, text, False, size, margin, margin)
    _draw_outline_string(c, text, False, size, margin, vh - margin)
    _draw_outline_string(c, text, False, size, vw - margin, margin, align="right")
    _draw_outline_string(c, text, False, size, vw - margin, vh - margin, align="right")
    c.restoreState()


_DRAWERS = {
    "diagonal": _draw_diagonal,
    "footer": _draw_footer,
    "tile": _draw_tile,
    "corners": _draw_corners,
}


def _build_watermark_bytes(
    user_w, user_h, rotation, style, buyer_name, doc_main, doc_steg, scale,
    opacity, multiply, tx_hash,
):
    """Gera a página de marca no espaço do usuário da página-alvo.

    rotation é o /Rotate da página-alvo: o conteúdo é desenhado em coordenadas
    "visuais" e mapeado para o espaço do usuário por translate+rotate.
    doc_main é o texto que a marca visível exibe; doc_steg é o documento
    completo da grade pequena e do microtexto forense.
    """
    if rotation == 90:
        vw, vh = user_h, user_w
    elif rotation == 270:
        vw, vh = user_h, user_w
    else:
        vw, vh = user_w, user_h

    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=(user_w, user_h), pageCompression=1)
    c.setTitle("T41 watermark layer")

    if rotation == 90:
        c.translate(user_w, 0)
        c.rotate(90)
    elif rotation == 180:
        c.translate(user_w, user_h)
        c.rotate(180)
    elif rotation == 270:
        c.translate(0, user_h)
        c.rotate(-90)

    name = _sanitize_winansi(buyer_name).upper()
    doc = _sanitize_winansi(doc_main)
    doc_full = _sanitize_winansi(doc_steg)

    _draw_steg_layer(c, vw, vh, name, doc_full)
    _DRAWERS.get(style, _draw_diagonal)(
        c, vw, vh, name, doc, scale, multiply, opacity
    )
    _draw_hidden_layer(c, vw, vh, tx_hash, name, doc_full)

    c.save()
    buf.seek(0)
    return buf.getvalue()


_SIDE_RGB = (0.62, 0.24, 0.24)  # vermelho fechado, sem transparência


def _build_side_bytes(user_w, user_h, rotation, buyer_name, doc_main):
    """Linha legível, na vertical, na margem direita da página."""
    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=(user_w, user_h), pageCompression=1)
    vw, vh = (user_h, user_w) if rotation in (90, 270) else (user_w, user_h)
    if rotation == 90:
        c.translate(user_w, 0)
        c.rotate(90)
    elif rotation == 180:
        c.translate(user_w, user_h)
        c.rotate(180)
    elif rotation == 270:
        c.translate(0, user_h)
        c.rotate(-90)
    parts = [f"Exemplar licenciado a {_sanitize_winansi(buyer_name)}"]
    if doc_main:
        parts.append(f"ID {_sanitize_winansi(doc_main)}")
    parts.append("uso pessoal e intransferível")
    text = "  ·  ".join(parts)
    size = _fit_outline_size(text, False, 7.5, vh * 0.8)
    c.setFillColor(Color(*_SIDE_RGB))
    c.translate(vw - 10, vh / 2)
    c.rotate(90)
    _draw_outline_string(c, text, False, size, 0, 0, align="center")
    c.save()
    return buf.getvalue()


def _inject_multiply_state(wm_bytes, opacity):
    """Adiciona os ExtGStates usados pelos literais do canvas.

    /WMS  -> marca principal, peso = opacidade do slider (só no modo mesclado).
    /WMSO -> grade esteganográfica, peso 1 e passo de cor fixo; vale para
             qualquer variante, por isso é injetado sempre.
    """
    reader = PdfReader(io.BytesIO(wm_bytes))
    page = reader.pages[0]
    res = page.get("/Resources")
    if res is None:
        res = DictionaryObject()
        page[NameObject("/Resources")] = res
    else:
        res = res.get_object()
    egs = res.get("/ExtGState")
    if egs is None:
        egs = DictionaryObject()
        res[NameObject("/ExtGState")] = egs
    else:
        egs = egs.get_object()
    egs[NameObject("/WMS")] = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/ExtGState"),
            NameObject("/BM"): NameObject("/Multiply"),
            NameObject("/ca"): FloatObject(round(opacity, 3)),
            NameObject("/CA"): FloatObject(1.0),
        }
    )
    egs[NameObject("/WMSO")] = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/ExtGState"),
            NameObject("/BM"): NameObject("/Multiply"),
            NameObject("/ca"): FloatObject(1.0),
            NameObject("/CA"): FloatObject(1.0),
        }
    )
    out = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(page)
    writer.write(out)
    out.seek(0)
    return PdfReader(out)


# ---------------------------------------------------------------------------
# Geometria da página
# ---------------------------------------------------------------------------

def page_geometry(page):
    """Retorna (user_w, user_h, rotation) considerando o mediabox real."""
    box = page.mediabox
    user_w = float(box.width)
    user_h = float(box.height)
    if user_w <= 0 or user_h <= 0:
        user_w, user_h = 595.28, 841.89
    try:
        rotation = int(page.get("/Rotate", 0) or 0) % 360
    except (TypeError, ValueError):
        rotation = 0
    if rotation in (90, 270):
        # apenas para validação: o desenho troca os eixos internamente
        pass
    return user_w, user_h, rotation


# ---------------------------------------------------------------------------
# Detecção de fundo opaco de página inteira
# ---------------------------------------------------------------------------

def _mat_mul(a, b):
    """Produto de matrizes PDF (a aplicada primeiro, depois b)."""
    a1, b1, c1, d1, e1, f1 = a
    a2, b2, c2, d2, e2, f2 = b
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _mat_apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _rect_through_ctm(x, y, w, h, ctm):
    pts = [
        _mat_apply(ctm, x, y),
        _mat_apply(ctm, x + w, y),
        _mat_apply(ctm, x, y + h),
        _mat_apply(ctm, x + w, y + h),
    ]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


_MAX_OPS_PER_SCAN = 6000
_MAX_FORMS_PER_PAGE = 8
_MAX_FORM_DEPTH = 2
_COVER_THRESHOLD = 0.92


_TOKEN = re.compile(rb"\s+|%[^\r\n]*|<<|>>|<[^>]*>|\(|\[|\]|/[^\s()<>\[\]{}/%]*|[^\s()<>\[\]{}/%]+|.", re.S)
_STR = re.compile(rb"\\.|\(|\)", re.S)
_NUM = re.compile(rb"[+-]?(\d+\.?\d*|\.\d+)")


def _iter_ops(data):
    """(operandos, operador) sob demanda, sem interpretar a página inteira."""
    pos, operands, end = 0, [], len(data)
    while pos < end:
        m = _TOKEN.match(data, pos)
        t, pos = m.group(), m.end()
        if t[:1].isspace() or t[:1] == b"%":
            continue
        if t == b"(":
            depth = 1
            while depth:
                s = _STR.search(data, pos)
                if s is None:
                    raise ValueError("string sem fim")
                pos = s.end()
                depth += {b"(": 1, b")": -1}.get(s.group(), 0)
        elif t[:1] == b"/":
            name = re.sub(rb"#([0-9A-Fa-f]{2})", lambda h: bytes([int(h[1], 16)]), t)
            operands.append(name.decode("utf-8", "replace"))
        elif _NUM.fullmatch(t):
            operands.append(float(t))
        elif t in (b"<<", b">>", b"[", b"]") or t[:1] == b"<" or t in (b"true", b"false", b"null"):
            continue
        elif t == b"BI":
            yield operands, b"INLINE IMAGE"
            return
        else:
            yield operands, t
            operands = []


def _page_data(page):
    contents = page.get("/Contents")
    if contents is None:
        return None
    contents = contents.get_object()
    parts = contents if isinstance(contents, list) else [contents]
    return b"\n".join(x.get_object().get_data() for x in parts)


def page_has_full_background(page, reader):
    """True se a página pinta algo opaco cobrindo ~toda a folha.

    Varre retângulos preenchidos, imagens, Form XObjects (recursivo) e
    shadings. Qualquer falha de análise devolve True por segurança: aplicar a
    marca mesclada (Multiply) em uma página que não precisava é inofensivo;
    aplicá-la atrás de um fundo opaco faria a marca sumir.
    """
    try:
        contents = _page_data(page)
        if contents is None:
            return False
        media = page.mediabox
        mx0, my0 = float(media[0]), float(media[1])
        mx1, my1 = mx0 + float(media.width), my0 + float(media.height)
        page_area = (mx1 - mx0) * (my1 - my0)
        if page_area <= 0:
            return True

        root_res = page.get("/Resources")
        root_res = root_res.get_object() if root_res is not None else {}

        state = {"found": False, "forms": 0}

        def covers(bbox):
            ix0, iy0 = max(bbox[0], mx0), max(bbox[1], my0)
            ix1, iy1 = min(bbox[2], mx1), min(bbox[3], my1)
            if ix1 <= ix0 or iy1 <= iy0:
                return False
            return ((ix1 - ix0) * (iy1 - iy0)) / page_area >= _COVER_THRESHOLD

        def resolve_name(container, category, name):
            try:
                cat = container.get(NameObject(category))
                if cat is None:
                    return None
                obj = cat.get_object().get(NameObject(name))
                return obj.get_object() if obj is not None else None
            except Exception:
                return None

        def scan(data, base_ctm, resources, depth):
            if state["found"]:
                return
            ctm = base_ctm
            ca = 1.0
            stack = []
            pending_rects = []
            count = 0
            for operands, op in _iter_ops(data):
                count += 1
                if count > _MAX_OPS_PER_SCAN:
                    state["found"] = True
                    return
                try:
                    if op == b"q":
                        stack.append((ctm, ca))
                    elif op == b"Q":
                        if stack:
                            ctm, ca = stack.pop()
                    elif op == b"cm":
                        m = tuple(float(v) for v in operands)
                        ctm = _mat_mul(m, ctm)
                    elif op == b"gs":
                        gs_name = str(operands[0])
                        egs = resolve_name(resources, "/ExtGState", gs_name)
                        if egs is not None and egs.get("/ca") is not None:
                            ca = float(egs["/ca"])
                    elif op == b"re":
                        x, y, w, h = (float(v) for v in operands)
                        pending_rects.append((x, y, w, h))
                    elif op in (b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
                        if pending_rects and ca >= 0.95:
                            for (rx, ry, rw, rh) in pending_rects:
                                if covers(_rect_through_ctm(rx, ry, rw, rh, ctm)):
                                    state["found"] = True
                                    return
                        pending_rects = []
                    elif op in (b"n", b"S", b"s", b"W", b"W*"):
                        pending_rects = []
                    elif op == b"Do":
                        xname = str(operands[0])
                        xobj = resolve_name(resources, "/XObject", xname)
                        if xobj is None:
                            continue
                        subtype = xobj.get("/Subtype")
                        if subtype == "/Image":
                            if ca >= 0.95:
                                bbox = _rect_through_ctm(0, 0, 1, 1, ctm)
                                if covers(bbox):
                                    state["found"] = True
                                    return
                        elif subtype == "/Form":
                            if depth >= _MAX_FORM_DEPTH or state["forms"] >= _MAX_FORMS_PER_PAGE:
                                state["found"] = True
                                return
                            state["forms"] += 1
                            matrix = xobj.get("/Matrix")
                            form_ctm = ctm
                            if matrix is not None:
                                form_ctm = _mat_mul(
                                    tuple(float(v) for v in matrix), ctm
                                )
                            form_res = xobj.get("/Resources")
                            form_res = (
                                form_res.get_object() if form_res is not None else resources
                            )
                            inner = xobj.get_data()
                            scan(inner, form_ctm, form_res, depth + 1)
                            if state["found"]:
                                return
                    elif op == b"sh":
                        state["found"] = True
                        return
                    elif op == b"INLINE IMAGE":
                        state["found"] = True
                        return
                except Exception:
                    state["found"] = True
                    return

        scan(contents, (1, 0, 0, 1, 0, 0), root_res, 0)
        return state["found"]
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Seleção de páginas
# ---------------------------------------------------------------------------

def parse_page_selection(spec, total):
    """'1-5,8,20-' -> conjunto 0-based; None = todas."""
    spec = (spec or "").strip().lower()
    if spec in ("", "todas", "all", "*", "tudo"):
        return None
    chosen = set()
    for part in spec.split(","):
        part = part.strip().replace("–", "-").replace(" ", "")
        if not part:
            continue
        m = re.fullmatch(r"(\d+)?-(\d+)?", part)
        if m:
            start = int(m.group(1)) if m.group(1) else 1
            end = int(m.group(2)) if m.group(2) else total
            start, end = max(1, start), min(total, end)
            if start <= end:
                chosen.update(range(start - 1, end))
        elif part.isdigit():
            n = int(part)
            if 1 <= n <= total:
                chosen.add(n - 1)
    return chosen or None


# ---------------------------------------------------------------------------
# Processamento principal
# ---------------------------------------------------------------------------

def _prepare_mark(writer, wm_page):
    """Comandos e recursos da marca, prontos para entrar no conteúdo da página."""
    res = wm_page["/Resources"].get_object().clone(writer)
    return wm_page.get_contents().get_data(), res


def _stamp(writer, page, under, over, side=None):
    """Grava a marca no próprio fluxo de conteúdo (um fluxo só por página)."""
    res = page.get("/Resources")
    res = DictionaryObject(res.get_object()) if res is not None else DictionaryObject()

    def add(mark):
        if mark is None:
            return b""
        data, wm_res = mark
        renames = {}
        for category, entries in wm_res.items():
            entries = entries.get_object()
            if not isinstance(entries, dict):
                continue
            current = res.get(category)
            current = DictionaryObject(current.get_object()) if current is not None else DictionaryObject()
            for name in entries:
                value = entries.raw_get(name)
                new, n = str(name), 0
                while new in current and current.raw_get(new) != value:
                    n += 1
                    new = f"{name}_{n}"
                current[NameObject(new)] = value
                if new != name:
                    renames[str(name).encode()] = new.encode()
            res[NameObject(category)] = current
        if renames:
            pattern = rb"(%s)(?=\s+(?:gs|Do|[\d.]+\s+Tf)\b)" % b"|".join(map(re.escape, renames))
            data = re.sub(pattern, lambda m: renames[m.group(1)], data)
        return b"q\n" + data + b"\nQ\n"

    before, after = add(under), add(over) + add(side)
    original = _page_data(page) or b""
    stream = DecodedStreamObject()
    stream.set_data(before + b"q\n" + original + b"\nQ\n" + after)
    page[NameObject("/Resources")] = res
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())


def _make_xmp(buyer_name, buyer_doc, tx_hash, total_pages):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    def esc(s):
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        'xmlns:t41="https://t41.example/ns/licenca/1.0/">\n'
        f'<dc:title><rdf:Alt><rdf:li>Exemplar licenciado a {esc(buyer_name)}</rdf:li></rdf:Alt></dc:title>\n'
        f'<dc:description><rdf:Alt><rdf:li>{esc(_LICENSE_LINE)}</rdf:li></rdf:Alt></dc:description>\n'
        f'<pdf:Producer>Sistema Anti-Pirataria T41 Web v2</pdf:Producer>\n'
        f'<t41:licensedTo>{esc(buyer_name)}</t41:licensedTo>\n'
        f'<t41:licenseeDoc>{esc(buyer_doc)}</t41:licenseeDoc>\n'
        f'<t41:transactionHash>{tx_hash}</t41:transactionHash>\n'
        f'<t41:pageCount>{total_pages}</t41:pageCount>\n'
        f'<t41:issuedAt>{stamp}</t41:issuedAt>\n'
        '</rdf:Description>\n</rdf:RDF>\n</x:xmpmeta>\n'
        '<?xpacket end="w"?>'
    ).encode("utf-8")


def process_pdf(input_path, output_path, buyer_name, buyer_doc, opts):
    """Aplica a marca e devolve um resumo estatístico da operação."""
    buyer_doc = "" if (buyer_doc or "").lower() == "none" else (buyer_doc or "")
    tx_hash = hashlib.sha256(
        f"{buyer_name}|{buyer_doc}|{datetime.now(timezone.utc).isoformat()}|"
        f"{secrets.token_hex(8)}".encode()
    ).hexdigest()

    reader = PdfReader(input_path)
    if reader.is_encrypted:
        result = reader.decrypt("")
        if result == 0:
            raise ValueError(
                "Este PDF exige uma senha para ser aberto. "
                "Remova a senha do arquivo antes de enviar."
            )

    total = len(reader.pages)
    selected = parse_page_selection(opts["pages"], total)

    mode = opts["mode"]
    style = opts["style"]
    opacity = opts["opacity"]
    scale = opts["scale"]
    doc_main = opts.get("doc_main", buyer_doc)

    wm_cache = {}

    def get_wm(user_w, user_h, rotation, variant, wm_opacity):
        key = (
            round(user_w, 2), round(user_h, 2), rotation, variant,
            round(wm_opacity, 3), style, scale, bool(buyer_doc),
        )
        if key not in wm_cache:
            raw = _build_watermark_bytes(
                user_w, user_h, rotation, style, buyer_name, doc_main,
                buyer_doc, scale, wm_opacity,
                multiply=(variant == "multiply"), tx_hash=tx_hash,
            )
            # /WMSO sempre precisa existir: a grade esteganográfica usa Multiply
            # em todos os modos, inclusive nas variantes de alpha puro.
            wm_cache[key] = _inject_multiply_state(raw, wm_opacity)
        return wm_cache[key].pages[0]

    stats = {"under": 0, "multiply": 0, "over": 0, "sandwich": 0,
             "skipped": 0, "failed": 0}
    failed_pages = []

    writer = PdfWriter()
    built = {}

    def side_for(w, h, rotation):
        key = ("side", round(w, 2), round(h, 2), rotation)
        if key not in built:
            raw = _build_side_bytes(w, h, rotation, buyer_name, doc_main)
            built[key] = _prepare_mark(writer, PdfReader(io.BytesIO(raw)).pages[0])
        return built[key]

    def form_for(w, h, rotation, variant):
        key = (round(w, 2), round(h, 2), rotation, variant)
        if key not in built:
            built[key] = _prepare_mark(writer, get_wm(w, h, rotation, variant, opacity))
        return built[key]

    for idx, page in enumerate(reader.pages):
        if opts.get("progress"):
            opts["progress"](idx, total)
        if selected is not None and idx not in selected:
            writer.add_page(page)
            stats["skipped"] += 1
            continue

        effective = mode
        if effective == "auto":
            effective = (
                "multiply" if page_has_full_background(page, reader) else "under"
            )

        out = writer.add_page(page)
        try:
            size = page_geometry(page)
            form = form_for(*size, "alpha" if effective == "over" else "multiply")
            under = form if effective in ("under", "sandwich") else None
            over = form if effective in ("over", "multiply", "sandwich") else None
            _stamp(writer, out, under, over, side_for(*size))
            stats[effective] += 1
        except Exception:
            logging.exception("Falha na página %s", idx + 1)
            stats["failed"] += 1
            failed_pages.append(idx + 1)
            try:
                _stamp(writer, out, None, form_for(595.28, 841.89, 0, "multiply"))
            except Exception:
                pass  # página fica intacta; contabilizada em failed

    # Metadados DocInfo
    metadata = reader.metadata
    new_metadata = {
        "/Author": "João Eduardo Santos Versiani, Lucas Ryan Soares Amorim & João Vitor Nunes Fernandes",
        "/Creator": "Sistema Anti-Pirataria T41 Web v2",
        "/Producer": "Sistema Anti-Pirataria T41 Web v2",
        "/Subject": f"Licença de uso exclusivo concedida a {buyer_name}",
        "/Keywords": (
            f"Licenciado, {buyer_name}, {buyer_doc}, {tx_hash}, Protegido"
        ),
        "/LicensedTo": buyer_name,
        "/LicensedDoc": buyer_doc,
        "/TransactionHash": tx_hash,
    }
    if metadata:
        for key, value in metadata.items():
            if key not in new_metadata:
                new_metadata[key] = value
    writer.add_metadata(new_metadata)

    # XMP só quando não criptografa (fluxos /Metadata não devem ser cifrados)
    if not opts.get("protect"):
        try:
            xmp = StreamObject()
            xmp.set_data(_make_xmp(buyer_name, buyer_doc, tx_hash, total))
            xmp.update(
                {
                    NameObject("/Type"): NameObject("/Metadata"),
                    NameObject("/Subtype"): NameObject("/XML"),
                }
            )
            writer._root_object[NameObject("/Metadata")] = writer._add_object(xmp)
        except Exception:
            logging.warning("Não foi possível anexar XMP; seguindo sem ele.")

    if opts.get("protect"):
        owner_password = opts.get("owner_password") or secrets.token_urlsafe(24)
        perms = (
            UserAccessPermissions.PRINT
            | UserAccessPermissions.EXTRACT
            | UserAccessPermissions.PRINT_TO_REPRESENTATION
            | UserAccessPermissions.EXTRACT_TEXT_AND_GRAPHICS
        )
        try:
            import cryptography  # noqa: F401
        except ImportError:
            # sem cryptography: usa o RC4-128 embutido no pypdf
            writer.encrypt(user_password="", owner_password=owner_password,
                           permissions_flag=perms)
        else:
            writer.encrypt(user_password="", owner_password=owner_password,
                           permissions_flag=perms, algorithm="AES-128")

    with open(output_path, "wb") as f:
        writer.write(f)

    summary = {
        "total": total,
        "marked": total - stats["skipped"],
        "modes": {k: v for k, v in stats.items() if k in ("under", "multiply", "over", "sandwich")},
        "skipped": stats["skipped"],
        "failed": stats["failed"],
        "failed_pages": failed_pages[:20],
        "tx_hash": tx_hash,
    }
    logging.info(
        "Marca aplicada: %s páginas | modos=%s | ignoradas=%s | falhas=%s | hash=%s",
        total, summary["modes"], stats["skipped"], stats["failed"], tx_hash[:12],
    )
    return summary


# ---------------------------------------------------------------------------

def run(form_json, input_path, output_path, progress=None):
    import json
    form = json.loads(form_json)
    buyer_name = form.get("name", "").strip()
    buyer_doc = form.get("doc", "").strip()
    doc_type = form.get("doc_type", "cpf").strip().lower()
    if doc_type not in ("cpf", "email"):
        doc_type = "cpf"
    if not buyer_name:
        raise ValueError("O nome do comprador é obrigatório")
    if len(buyer_name) > 200:
        raise ValueError("Nome muito longo (máx. 200 caracteres)")
    if len(buyer_doc) > 200:
        raise ValueError("Documento muito longo (máx. 200 caracteres)")

    advanced = form.get("advanced", "") == "1"

    if advanced:
        mode = form.get("mode", "auto").strip().lower()
        if mode not in _MODES:
            mode = "auto"
        style = form.get("style", "diagonal").strip().lower()
        if style not in _STYLES:
            style = "diagonal"

        if form.get("opacity_pos") is not None:
            opacity = opacity_from_position(form.get("opacity_pos"))
        else:  # compatibilidade: 'opacity' continua aceitando % ou fração
            opacity = _parse_number(
                form.get("opacity"),
                _OPACITY_MIN * (_OPACITY_MAX / _OPACITY_MIN) ** 0.5,
                _OPACITY_MIN, _OPACITY_MAX, percent_above=1,
            )
        scale = _parse_number(
            form.get("scale"), _SCALE_DEFAULT,
            _SCALE_MIN, _SCALE_MAX, percent_above=2,
        )
        pages = form.get("pages", "")
        include_doc = form.get("include_doc", "") in ("on", "true", "1", "sim")
        protect = form.get("protect", "") in ("on", "true", "1", "sim")
        owner_password = form.get("owner_password", "").strip()
    else:
        # Valores travados no servidor: o formulário padrão nem envia estes
        # campos (fieldset desabilitado), e mesmo se enviar são ignorados.
        mode = _LOCKED_DEFAULTS["mode"]
        style = _LOCKED_DEFAULTS["style"]
        pages = _LOCKED_DEFAULTS["pages"]
        opacity = opacity_from_position(_LOCKED_DEFAULTS["opacity_pos"])
        scale = _LOCKED_DEFAULTS["scale"]
        protect = _LOCKED_DEFAULTS["protect"]
        owner_password = ""
        include_doc = True

    if protect and len(owner_password) > 128:
        raise ValueError("Senha muito longa (máx. 128 caracteres)")
    if not include_doc:
        buyer_doc = ""

    # A marca grande recebe o CPF mascarado; a grade pequena usa o valor cheio.
    doc_main = mask_document(buyer_doc, doc_type)

    opts = {
        "mode": mode,
        "style": style,
        "opacity": opacity,
        "scale": scale,
        "pages": pages,
        "protect": protect,
        "owner_password": owner_password,
        "doc_main": doc_main,
    }

    opts["progress"] = progress
    s = process_pdf(input_path, output_path, buyer_name, buyer_doc, opts)
    safe = "".join(ch if ch.isalnum() else "_" for ch in buyer_name).strip("_")
    s["safe_name"] = safe or "comprador"
    return json.dumps(s)
