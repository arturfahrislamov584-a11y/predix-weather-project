"""Тесты модуля панели одного события и журнала отказов."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from predix.research.dashboard.core import (  # noqa: E402
    DEFAULT_ARCHIVE_LIMIT,
    DashboardEvent,
    build_payload,
    load_paper_events,
    load_archive_events,
    count_fields,
    esc,
    fmt_money,
    fmt_prob,
    fmt_price,
)
from predix.research.dashboard.demo import demo_failure, DEMO_UID  # noqa: E402
from predix.research.dashboard.notify import (  # noqa: E402
    NotifyError,
    build_notification,
    dedup_key,
    deliver,
    format_notification,
    main as notify_main,
    validate_rule_version,
)
from predix.research.dashboard.page import render_html, telegram_message, telegram_default  # noqa: E402


# ---------------------------------------------------------------------------
# Модель и форматирование
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_esc_quotes(self):
        assert esc('<a href="x">') == "&lt;a href=&quot;x&quot;&gt;"

    def test_fmt_money(self):
        assert fmt_money(8.017046) == "$8,02"
        assert fmt_money(None) == "—"
        assert fmt_money(float("nan")) == "—"

    def test_fmt_prob(self):
        assert fmt_prob(0.39669421487603307) == "39,7%"
        assert fmt_prob(None) == "—"

    def test_fmt_price(self):
        assert fmt_price(0.0794395) == "$0,0794"
        assert fmt_price(None) == "—"

    def test_count_fields(self):
        assert count_fields([True, False, True], 3, []) == (2, 3)


# ---------------------------------------------------------------------------
# Демо-запись (явно маркированная)
# ---------------------------------------------------------------------------

class TestDemo:
    def test_demo_is_marked(self):
        ev = demo_failure()
        assert ev.kind == "demo"
        assert ev.status == "REJECTED"
        assert ev.note and "Синтетическая" in ev.note
        assert ev.reject_reason
        assert "min_edge" in ev.reject_reason

    def test_demo_does_not_look_real(self):
        ev = demo_failure()
        assert "demo" in ev.uid
        assert "demo" in ev.event_id
        assert ev.source_file.startswith("демо")
        assert "не факт" in ev.source_label

    def test_demo_telegram_message(self):
        ev = demo_failure().to_dict()
        msg = telegram_message(ev)
        assert "ОТКАЗ" in msg
        assert "min_edge" in msg
        assert "Не факт" in msg


# ---------------------------------------------------------------------------
# Реальная запись (data/decisions + reconcile + eval)
# ---------------------------------------------------------------------------

REAL_DECISIONS = REPO_ROOT / "data" / "decisions"
HAS_REAL = REAL_DECISIONS.exists() and any(REAL_DECISIONS.glob("decision-*.json"))


@pytest.mark.skipif(not HAS_REAL, reason="нет реальных данных decisions")
class TestRealDecision:
    def test_paper_event_loaded(self):
        events = load_paper_events(REPO_ROOT)
        assert events, "не загружено ни одной бумажной заявки"
        ev = events[0]
        assert ev.kind == "paper"
        assert ev.station == "KLGA"
        assert ev.status == "FILLED"
        assert ev.price == pytest.approx(0.0794395, rel=1e-4)
        assert ev.volume == pytest.approx(100.0)
        assert ev.decision_at == "2026-12-23T06:45:32Z"

    def test_settlement_attached(self):
        events = load_paper_events(REPO_ROOT)
        assert any(ev.settlement == "PENDING" for ev in events), "ожидается PENDING по reconcile.json"

    def test_forecast_present(self):
        events = load_paper_events(REPO_ROOT)
        ev = events[0]
        assert ev.forecast is not None
        assert ev.forecast.get("run_time") == "2026-12-22T12:00:00Z"
        assert ev.forecast.get("T") == pytest.approx(59.4)
        assert ev.forecast.get("prob") == pytest.approx(0.39669421487603307, rel=1e-3)

    def test_completeness_not_zero(self):
        events = load_paper_events(REPO_ROOT)
        ev = events[0]
        assert ev.completeness_present >= 5
        assert ev.completeness_total == 8

    def test_telegram_message_paper(self):
        ev = load_paper_events(REPO_ROOT)[0].to_dict()
        msg = telegram_message(ev)
        assert "бумажная заявка" in msg
        assert "FILLED" in msg
        assert "PENDING" in msg


class TestPayload:
    def test_payload_counts(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=True)
        meta = payload["meta"]
        assert meta["real_count"] >= 1
        assert meta["demo_count"] == 1
        assert meta["archive_count"] >= 1
        assert meta["total_events"] == meta["real_count"] + meta["demo_count"] + meta["archive_count"]
        assert meta["demo_present"] is True

    def test_demo_not_mixed_with_real_ids(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=True)
        uids = [ev["uid"] for ev in payload["events"]]
        assert DEMO_UID in uids
        # демо не меняет реальные записи
        real = [ev for ev in payload["events"] if ev["kind"] == "paper"]
        assert real and all(not ev["uid"].startswith("demo:") for ev in real)

    def test_archive_events_have_no_invented_volume(self):
        payload = build_payload(REPO_ROOT, demo=False, include_archive=True)
        archive = [ev for ev in payload["events"] if ev["kind"] == "archive"]
        assert archive
        for ev in archive[:10]:
            assert ev["volume"] is None
            assert ev["forecast"] is None
            assert ev["decision_at"] is None


# ---------------------------------------------------------------------------
# HTML-страница
# ---------------------------------------------------------------------------

class TestRender:
    def test_html_is_self_contained(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=False)
        page = render_html(payload)
        assert 'lang="ru"' in page
        assert 'viewport' in page
        assert '<script src=' not in page  # нет внешних скриптов
        assert '<link ' not in page       # нет внешних таблиц стилей
        assert 'cdn.jsdelivr' not in page
        assert 'cdnjs' not in page
        assert 'fonts.googleapis' not in page

    def test_html_escapes_external_text(self):
        payload = build_payload(REPO_ROOT, demo=False, include_archive=False)
        # подставляем опасную запись и проверяем экранирование
        for ev in payload["events"]:
            if ev["kind"] == "paper":
                ev["event_slug"] = '<img src=x onerror="alert(1)">'
        page = render_html(payload)
        assert '<img src=x' not in page
        assert '&lt;img src=x' in page

    def test_html_has_markers(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=False)
        page = render_html(payload)
        # маркеры: бумажные/архивные/демо, предпросмотр TG
        assert "Панель одного события и журнала отказов" in page
        assert "Бумажная" in page
        assert "Предпросмотр Telegram-сообщения" in page
        assert "не отправлено" in page
        assert "Скопировать текст" in page

    def test_html_demo_banner(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=False)
        page = render_html(payload)
        assert "Демонстрационная запись" in page or "демо" in page.lower()

    def test_empty_state_markup(self):
        payload = build_payload(REPO_ROOT, demo=False, include_archive=False)
        payload["events"] = []
        payload["meta"]["total_events"] = 0
        payload["meta"]["real_count"] = 0
        page = render_html(payload)
        # empty-state скрыт по умолчанию, но должен быть в разметке
        assert 'id="empty-state"' in page

    def test_telegram_default_message(self):
        payload = build_payload(REPO_ROOT, demo=False, include_archive=False)
        msg = telegram_default(payload)
        assert "срез данных" in msg
        assert "События" in msg


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class TestNotifyAdapter:
    def test_rule_version_required(self):
        with pytest.raises(NotifyError):
            validate_rule_version("", "edge_ensemble_v1")
        with pytest.raises(NotifyError):
            validate_rule_version("dec-1", None)
        assert validate_rule_version(" dec-1 ", " strat ") == ("dec-1", "strat")

    def test_dedup_key_includes_event_and_rule_version(self):
        key = dedup_key("ord-1", "dec-1", "strat-1")
        assert key == "ord-1|dec-1|strat-1"

    def test_preview_formats_without_sending(self):
        out: list[str] = []
        result = deliver(
            "ord-1", "dec-1", "strat-1", "Текст сообщения", out=out.append
        )
        text = "\n".join(out)
        assert result["status"] == "preview"
        assert result["sent"] is False
        assert result["mode"] == "preview"
        assert "ПРЕДПРОСМОТР (не отправлено)" in text
        assert "ord-1" in text and "dec-1" in text and "strat-1" in text
        assert "Текст сообщения" in text
        assert "не отправлено" in text

    def test_send_without_consent_blocked(self):
        out: list[str] = []
        result = deliver(
            "ord-1", "dec-1", "strat-1", "Текст", send=True, consent=False, out=out.append
        )
        assert result["status"] == "blocked"
        assert result["reason"] == "consent_required"
        assert result["sent"] is False
        assert any("согласи" in line.lower() for line in out)

    def test_send_with_consent_still_not_sent(self):
        out: list[str] = []
        result = deliver(
            "ord-1", "dec-1", "strat-1", "Текст", send=True, consent=True, out=out.append
        )
        assert result["status"] == "blocked"
        assert result["reason"] == "transport_not_configured"
        assert result["sent"] is False
        assert any("не настроен" in line for line in out)

    def test_notify_has_no_network_transport(self):
        src = (REPO_ROOT / "src" / "predix" / "research" / "dashboard" / "notify.py").read_text(encoding="utf-8")
        import re
        for mod in ("requests", "urllib", "smtplib", "socket", "httpx", "telegram"):
            assert not re.search(rf"(?m)^\s*(?:from|import)\s+{mod}\b", src)

    def test_cli_preview_prints_message(self, capsys):
        code = notify_main(
            [
                "--event-key", "ord-856cf7138cdf",
                "--decision-id", "dec-1",
                "--strategy-id", "edge_ensemble_v1",
                "--message", "Проверочное сообщение",
                "--root", str(REPO_ROOT),
            ]
        )
        captured = capsys.readouterr()
        assert code == 0
        assert "ПРЕДПРОСМОТР" in captured.out
        assert "Проверочное сообщение" in captured.out
        assert "edge_ensemble_v1" in captured.out

    def test_cli_send_without_consent_returns_3(self, capsys):
        code = notify_main(
            [
                "--event-key", "ord-1",
                "--decision-id", "dec-1",
                "--strategy-id", "strat-1",
                "--message", "Текст",
                "--send",
            ]
        )
        captured = capsys.readouterr()
        assert code == 3
        assert "согласи" in captured.out.lower()

    def test_cli_send_with_consent_returns_4(self, capsys):
        code = notify_main(
            [
                "--event-key", "ord-1",
                "--decision-id", "dec-1",
                "--strategy-id", "strat-1",
                "--message", "Текст",
                "--send",
                "--consent",
            ]
        )
        captured = capsys.readouterr()
        assert code == 4
        assert "не настроен" in captured.out

    def test_format_notification_contains_rule_version(self):
        note = build_notification("ord-1", "dec-1", "strat-1", "Привет")
        text = format_notification(note)
        assert "decision_id=dec-1" in text
        assert "strategy_id=strat-1" in text
        assert "ord-1|dec-1|strat-1" in text
        assert note.sent is False


@pytest.mark.skipif(not HAS_REAL, reason="нет реальных данных decisions")
class TestNotifyResolveReal:
    def test_cli_preview_resolves_order_id(self, capsys):
        code = notify_main(
            [
                "--event-key", "ord-856cf7138cdf",
                "--decision-id", "polymarket:1600771|edge_ensemble_v1|2026-12-23T06:45:32Z",
                "--strategy-id", "edge_ensemble_v1",
                "--root", str(REPO_ROOT),
            ]
        )
        captured = capsys.readouterr()
        assert code == 0
        assert "бумажная заявка" in captured.out
        assert "ord-856cf7138cdf" in captured.out


class TestArchiveLimit:
    def test_default_archive_limit_is_applied_by_cli(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--no-demo"])
        assert code == 0
        page = out.read_text(encoding="utf-8")
        assert '__DATA_JSON__' not in page
        import re
        m = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', page, re.S)
        assert m
        payload = json.loads(m.group(1))
        meta = payload["meta"]
        assert meta["archive_limit"] == DEFAULT_ARCHIVE_LIMIT
        assert meta["archive_count"] <= DEFAULT_ARCHIVE_LIMIT
        assert meta["archive_total"] >= meta["archive_count"]
        if meta["archive_total"] > DEFAULT_ARCHIVE_LIMIT:
            assert meta["archive_truncated"] is True
            assert meta["archive_count"] == DEFAULT_ARCHIVE_LIMIT

    def test_build_payload_archive_limit_and_total(self):
        payload = build_payload(REPO_ROOT, demo=False, include_archive=True, archive_limit=5)
        meta = payload["meta"]
        assert meta["archive_count"] == 5
        assert meta["archive_total"] >= 5
        assert meta["archive_truncated"] is (meta["archive_total"] > 5)

    def test_all_archive_flag_disables_limit(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        import re
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--no-demo", "--all-archive"])
        assert code == 0
        page = out.read_text(encoding="utf-8")
        m = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', page, re.S)
        meta = json.loads(m.group(1))["meta"]
        assert meta["archive_limit"] is None
        assert meta["archive_truncated"] is False
        assert meta["archive_count"] == meta["archive_total"]

    def test_page_has_separate_archive_mode_and_pagination(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=True, archive_limit=5)
        page = render_html(payload)
        assert 'id="mode-events"' in page
        assert 'id="mode-archive"' in page
        assert 'aria-selected="true"' in page
        assert 'id="pager"' in page
        assert 'id="page-info"' in page
        assert "PAGE_SIZE = 25" in page
        assert "Архив усечён" in page or "вынесены в отдельный режим" in page

    def test_page_has_notify_mode_switch_preview_default(self):
        payload = build_payload(REPO_ROOT, demo=True, include_archive=False)
        page = render_html(payload)
        assert 'name="tg-mode"' in page
        assert 'value="preview" checked' in page
        assert 'value="send"' in page
        assert "Отправка отключена" in page
        assert "не отправлено" in page


class TestCli:
    def test_main_notify_send_without_consent_refused(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--notify-mode", "send"])
        assert code == 3
        assert not out.exists()

    def test_main_notify_send_with_consent_not_sent(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--notify-mode", "send", "--notify-consent"])
        assert code == 4
        assert not out.exists()

    def test_integration_doc_exists_and_describes_adapter(self):
        doc = REPO_ROOT / "projects" / "09-dashboard" / "INTEGRATION.md"
        assert doc.exists()
        text = doc.read_text(encoding="utf-8")
        assert "notify.py" in text
        assert "decision_id" in text and "strategy_id" in text
        assert "--send" in text
        assert "--archive-limit" in text

    def test_main_no_args_writes_page(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--no-archive", "--demo"])
        assert code == 0
        assert out.exists()
        page = out.read_text(encoding="utf-8")
        assert "<!doctype html>" in page

    def test_main_demo_only(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        out = tmp_path / "index.html"
        code = main(["--root", str(REPO_ROOT), "--out", str(out), "--demo"])
        assert code == 0
        page = out.read_text(encoding="utf-8")
        assert "demo:rejected" in page

    def test_main_no_data_fails_with_diagnostics(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        # пустой корень без источников и без демо — только диагностика
        fake = tmp_path / "fake_root"
        fake.mkdir()
        out = tmp_path / "index.html"
        code = main(["--root", str(fake), "--out", str(out), "--no-demo"])
        assert code == 2

    def test_main_no_real_data_gives_demo_page(self, tmp_path):
        from predix.research.dashboard.__main__ import main
        # пустой корень: нет реальных источников — демонстрационный результат
        fake = tmp_path / "fake_root"
        fake.mkdir()
        out = tmp_path / "index.html"
        code = main(["--root", str(fake), "--out", str(out)])
        assert code == 0
        page = out.read_text(encoding="utf-8")
        assert "demo:rejected" in page
