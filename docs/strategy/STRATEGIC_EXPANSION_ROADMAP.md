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
| 2 | Professional Chinese Translation Platform | Коммерческий сервис профессионального перевода китайского (позже японского и корейского) контента: форматы PDF/DOCX/EPUB/XLSX/PPTX/HTML/сканы, Domain Profiles, Translation Memory, проверки чисел и терминов, Human Review, API, изоляция данных клиентов, локальные модели | [`FUTURE_PROFESSIONAL_TRANSLATION.md`](FUTURE_PROFESSIONAL_TRANSLATION.md) | Концепция принята 16.12.2026 |
| 3 | China Knowledge Library | Цифровая библиотека лицензированной китайской профессиональной и нехудожественной литературы на RU/EN: 10 тематических направлений, двуязычный ридер, AI-ассистент со ссылками на источник, институциональный доступ | [`FUTURE_CHINA_KNOWLEDGE_LIBRARY.md`](FUTURE_CHINA_KNOWLEDGE_LIBRARY.md) | Концепция принята 16.12.2026 |
| 4 | China Business Intelligence | Аналитическая платформа на китайских первоисточниках: компании, финансы, отрасли, технологии, регулирование, торговля; факты отдельно от прогнозов, версии данных, лицензии источников | [`FUTURE_CHINA_BUSINESS_INTELLIGENCE.md`](FUTURE_CHINA_BUSINESS_INTELLIGENCE.md) | Концепция принята 16.12.2026 |
| 5 | Visual Publishing Factory | Перевод и локализация манги, манхвы, маньхуа, webtoons, ранобэ, иллюстрированных книг и графических романов; Visual Translation Factory из 15 компонентов; раздельные права на каждое издание | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), разделы 1–5 | Концепция принята 16.12.2026 |
| 6 | Qivara Color Edition | Колоризация чёрно-белой манги без изменения рисунка: Visual Identity Lock, Character и Location Visual Memory, Color Palette Registry, Visual Lab, визуальный QA, переключение ч/б и цвета в ридере, отдельные права | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 6 | Концепция принята 16.12.2026 |
| 7 | Japanese and Korean Content Expansion | Направления JA → RU/EN и KO → RU/EN для текста и комиксов: ранобэ, корейские веб-новеллы, манга, манхва, webtoons. В Knowledge Engine заложена расширяемость под японские и корейские имена | [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 1 (форматы и языки) | Только направление |

## Коммерциализация

Зафиксированы два направления, описанные в [`FUTURE_VISUAL_PUBLISHING.md`](FUTURE_VISUAL_PUBLISHING.md), раздел 7:

1. **B2C** — собственное цифровое издательство лицензированной азиатской литературы и комиксов.
2. **B2B** — услуги автоматизированного перевода, локализации, колоризации и подготовки цифровых изданий для правообладателей.

## Общие принципы для коммерческих направлений

- Максимальное переиспользование компонентов Qivara и AI Studio: Translation Core, AI Router, Cost Ledger, бюджеты и kill switch, Job Engine, Glossary, Knowledge Engine, Rights, Edition.
- Каждый коммерческий продукт независим: свои клиенты, договоры, данные и права доступа. Общая технологическая база не означает общих данных; данные клиентов изолированы.

## Порядок открытия

Порядок не утверждён. Решение принимает владелец после завершения текущей программы или раньше, отдельным решением. Обновлять этот документ при каждом новом направлении или изменении статуса.
