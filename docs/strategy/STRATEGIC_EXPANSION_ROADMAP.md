# Qivara — Strategic Expansion Roadmap

Статус: **реестр будущих направлений** (16.12.2026, решение владельца). Документ собирает в одном месте ссылки на концепции направлений, которые Qivara может открыть после текущей программы.

Правила:

- текущая последовательность не меняется: этапы 00–10 MASTER_ROADMAP, этапы Translation Engine (TRANSLATION_ROADMAP) и фазы Knowledge Engine A–J идут как утверждено;
- новые направления не разрабатываются, новые сервисы не создаются, код, миграции и инфраструктура не меняются;
- каждое направление открывается отдельным решением владельца: сначала план, оценка стоимости, проверка прав, затем этапы с приёмкой;
- при открытии направления максимально переиспользуются существующие компоненты (Translation Core, AI Router, Cost Ledger, бюджеты и kill switch, Job Engine, Story Intelligence, Memory Engine, Glossary, Knowledge Engine, Illustration, Edition, Rights). Отдельные хранилища ключей, маршрутизация, тарифы и бюджеты не создаются.

## Направления

| # | Направление | Суть | Концепция | Статус |
| --- | --- | --- | --- | --- |
| 1 | Universal Translation Core | Ядро перевода, не привязанное к новеллам: сегментация, токен-бюджет, шаблоны, терминология, сборка, проверка полноты, повторы, учёт стоимости. Предметная специфика подключается через Domain Profiles (сейчас только LITERARY) | [`docs/TRANSLATION_ROADMAP.md`](../TRANSLATION_ROADMAP.md), раздел «Universal Translation Architecture: Domain Profiles» | Архитектурный принцип зафиксирован; LITERARY в работе на этапе 2 Translation Engine; остальные профили только в roadmap |
| 2 | Professional Chinese Translation Platform | Самостоятельный профессиональный сервис перевода китайского контента на основе Universal Translation Core: профили TECHNICAL, FINANCIAL, SCIENTIFIC, LEGAL, BUSINESS, SOFTWARE, GENERAL | [`docs/TRANSLATION_ROADMAP.md`](../TRANSLATION_ROADMAP.md) (там же); отдельная концепция будет оформлена при открытии направления | Только направление |
| 3 | China Knowledge Library | Направление обозначено владельцем | Концепция ещё не оформлена | Только название, содержание определит владелец |
| 4 | China Business Intelligence | Направление обозначено владельцем | Концепция ещё не оформлена | Только название, содержание определит владелец |
| 5 | Visual Publishing Factory | Перевод и локализация манги, манхвы, маньхуа, webtoons, ранобэ, иллюстрированных книг и графических романов; Visual Translation Factory из 15 компонентов; раздельные права на каждое издание | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), разделы 1–5 | Концепция принята 16.12.2026 |
| 6 | Qivara Color Edition | Колоризация чёрно-белой манги без изменения рисунка: Visual Identity Lock, Character и Location Visual Memory, Color Palette Registry, Visual Lab, визуальный QA, переключение ч/б и цвета в ридере, отдельные права | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 6 | Концепция принята 16.12.2026 |
| 7 | Japanese and Korean Content Expansion | Направления JA → RU/EN и KO → RU/EN для текста и комиксов: ранобэ, корейские веб-новеллы, манга, манхва, webtoons. В Knowledge Engine заложена расширяемость под японские и корейские имена | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 1 (форматы и языки) | Только направление |

## Коммерциализация

Зафиксированы два направления, описанные в [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 7:

1. **B2C** — собственное цифровое издательство лицензированной азиатской литературы и комиксов.
2. **B2B** — услуги автоматизированного перевода, локализации, колоризации и подготовки цифровых изданий для правообладателей.

## Порядок открытия

Порядок не утверждён. Решение принимает владелец после завершения текущей программы или раньше, отдельным решением. Обновлять этот документ при каждом новом направлении или изменении статуса.
