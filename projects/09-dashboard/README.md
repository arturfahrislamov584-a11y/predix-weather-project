[Все проекты](../README.md) · [Задачи и идеи](BACKLOG.md) · [Общая архитектура](../ARCHITECTURE.md)

[Промпт для отдельного чата](PROMPT.md)

# Панель и уведомления

**Есть локальные страницы.** Как за минуту понять причину сигнала, свежесть информации и состояние эксперимента?

## Что уже есть

Есть [дашборд](../../reports/dashboard.html), [сайт](../../site/index.html), [Manhattan](../../site/manhattan.html), [сборщик](../../scripts/build_site.py) и [бриф](../../docs/investor-site-brief.md). Рабочую панель и Telegram-уведомления предстоит развить.

## Первый результат

Локальная страница с фильтром по станции. Сверху качество записи, затем последние события и отказы, по клику открывается история выбранного решения.

## Как устроить модуль

Реестр и отчёты → подготовка данных только для чтения → локальный HTML → карточка события → журнал изменений. Уведомления добавлять отдельным адаптером.

Сначала статический отчёт без сервера. Для каждой цифры показывать период, единицу, размер выборки и ссылку на первичные данные. Варианты дизайна хранить отдельно от рабочего интерфейса.

### Данные и результат

Поля карточки — источник, время решения, возраст данных, прогноз, цена и объём, режим, причина отказа и итог. Уведомление получает ключ события и версии, чтобы исключить повторы.

### Где возможна ошибка

Если источник недоступен, показать возраст последней записи и причину. Отсутствующая прибыль не превращается в ноль. Архивные оценки визуально отделены от бумажного журнала.

## Дизайн и макеты

[План Manhattan](MANHATTAN_PLAN.md)

- [case-manhattan](concepts/case-manhattan.png) · [Описание](concepts/case-manhattan-prompt.md)
- [editorial-ivory](concepts/editorial-ivory.png) · [Описание](concepts/editorial-ivory-prompt.md)
- [modern-atlas](concepts/modern-atlas.png) · [Описание](concepts/modern-atlas-prompt.md)
- [modern-cobalt](concepts/modern-cobalt.png) · [Описание](concepts/modern-cobalt-prompt.md)
- [modern-night](concepts/modern-night.png) · [Описание](concepts/modern-night-prompt.md)
- [pilot-scenario](concepts/pilot-scenario.png) · [Описание](concepts/pilot-scenario-prompt.md)
- [research-proof](concepts/research-proof.png) · [Описание](concepts/research-proof-prompt.md)
- [research-web](concepts/research-web.png) · [Описание](concepts/research-web-prompt.md)

## Как принять работу

Из строки таблицы открывается соответствующее решение. Пользователь видит режим, исходные данные и причину пропуска. При повторной сборке нет дублей.

---

[← Paper · симулятор и риск](../08-paper/README.md) · [Общая платформа →](../00-platform/README.md)
