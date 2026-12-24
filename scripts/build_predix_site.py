"""Сборка страницы-портфеля: site/predix.html.

Шаблон — scripts/predix_template.html (светлая editorial-тема «бумага/медь/сланец»,
Literata + Manrope, без внешних зависимостей). Шрифты встраиваются как data URI,
страница полностью автономна. Карточки направлений — из projects/*/README.md;
держать содержимое в синхронизации со статусами в репозитории.
"""
from __future__ import annotations

import base64
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "scripts" / "predix_template.html"
OUT = ROOT / "site" / "predix.html"


def _data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _fonts_css() -> str:
    base = ROOT / "site" / "assets"
    css = (base / "fonts.css").read_text(encoding="utf-8") + "\n" + (base / "manhattan-fonts.css").read_text(encoding="utf-8")
    blocks = re.split(r"(?=@font-face)", css)
    keep = [b for b in blocks if "@font-face" in b and ("'Manrope'" in b or "'Literata'" in b)]
    css = "".join(keep)
    names = sorted(set(re.findall(r"fonts/([\w\-.]+\.woff2)", css)))
    for name in names:
        uri = _data_uri(base / "fonts" / name, "font/woff2")
        css = re.sub(rf"url\(['\"]?fonts/{re.escape(name)}['\"]?\)", f"url({uri})", css)
    return css


def build() -> Path:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    tpl = tpl.replace("/*__FONTS__*/", _fonts_css())
    left = sorted(set(re.findall(r"\{\{[\w]+\}\}", tpl)))
    if left:
        raise SystemExit(f"Незаполненные токены: {left}")
    if "/*__FONTS__*/" in tpl:
        raise SystemExit("Шрифты не подставлены")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(tpl, encoding="utf-8")
    return OUT


if __name__ == "__main__":
    path = build()
    text = path.read_text(encoding="utf-8")
    print("written:", path, path.stat().st_size, "| unresolved tokens:", sorted(set(re.findall(r"\{\{[\w]+\}\}", text)))[:10])
