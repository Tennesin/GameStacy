"""Итоговая картинка опроса (Pillow): аватарка победителя, ник, «ПОБЕДИТЕЛЬ», название опроса, голоса и процент.
При ничьей рисуется ряд аватарок с подписями. Про Discord и БД модуль ничего не знает: на вход идут
WinnerToken и готовые строки. Рисуется в двойном разрешении и уменьшается (гладкие края).
Рисование только через render_in_thread (поток + общий семафор на весь бот)."""
import io
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional
from PIL import Image, ImageDraw, ImageOps

from .rules import POLL_BG_DIM, POLL_BG_H, POLL_BG_W
from core.imaging import font as _font, render_in_thread

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS

# ---------- Размеры (логические пиксели; рисуется в SS раз крупнее) ----------
SS = 2
W = 900                                   # ширина картинки; высота зависит от содержимого
PAD = 44                                  # поля
GAP = 30                                  # промежуток между аватарками при ничьей
AVATAR_DIA = {1: 260, 2: 210, 3: 180, 4: 150}      # диаметр аватарки по числу победителей на картинке
RING = 6                                  # толщина золотого кольца
NAME_SIZE, NAME_MIN = 60, 30              # ник единственного победителя
MULTI_NAME_SIZE, MULTI_NAME_MIN = 30, 18  # ники при ничьей (под аватарками)
CAPTION_MAX, CAPTION_MIN = 50, 28         # название опроса (золотое)
STATS_SIZE, MORE_SIZE = 42, 28            # «5 голосов · 50%» и «Ещё победителей: N»

# ---------- Цвета ----------
BG_TOP, BG_BOTTOM = (38, 41, 52), (22, 24, 30)
GOLD = (255, 214, 64)
WHITE = (255, 255, 255)
MUTED = (160, 166, 180)
PLACEHOLDER = (88, 101, 242)              # фон кружка, если аватарки нет
BG_MAX_PIXELS = 20_000_000                # фон больше этого по площади не читаем (защита от «бомб»)

# Кастомные эмодзи Discord и всё, что шрифт не умеет рисовать (эмодзи, значки, селекторы вариаций)
_EMOJI = re.compile(
    "<a?:\\w+:\\d+>"
    "|[\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff\u20e3\u200d\ufe00-\ufe0f"
    "\U0001f000-\U0001faff\U000e0020-\U000e007f]")

@dataclass
class WinnerToken:
    uid: int
    name: str                             # ник на сервере (оригинальный ник на картинке не нужен)
    avatar: Optional[bytes] = None        # PNG аватарки; None - рисуется кружок с буквой

def clean_text(text) -> str:
    """Текст для картинки: эмодзи вырезаются (шрифт их не рисует), пробелы схлопываются."""
    return " ".join(_EMOJI.sub("", str(text or "")).split())

def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")

# ---------- Мелочи ----------

def _s(v: float) -> int:
    """Логические пиксели -> пиксели большого рисунка."""
    return int(round(v * SS))

def _lh(size: float) -> int:
    """Высота строки текста (логические пиксели)."""
    return int(round(size * 1.3))

_measure = None

def _width(font, text: str) -> float:
    global _measure
    if _measure is None:
        _measure = ImageDraw.Draw(Image.new("L", (1, 1)))
    return _measure.textlength(text, font=font)

def _center(d, cx: float, y: float, text: str, font, fill):
    d.text((cx - d.textlength(text, font=font) / 2, y), text, font=font, fill=fill)

def _fit_one(text: str, size: int, min_size: int, max_w: float):
    """(шрифт, строка): размер уменьшается, пока строка не влезет в max_w; на минимуме строка обрезается «…»."""
    limit = _s(max_w)
    while True:
        f, _cyr = _font(_s(size))
        if _width(f, text) <= limit or size <= min_size:
            break
        size -= 2
    if _width(f, text) > limit:
        while len(text) > 1 and _width(f, text + "…") > limit:
            text = text[:-1]
        text = text.rstrip() + "…"
    return f, text

def _wrap(text: str, font, limit: float) -> list:
    """Перенос по словам; слово шире строки режется по буквам."""
    out, cur = [], ""
    for word in text.split():
        while _width(font, word) > limit:
            k = len(word)
            while k > 1 and _width(font, word[:k]) > limit:
                k -= 1
            if cur:
                out.append(cur)
                cur = ""
            out.append(word[:k])
            word = word[k:]
        if not word:
            continue
        trial = f"{cur} {word}" if cur else word
        if cur and _width(font, trial) > limit:
            out.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        out.append(cur)
    return out

def _fit_title(text: str, max_w: float):
    """(шрифт, размер, строки): название опроса крупно в одну-две строки; длинное уменьшается."""
    limit = _s(max_w)
    for size in range(CAPTION_MAX, CAPTION_MIN - 1, -2):
        f, _cyr = _font(_s(size))
        lines = _wrap(text, f, limit)
        if len(lines) <= 2:
            return f, size, lines
    return f, CAPTION_MIN, lines[:4]                                  # на минимуме: сколько влезло, не больше четырёх строк

@lru_cache(maxsize=8)
def _circle_mask(d: int):
    mask = Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d - 1, d - 1), fill=255)
    return mask

def _avatar_tile(tok: WinnerToken, name: str, dia: int):
    """Круглая аватарка с золотым кольцом (RGBA)."""
    d = _s(dia)
    face = None
    if tok.avatar:
        try:
            face = ImageOps.fit(Image.open(io.BytesIO(tok.avatar)).convert("RGBA"), (d, d), RESAMPLE)
        except Exception:
            face = None
    if face is None:
        face = Image.new("RGBA", (d, d), PLACEHOLDER + (255,))
        letter = (name[:1] or "?").upper()
        f, cyr = _font(int(d * 0.5))
        if cyr or letter.isascii():
            try:
                ImageDraw.Draw(face).text((d / 2, d / 2), letter, font=f, fill=WHITE, anchor="mm")
            except Exception:
                pass
    face.putalpha(_circle_mask(d))                                    # изменяет на месте и возвращает None
    ImageDraw.Draw(face).ellipse((0, 0, d - 1, d - 1), outline=GOLD + (255,), width=_s(RING))
    return face

def _background(w: int, h: int, custom: Optional[bytes] = None):
    """Фон картинки: своя картинка (по центру, с затемнением) либо стандартный градиент.
    Не читается или слишком велика - градиент."""
    if custom:
        try:
            with Image.open(io.BytesIO(custom)) as im:
                if im.width * im.height > BG_MAX_PIXELS:
                    raise ValueError("слишком большая картинка")
                photo = ImageOps.fit(im.convert("RGB"), (w, h), RESAMPLE)
            return Image.blend(photo, Image.new("RGB", (w, h), (0, 0, 0)), POLL_BG_DIM)
        except Exception:
            pass
    grad = Image.linear_gradient("L").resize((w, h))                  # сверху чёрный, снизу белый
    return Image.composite(Image.new("RGB", (w, h), BG_BOTTOM), Image.new("RGB", (w, h), BG_TOP), grad)

# ---------- Сборка картинки ----------

def render_result(title: str, winners: list, stats: str, extra: int = 0,
                  background: Optional[bytes] = None) -> bytes:
    """PNG-итог опроса. Со своим фоном картинка имеет пропорции фона, поэтому он виден целиком."""
    if not winners:
        raise ValueError("Нет победителей для картинки.")
    cap = max(AVATAR_DIA)
    if len(winners) > cap:
        extra += len(winners) - cap
        winners = winners[:cap]
    n = len(winners)

    _f, cyr = _font(20)
    names = [clean_text(t.name) or "?" for t in winners]
    title = clean_text(title)
    more = f"Ещё победителей: {extra}"
    if not cyr:                                                       # шрифта с кириллицей нет: всё в ASCII
        more = f"+{extra} more"
        names, title, stats = [_ascii(x) for x in names], _ascii(title), _ascii(stats)

    dia = AVATAR_DIA[n]
    inner = W - 2 * PAD
    if n == 1:
        name_fonts = [_fit_one(names[0], NAME_SIZE, NAME_MIN, inner)]
        name_h = _lh(NAME_SIZE)
    else:
        name_fonts = [_fit_one(x, MULTI_NAME_SIZE, MULTI_NAME_MIN, dia + GAP - 10) for x in names]
        name_h = _lh(MULTI_NAME_SIZE)
    title_f, title_size, title_lines = _fit_title(title, inner)
    stats_f = _font(_s(STATS_SIZE))[0]
    more_f = _font(_s(MORE_SIZE))[0]

    content_h = (dia + 24 + name_h + 20 + 4 + 22
                 + len(title_lines) * _lh(title_size) + 20 + _lh(STATS_SIZE)
                 + (_lh(MORE_SIZE) if extra else 0))
    height = content_h + 2 * PAD
    if background:
        height = max(height, round(W * POLL_BG_H / POLL_BG_W))        # 900x720 для фона 1800x1440

    img = _background(_s(W), _s(height), background)
    d = ImageDraw.Draw(img)

    y = (height - content_h) // 2                                     # содержимое по центру по высоте
    x0 = (W - (n * dia + (n - 1) * GAP)) / 2
    for i, tok in enumerate(winners):
        x = x0 + i * (dia + GAP)
        tile = _avatar_tile(tok, names[i], dia)
        img.paste(tile, (_s(x), _s(y)), tile)
        if n > 1:
            f, text = name_fonts[i]
            _center(d, _s(x + dia / 2), _s(y + dia + 24), text, f, WHITE)
    y += dia + 24
    if n == 1:
        f, text = name_fonts[0]
        _center(d, _s(W / 2), _s(y), text, f, WHITE)
    y += name_h + 20

    d.rounded_rectangle((_s(W / 2 - 60), _s(y), _s(W / 2 + 60), _s(y + 4)), radius=_s(2), fill=GOLD)
    y += 4 + 22
    for line in title_lines:                                          # название опроса золотым цветом
        _center(d, _s(W / 2), _s(y), line, title_f, GOLD)
        y += _lh(title_size)
    y += 20
    _center(d, _s(W / 2), _s(y), stats, stats_f, WHITE)
    y += _lh(STATS_SIZE)
    if extra:
        _center(d, _s(W / 2), _s(y), more, more_f, MUTED)

    buf = io.BytesIO()
    img.resize((W, height), RESAMPLE).save(buf, "PNG", compress_level=3)
    return buf.getvalue()

async def render_result_async(title: str, winners: list, stats: str, extra: int = 0,
                              background: Optional[bytes] = None) -> bytes:
    """Рисует в отдельном потоке (по одной картинке за раз на весь бот)."""
    return await render_in_thread(render_result, title, list(winners), stats, extra, background)