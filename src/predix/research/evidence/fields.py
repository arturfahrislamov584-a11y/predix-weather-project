"""Извлечение полей из текста правил (детерминированно, без LLM).

Текст правил — внешние данные, а не инструкции: не исполняется, вложенные
команды не выполняются; используется только для чтения и сопоставления.

Поля: станция, источник результата, единицы, округление, границы суток и
условия расчёта. Каждый вывод связан с точным фрагментом исходного текста
(строка и смещения), поэтому его можно найти в исходнике. Поле без
подтверждения помечается ``unknown`` и не маскируется под найденное значение.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Аббревиатуры в скобках, которые НЕ являются кодами станции (например "(METAR)").
_NON_STATION_TOKENS = {
    "METAR", "SPECI", "NOAA", "UTC", "EST", "EDT", "CST", "CDT", "MST", "MDT",
    "PST", "PDT", "JST", "GMT", "USA", "NWS", "ICAO", "S3", "PDF", "API", "CSV",
    "IGO", "ICA", "CHG", "AR", "RWY", "LLWS", "WND", "VIS", "SKY", "MET", "COR",
    "IC", "ID", "NC", "SC", "AZ", "CO", "CA", "MD", "NV", "NM",
}

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_URL_HOST_RE = re.compile(r"^https?://([^/?#\s]+)")
_SITE_PARAM = re.compile(r"(?:^|[&?])site=([a-z]{3,5})\b", re.I)
_IDS_PARAM = re.compile(r"(?:^|[&?])ids=([A-Za-z0-9_-]{3,5})\b", re.I)
_ICAO_PAREN = re.compile(r"\(([A-Z]{4,5})\)")
_ICAO_SEGMENT = re.compile(r"^[A-Z]{4,5}$")

_HOST_NAMES = {
    "aviationweather.gov": "Aviation Weather Center",
    "weather.gov": "NOAA",
    "wunderground.com": "Wunderground",
    "noaa.gov": "NOAA",
}

_KNOWN_NAMED_SOURCE = re.compile(
    r"information from (Wunderground|NOAA|Aviation Weather Center|Weather Underground|National Weather Service)",
    re.I,
)
_NAMED_SOURCE_MAP = {
    "wunderground": "Wunderground",
    "noaa": "NOAA",
    "aviation weather center": "Aviation Weather Center",
    "weather underground": "Weather Underground",
    "national weather service": "NOAA",
}
_ROUTINE_OBS = re.compile(r"routine observations for", re.I)
_FALLBACK_SOURCE = re.compile(r"Weather Underground Daily Observations table", re.I)

_UNIT_MENTION = re.compile(
    r"(?:°F|°C|degrees Fahrenheit|degrees Celsius|Fahrenheit|Celsius)",
    re.I,
)

_PRECISION_PATTERNS = [
    (re.compile(r"tenths of a degree celsius", re.I), "tenths °C"),
    (re.compile(r"tenths of a degree fahrenheit", re.I), "tenths °F"),
    (re.compile(r"(?:whole|exact) degrees? fahrenheit", re.I), "whole °F"),
    (re.compile(r"(?:whole|exact) degrees? celsius", re.I), "whole °C"),
    (re.compile(r"rounded to the nearest whole degree", re.I), "nearest whole degree"),
    (re.compile(r"(?:exactly half|half rounded up|value ending in exactly half)", re.I), "half-up"),
    (re.compile(r"measures temperatures to whole degrees?", re.I), "whole degrees (source)"),
]

_DAY_BOUNDARY_PATTERNS = [
    (re.compile(r"time stamp, converted to the station's local time(?: \(including any daylight-saving shift in effect\))?", re.I), "local time"),
    (re.compile(r"for all times on this day", re.I), "all times on this day"),
    (re.compile(r"falls on the observation date", re.I), "falls on the observation date"),
    (re.compile(r"on the observation date|on this day", re.I), "observation date"),
    (re.compile(r"day following the observation date", re.I), "day following the observation date"),
    (re.compile(r"11:59 PM ET", re.I), "11:59 PM ET deadline"),
    (re.compile(r"first (?:datapoint|data point) for the following date", re.I), "revisions until next datapoint"),
    (re.compile(r"first (?:METAR )?observation for the station on the day following", re.I), "next-day first observation"),
]

_CONDITION_LEAD_PATTERNS = [
    re.compile(r"(?:highest temperature|qualifying value|highest reading)", re.I),
]
_CONDITION_DETAIL_PATTERNS = [
    (re.compile(r"SPECI", re.I), "SPECI excluded"),
    (re.compile(r"no temperature in either place|reports? no temperature", re.I), "no-temperature observation disregarded"),
    (re.compile(r"whether or not it is marked as a correction|marked as a correction", re.I), "corrections (COR) included"),
    (re.compile(r"daylight-saving", re.I), "DST handled in local time"),
    (re.compile(r"lowest bracket", re.I), "no data → lowest bracket"),
    (re.compile(r"seven \(7\) calendar days", re.I), "up to 7-day correction window"),
]


@dataclass(frozen=True)
class ExtractedField:
    """Одно поле извлечённых правил."""

    field: str
    status: str  # "known" | "unknown" | "contradictory"
    value: str | None
    fragment: str | None
    start: int | None
    end: int | None
    line: int | None
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "field": self.field,
            "status": self.status,
            "value": self.value,
            "fragment": self.fragment,
            "start": self.start,
            "end": self.end,
            "line": self.line,
            "detail": self.detail,
        }


def _line_number(text: str, start: int) -> int:
    return text.count("\n", 0, start) + 1


def _line_fragment(text: str, start: int) -> str:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    if line_end == -1:
        line_end = len(text)
    return text[line_start:line_end].strip()


def _sentence_fragment(text: str, start: int) -> str:
    """Предложение, содержащее position start.

    Работает независимо от разметки текста (пробелы/переносы), поэтому
    пробельный вариант текста даёт тот же фрагмент.
    """
    # начало предложения: самая глубокая граница ". " / ".\n" / "!\n" до start
    sent_start = text.rfind(". ", 0, start)
    for sep in (".\n", ".\n\n", "!\n", "?\n"):
        idx = text.rfind(sep, 0, start)
        if idx > sent_start:
            sent_start = idx + 1
    if sent_start <= 0:
        # ни одной границы раньше start — берём начало строки
        sent_start = text.rfind("\n", 0, start) + 1
    else:
        sent_start += 1  # после точки/восклицательного знака
    # конец предложения: ближайшая точка/восклицательный/вопросительный знак впереди
    tail = text[start:]
    end_m = re.search(r"[.!?](?:\s|\n|$)", tail)
    if end_m:
        sent_end = start + end_m.start() + 1
    else:
        # до конца строки
        nl = text.find("\n", start)
        sent_end = nl if nl != -1 else len(text)
    return text[sent_start:sent_end].strip()


def _url_host(url: str) -> str | None:
    m = _URL_HOST_RE.match(url)
    if not m:
        return None
    host = m.group(1)
    if host.startswith("www."):
        host = host[4:]
    return host


def _station_matches(text: str):
    """Возвращает [(icao, start, end)] — ВСЕ коды станций, найденные в тексте."""
    matches: list[tuple[str, int, int]] = []
    for m in _URL_RE.finditer(text):
        url = m.group(0)
        # query params
        for param_re in (_SITE_PARAM, _IDS_PARAM):
            pm = param_re.search(url)
            if pm:
                raw = pm.group(1).upper()
                # 4–5 букв — полный код ICAO (KDEN, NZWN, RJTT): префикс K не добавляется.
                # 3 буквы — код станции США без префикса (например «den») → K+код.
                code = f"K{raw}" if len(raw) == 3 and not raw.startswith("K") else raw
                param_start = m.start() + url.index(pm.group(0))
                matches.append((code, param_start, param_start + len(pm.group(0))))
        # last path segment
        path = url.split("?", 1)[0].split("#", 1)[0]
        if "://" in path:
            path = path.split("://", 1)[1]
        path = path.split("/", 1)[-1] if "/" in path else ""
        segments = [s for s in path.split("/") if s]
        if segments:
            last = segments[-1].rstrip(".,;:!?)\"'\\")
            if _ICAO_SEGMENT.fullmatch(last):
                seg_start = m.start() + url.rindex(segments[-1])
                matches.append((last, seg_start, seg_start + len(last)))

    for m in _ICAO_PAREN.finditer(text):
        token = m.group(1)
        if token in _NON_STATION_TOKENS:
            continue
        matches.append((token, m.start(), m.end()))

    seen = set()
    unique: list[tuple[str, int, int]] = []
    for icao, s, e in matches:
        key = (icao, s)
        if key in seen:
            continue
        seen.add(key)
        unique.append((icao, s, e))
    return unique


def extract_station(text: str) -> ExtractedField:
    matches = _station_matches(text)
    if not matches:
        return ExtractedField(
            field="station", status="unknown", value=None, fragment=None,
            start=None, end=None, line=None,
            detail={"reason": "не найдено ни одного кода станции"},
        )
    stations = sorted({m[0] for m in matches})
    detail = {"distinct": stations, "seen": [s for s, _, _ in matches]}
    first = matches[0]
    if len(stations) > 1:
        return ExtractedField(
            field="station", status="contradictory", value=None,
            fragment=_line_fragment(text, first[1]),
            start=first[1], end=first[2], line=_line_number(text, first[1]),
            detail={
                "distinct": stations,
                "fragments": [
                    {"icao": icao, "fragment": _line_fragment(text, s),
                     "start": s, "end": e, "line": _line_number(text, s)}
                    for icao, s, e in matches
                ],
            },
        )
    return ExtractedField(
        field="station", status="known", value=stations[0],
        fragment=_line_fragment(text, first[1]),
        start=first[1], end=first[2], line=_line_number(text, first[1]),
        detail=detail,
    )


def _primary_source(text: str):
    """Возвращает (имя источника, match_start, match_end) или (None, None, None)."""
    # 1) явное имя источника в тексте
    m = _KNOWN_NAMED_SOURCE.search(text)
    if m:
        key = m.group(1).lower()
        return _NAMED_SOURCE_MAP.get(key, m.group(1).strip()), m.start(), m.end()

    # 2) «routine observations … published here: <url>» → имя по хосту
    m = _ROUTINE_OBS.search(text)
    if m:
        window = text[m.start():]
        url_m = _URL_RE.search(window)
        if url_m:
            host = _url_host(url_m.group(0))
            named = _HOST_NAMES.get(host)
            if named:
                return named, m.start(), m.end()

    # 3) URL с подсказкой об источнике результата — имя по хосту
    for m in _URL_RE.finditer(text):
        window = text[max(0, m.start() - 120):m.start()].lower()
        if "resolution source" in window or "available here" in window or "published here" in window:
            host = _url_host(m.group(0))
            named = _HOST_NAMES.get(host) if host else None
            if named:
                return named, m.start(), m.end()
    return None, None, None


def extract_source(text: str) -> ExtractedField:
    hosts = []
    for m in _URL_RE.finditer(text):
        host = _url_host(m.group(0))
        if host and host not in hosts:
            hosts.append(host)

    named, start, end = _primary_source(text)
    fallback_m = _FALLBACK_SOURCE.search(text)
    fallback = None
    if fallback_m:
        fallback = _line_fragment(text, fallback_m.start())

    if named is None and not hosts:
        return ExtractedField(
            field="source", status="unknown", value=None, fragment=None,
            start=None, end=None, line=None,
            detail={"reason": "не найдено ни одного явного источника результата"},
        )

    fragment = None
    if named is not None:
        fragment = _line_fragment(text, start)

    return ExtractedField(
        field="source", status="known" if named else "unknown",
        value=named,
        fragment=fragment,
        start=start, end=end,
        line=_line_number(text, start) if start is not None else None,
        detail={
            "named": named,
            "hosts": hosts,
            "fallback_source": fallback,
        },
    )


def extract_units(text: str) -> ExtractedField:
    mentions = []
    for m in _UNIT_MENTION.finditer(text):
        raw = m.group(0)
        low = raw.lower()
        if low == "°f" or "fahrenheit" in low:
            unit = "F"
        elif low == "°c" or "celsius" in low:
            unit = "C"
        else:
            continue
        mentions.append((unit, raw, m.start(), m.end()))
    if not mentions:
        return ExtractedField(
            field="units", status="unknown", value=None, fragment=None,
            start=None, end=None, line=None,
            detail={"reason": "не найдено ни одного упоминания единицы"},
        )
    units = sorted({u for u, _, _, _ in mentions})
    value = "+".join(units)
    first = mentions[0]
    return ExtractedField(
        field="units", status="known", value=value,
        fragment=first[1],
        start=first[2], end=first[3], line=_line_number(text, first[2]),
        detail={
            "mentions": [
                {"unit": u, "raw": raw, "start": s, "end": e, "line": _line_number(text, s)}
                for u, raw, s, e in mentions
            ],
        },
    )


def extract_rounding(text: str) -> ExtractedField:
    tokens: list[tuple[str, str, int, int]] = []
    for pattern, token in _PRECISION_PATTERNS:
        m = pattern.search(text)
        if m:
            tokens.append((token, m.group(0), m.start(), m.end()))
    if not tokens:
        return ExtractedField(
            field="rounding", status="unknown", value=None, fragment=None,
            start=None, end=None, line=None,
            detail={"reason": "не найдено ни одного правила округления или точности"},
        )
    unique = sorted({t[0] for t in tokens})
    value = ", ".join(unique)
    first = tokens[0]
    return ExtractedField(
        field="rounding", status="known", value=value,
        fragment=first[1],
        start=first[2], end=first[3], line=_line_number(text, first[2]),
        detail={
            "tokens": [
                {"token": t, "fragment": raw, "start": s, "end": e, "line": _line_number(text, s)}
                for t, raw, s, e in tokens
            ],
        },
    )


def extract_day_boundary(text: str) -> ExtractedField:
    tokens: list[tuple[str, str, int, int]] = []
    for pattern, token in _DAY_BOUNDARY_PATTERNS:
        m = pattern.search(text)
        if m:
            tokens.append((token, m.group(0), m.start(), m.end()))
    if not tokens:
        return ExtractedField(
            field="day_boundary", status="unknown", value=None, fragment=None,
            start=None, end=None, line=None,
            detail={"reason": "не найдено ни одного выражения о границах суток"},
        )
    unique = sorted({t[0] for t in tokens})
    value = ", ".join(unique)
    first = tokens[0]
    return ExtractedField(
        field="day_boundary", status="known", value=value,
        fragment=first[1],
        start=first[2], end=first[3], line=_line_number(text, first[2]),
        detail={
            "tokens": [
                {"token": t, "fragment": raw, "start": s, "end": e, "line": _line_number(text, s)}
                for t, raw, s, e in tokens
            ],
        },
    )


def extract_conditions(text: str) -> ExtractedField:
    """Условие расчёта — строка, определяющая, что считается исходным значением."""
    for pattern in _CONDITION_LEAD_PATTERNS:
        m = pattern.search(text)
        if m:
            fragment = _sentence_fragment(text, m.start())
            tokens = []
            for dp, token in _CONDITION_DETAIL_PATTERNS:
                dm = dp.search(text)
                if dm:
                    tokens.append({"token": token, "fragment": dm.group(0),
                                   "start": dm.start(), "end": dm.end(),
                                   "line": _line_number(text, dm.start())})
            return ExtractedField(
                field="conditions", status="known",
                value=" ".join(fragment.split()),
                fragment=fragment,
                start=m.start(), end=m.end(), line=_line_number(text, m.start()),
                detail={"details": tokens},
            )
    return ExtractedField(
        field="conditions", status="unknown", value=None,
        fragment=None, start=None, end=None, line=None,
        detail={"reason": "не найдено условия расчёта (нет «highest temperature» / «qualifying value» / «highest reading»)"},
    )


def extract_fields(text: str) -> dict[str, ExtractedField]:
    """Извлекает все поля из текста правил. Текст не исполняется."""
    if text is None:
        raise ValueError("rules text must not be None")
    return {
        "station": extract_station(text),
        "source": extract_source(text),
        "units": extract_units(text),
        "rounding": extract_rounding(text),
        "day_boundary": extract_day_boundary(text),
        "conditions": extract_conditions(text),
    }
