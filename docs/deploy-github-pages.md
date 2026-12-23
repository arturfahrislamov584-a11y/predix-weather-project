# Публикация сайта на GitHub Pages

Сайт — один автономный файл `site/index.html` (46 КБ, без внешних ресурсов, работает офлайн и на мобильных).

## Сборка

```powershell
.\.venv\Scripts\python.exe scripts\build_site.py   # → site/index.html + site/.nojekyll
```

Скрипт берёт реальные данные проекта: `data/eval/mvp_multi_city.json`, `data/eval/mvp_eval.json`,
`data/audit/supply.json`, `data/audit/settlements.json`, `reports/landscape/weather_series.csv`,
последнее решение из `data/decisions/*.json` и счётчики реестра `data/predix.db`.
После изменения данных сайт пересобирается тем же скриптом.

## Проверка

```powershell
multitool-node --skill websites site.cjs check site\index.html
multitool-node --skill websites verify.cjs site\index.html --actions <путь к actions.json>
```

Результат последней проверки: `check` — `ok: true`, 0 ошибок; `verify` — `status: OK` на 1440px и 390px,
11 действий интерфейса (переключение метрики Brier/CRPS/Log loss/MAE, поиск города, сортировка,
вкладки гипотез), без горизонтального переполнения и ошибок консоли.

## Публикация — выполнена

Сайт опубликован на GitHub Pages:

- **Страница:** https://arturfahrislamov584-a11y.github.io/predix-weather/
- **Репозиторий:** https://github.com/arturfahrislamov584-a11y/predix-weather (публичный, ветка `main`, корень — файлы из `site/`)
- Вход `gh` выполнен под аккаунтом `arturfahrislamov584-a11y` (keyring).

Проверка: Pages `status: built`, страница отвечает HTTP 200, заголовок Predix Weather на месте.
Локальная папка `site/` — это git-репозиторий с remote `origin`; после пересборки (`scripts/build_site.py`)
достаточно закоммитить и запушить `index.html`.

Повторная публикация/другой репозиторий:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy_github_pages.ps1            # predix-weather
powershell -ExecutionPolicy Bypass -File scripts\deploy_github_pages.ps1 -Repo ...  # другое имя
```

Скрипт создаёт репозиторий при первом запуске, пушит `main` и включает Pages (`gh api --input pages.json repos/{owner}/{repo}/pages`).
Проверить статус: `gh api repos/arturfahrislamov584-a11y/predix-weather/pages` или вкладка Settings → Pages.

Альтернатива — репозиторий `<username>.github.io` (тогда файлы из `site/` кладутся в корень
пользовательского Pages-сайта; делать это стоит только если там нет другого содержания).

## Что на сайте

- **01 Рынок** — ландшафт Polymarket: 128 погодных серий (59 max / 51 min / 10 осадки / 5 климат / 3 ураганы),
  объёмы категорий, топ-16 городов, ограничение Kalshi (API 403 из РФ).
- **02 Аудит** — серия NYC: 695 событий, 6048 диапазонов, медиана объёма $78 тыс., сверка итогов IEM/NCEI,
  смена правил и источника расчёта, живой стакан.
- **03 MVP и гипотезы** — мультигородской пилот (9 городов, 451 событие): интерактивный «городской проводник»
  с переключением метрики (Brier / CRPS / Log loss / MAE), поиском, сортировкой; вкладки H1/H2/H3.
- **04 Решение** — бумажная заявка по событию 24.12.2026: ансамбль ECMWF+GFS, 100 YES 60–61 °F,
  VWAP $0,0794, EV $31,65, баланс $491,98; таблица диапазонов с выбранной строкой.
- **05 План** — дорожная карта v2 и схема конвейера; **06 Данные** — счётчики реестра и команды воспроизведения.
