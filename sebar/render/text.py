from __future__ import annotations

from pathlib import Path
import re
import unicodedata
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

from config.settings import BASE_DIR


def load_font(path: Path | str, size: int) -> ImageFont.FreeTypeFont:
    p = Path(path)
    if not p.is_file():
        if not p.is_absolute():
            cand = BASE_DIR / p
            if cand.is_file():
                p = cand
            else:
                raise FileNotFoundError(f"Font file not found: {path}")
        else:
            raise FileNotFoundError(f"Font file not found: {path}")
    return ImageFont.truetype(str(p), size)


def strip_unrenderable(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in {"So", "Sk", "Cf", "Cs"})


def _clean_word(word: str) -> str:
    return re.sub(r"^\W+|\W+$", "", word, flags=re.UNICODE).lower()


def _wrap_words(
    words: list[str],
    font: ImageFont.FreeTypeFont,
    max_width: int,
    stroke_width: int,
    draw: ImageDraw.ImageDraw,
) -> list[list[str]]:
    lines: list[list[str]] = []
    current: list[str] = []
    for w in words:
        candidate = current + [w]
        cand_str = " ".join(candidate)
        bbox = draw.textbbox((0, 0), cand_str, font=font, stroke_width=stroke_width)
        w_px = bbox[2] - bbox[0]
        if w_px <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
                current = [w]
            else:
                lines.append([w])
                current = []
    if current:
        lines.append(current)
    return lines


def _line_fits(
    words: list[str],
    font: ImageFont.FreeTypeFont,
    max_width: int,
    stroke_width: int,
    draw: ImageDraw.ImageDraw,
) -> bool:
    bbox = draw.textbbox((0, 0), " ".join(words), font=font, stroke_width=stroke_width)
    return (bbox[2] - bbox[0]) <= max_width


def render_text_png(
    text: str,
    *,
    font_path: Path | str,
    font_size: int,
    max_width: int,
    max_lines: int,
    out: Path,
    color: tuple[int, int, int, int] = (255, 255, 255, 255),
    stroke: tuple[int, int, int, int] = (0, 0, 0, 255),
    stroke_width: int = 4,
    highlight: Sequence[str] = (),
    highlight_color: tuple[int, int, int, int] = (255, 214, 0, 255),
) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    words = strip_unrenderable(text).split()
    if not words:
        im = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        im.save(out, format="PNG")
        return out

    highlight_set = set()
    for h in highlight or ():
        for part in h.split():
            c = _clean_word(part)
            if c:
                highlight_set.add(c)

    measuring_im = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    measuring_draw = ImageDraw.Draw(measuring_im)

    min_size = max(1, int(round(font_size * 0.70)))
    selected_font: ImageFont.FreeTypeFont | None = None
    selected_lines: list[list[str]] | None = None

    for sz in range(font_size, min_size - 1, -1):
        f = load_font(font_path, sz)
        wrapped = _wrap_words(words, f, max_width, stroke_width, measuring_draw)
        if len(wrapped) <= max_lines and all(
            _line_fits(line, f, max_width, stroke_width, measuring_draw)
            for line in wrapped
        ):
            selected_font = f
            selected_lines = wrapped
            break

    if selected_lines is None:
        selected_font = load_font(font_path, min_size)
        wrapped = _wrap_words(
            words, selected_font, max_width, stroke_width, measuring_draw
        )
        truncated = wrapped[:max_lines]
        last_line = list(truncated[-1]) if truncated else []

        while last_line:
            cand = " ".join(last_line) + "…"
            bbox = measuring_draw.textbbox(
                (0, 0), cand, font=selected_font, stroke_width=stroke_width
            )
            if (bbox[2] - bbox[0]) <= max_width:
                last_line[-1] = last_line[-1] + "…"
                truncated[-1] = last_line
                break
            last_line.pop()
        else:
            orig_word = truncated[-1][0] if (truncated and truncated[-1]) else ""
            found = False
            for k in range(len(orig_word), 0, -1):
                cand = orig_word[:k] + "…"
                bbox = measuring_draw.textbbox(
                    (0, 0), cand, font=selected_font, stroke_width=stroke_width
                )
                if (bbox[2] - bbox[0]) <= max_width:
                    truncated[-1] = [cand]
                    found = True
                    break
            if not found:
                truncated[-1] = ["…"]

        selected_lines = truncated

    ascent, descent = selected_font.getmetrics()
    line_height = ascent + descent + stroke_width * 2 + 8
    canvas_w = max_width + 200
    canvas_h = line_height * len(selected_lines) + 200

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    cur_y = 50.0
    for line in selected_lines:
        line_str = " ".join(line)
        line_bbox = draw.textbbox(
            (0, 0), line_str, font=selected_font, stroke_width=stroke_width
        )
        line_w = line_bbox[2] - line_bbox[0]
        cur_x = (canvas_w - line_w) / 2.0 - line_bbox[0]

        for w in line:
            is_hl = _clean_word(w) in highlight_set
            w_color = highlight_color if is_hl else color
            draw.text(
                (cur_x, cur_y),
                w,
                font=selected_font,
                fill=w_color,
                stroke_width=stroke_width,
                stroke_fill=stroke,
            )
            cur_x += draw.textlength(w + " ", font=selected_font)
        cur_y += line_height

    bbox = canvas.getbbox()
    if bbox is not None:
        tight_canvas = canvas.crop(bbox)
    else:
        tight_canvas = Image.new("RGBA", (1, 1), (0, 0, 0, 0))

    tight_canvas.save(out, format="PNG")
    return out
