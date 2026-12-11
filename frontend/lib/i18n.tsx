"use client";
import { createContext, useContext, useEffect, useState } from "react";

type Dict = Record<string, string>;
const ru: Dict = {
  adaptations: "Экранизации: управление", drama_discovery: "Drama-Driven Novel Discovery",
  qd_catalog: "Qivara Drama: каталог", qd_providers: "Qivara Drama: поставщики", qd_tester: "Qivara Drama: тестер",
  qd_import: "Импорт списка (TXT / CSV / JSON)", qd_manual: "Добавить вручную", qd_run: "Запустить проверку",
  qd_catalog_note: "Записи объединяются только по точному названию (без учёта регистра и знаков) с тем же годом и страной или по TMDB ID. Похожие названия создают отдельные записи. Расхождения не перезаписываются, а помечаются на проверку.",
  qd_providers_note: "BLOCKED — поставщик пока недоступен: нет проверенной документации, ключа или разрешения. Ключи только на сервере, в ответах API не показываются. MOCK — тестовые данные, в живые отчёты не попадают.",
  qd_tester_note: "«unknown» значит «не определено», а не «нет». Реклама и мобильное воспроизведение отмечаются вручную. MOCK-результаты не участвуют в пропусках и в рекомендации приоритетов.",
  dashboard: "Панель", jobs: "Задачи", sources: "Источники", novels: "Библиотека", reports: "Отчёты парсера",
  ai: "AI-модели", costs: "Расходы и бюджеты", settings: "Настройки", logout: "Выйти", login: "Вход",
  email: "Email", password: "Пароль", totp: "Код MFA", submit: "Войти", save: "Сохранить", create: "Создать",
  status: "Статус", type: "Тип", attempts: "Попытки", error: "Ошибка", created: "Создано", actions: "Действия",
  pause: "Пауза", resume: "Продолжить", cancel: "Отменить", restart: "Перезапустить", refresh: "Обновить",
  add_novel: "Добавить новеллу по URL", add: "Добавить", title: "Название", author: "Автор", chapters: "Главы",
  rights: "Права", sync: "Синхронизировать", recheck: "Перепроверить все главы", monitoring: "Мониторинг",
  test: "Тест", activate: "Активировать", analyze: "Анализ структуры", adapters: "Адаптеры", health: "Здоровье",
  budgets: "Бюджеты", providers: "Провайдеры", models: "Модели", routes: "Маршруты задач", users: "Пользователи",
  api_keys: "API-ключи", audit: "Журнал действий", notifications: "Уведомления", revision: "Ревизия",
  mock_note: "Mock-провайдер: только для разработки и тестов, не настоящий AI.", resolve: "Закрыть",
  translate: "Перевести", retranslate: "Перевести заново", parallel_editor: "Параллельный редактор",
  save_edits: "Сохранить правки", findings: "Замечания проверки",
  translation_note: "Глава переводится, когда у неё есть текст, права на язык, анализ памяти и закреплённые имена. Каждый результат сохраняется как новая ревизия; правки проверяются так же, как машинный перевод. После редактуры глава ждёт QA (этап 5).",
  ai_lab: "AI-маршрутизация", benchmark_lab: "AI Benchmark Lab", check_availability: "Проверить доступность (бесплатно)",
  apply_profile: "Применить профиль", seed_catalog: "Загрузить каталог моделей", new_benchmark: "Новое сравнение",
  approve_run: "Подтвердить и запустить (платно)", estimate_cost: "Оценка стоимости",
  ai_lab_note: "Ключи хранятся только на сервере и нигде не показываются. Проверка доступности запрашивает у провайдеров список моделей и ничего не тратит. Цены взяты со страниц провайдеров; их можно изменить в разделе AI.",
  bench_note: "Сравнение создаётся с оценкой стоимости и не запускается, пока администратор его не подтвердит. Каждая модель получает те же промпты, что и в производстве.",
  memory: "Память сюжета", entities: "Сущности", facts: "Факты", review_queue: "На проверку", reader_view: "Что знает читатель",
  analyze_next: "Анализировать следующую главу", lock_name: "Закрепить имя", propose_name: "Предложить имя",
  memory_note: "Факты становятся видимыми переводчику и сайту только после одобрения и только начиная с главы, где они раскрыты. Скрытые факты (тайная личность) никогда не показываются раньше раскрытия. Закреплённое имя модель изменить не может.",
  discovery: "Поиск новелл", dramas: "Дорамы", score: "Оценка", coverage: "Покрытие данных",
  why_ranked: "Почему такая оценка", approve: "Одобрить", reject: "Отклонить", hold: "Отложить",
  export_csv: "Выгрузить CSV", import_csv: "Загрузить CSV", unknown: "нет данных", translations: "Переводы",
  add_translation: "Добавить наблюдение о переводе", upcoming: "Ближайшие премьеры", add_drama: "Добавить дораму",
  discovery_note: "Только метаданные: оценка считается по тем данным, которые есть; «нет данных» не равно нулю. Права — отдельный фильтр. Одобрение лишь добавляет новеллу в библиотеку: импорт и платный перевод запускаются только вами.",
  import_file: "Импорт авторизованного TXT/EPUB/JSON", imports: "Очередь импорта", mode: "Режим",
  dry_run: "Пробный запуск (только оглавление и оценка)", priority: "Приоритет", chapter_limit: "Лимит глав",
  estimate: "Оценка", start_import: "Запустить импорт", evidence_ref: "Ссылка на доказательство прав (договор, лицензия)",
  m_metadata_only: "Только метаданные", m_test_10: "Тест: 10 глав подряд", m_all: "Все разрешённые главы",
  m_monitoring: "Мониторинг новых глав", handoff: "Передача в Story Intelligence", events: "События",
  candidate: "кандидат", text_ingestion_allowed: "Разрешён сбор текста", validation: "Проверка",
  approve_text: "Текст верный", reject_text: "Текст неверный", approve_source: "Одобрить источник",
  self_healing: "Самовосстановление парсера", heal_now: "Починить парсер", rollback: "Откатить к предыдущей версии",
  heal_note: "При изменении вёрстки сайта парсер ставится на паузу, система собирает очищенные образцы страниц, предлагает исправленные правила (починка селекторов, эвристика, AI) и прогоняет регрессионные тесты. Новая версия включается автоматически только если это разрешено в настройках (adapter_auto_activate) и все проверки пройдены; иначе ждёт вашей проверки.",
  approve_source_note: "Подтверждение владельца: права есть, сбор метаданных и текста разрешён. robots.txt, лимиты и запрет обхода входа/оплаты/капчи остаются. Затем протестируйте и активируйте адаптер.",
  bulk_csv: "Массовый импорт из CSV (колонки url, mode, priority)",
  diagnostic: "Диагностическая задача", live_off: "Платные AI-вызовы отключены (QF_AI_LIVE_CALLS_ENABLED=false)",
};
const en: Dict = {
  adaptations: "Adaptation Management", drama_discovery: "Drama-Driven Novel Discovery",
  qd_catalog: "Qivara Drama: catalog", qd_providers: "Qivara Drama: providers", qd_tester: "Qivara Drama: tester",
  qd_import: "Import list (TXT / CSV / JSON)", qd_manual: "Add manually", qd_run: "Run check",
  qd_catalog_note: "Records merge only on an exact title (case/punctuation-insensitive) with the same year and country, or on TMDB ID. Similar titles stay separate. Conflicting values are never overwritten; they are flagged for review.",
  qd_providers_note: "BLOCKED: the provider is not usable yet (no verified docs, key or permission). Keys stay on the server and are never returned. MOCK: test fixtures, never part of live reports.",
  qd_tester_note: "'unknown' means not determined, never 'absent'. Ads and mobile playback are recorded manually. MOCK results are excluded from gaps and priority suggestions.",
  dashboard: "Dashboard", jobs: "Jobs", sources: "Sources", novels: "Library", reports: "Parser reports",
  ai: "AI models", costs: "Costs & budgets", settings: "Settings", logout: "Log out", login: "Sign in",
  email: "Email", password: "Password", totp: "MFA code", submit: "Sign in", save: "Save", create: "Create",
  status: "Status", type: "Type", attempts: "Attempts", error: "Error", created: "Created", actions: "Actions",
  pause: "Pause", resume: "Resume", cancel: "Cancel", restart: "Restart", refresh: "Refresh",
  add_novel: "Add novel by URL", add: "Add", title: "Title", author: "Author", chapters: "Chapters",
  rights: "Rights", sync: "Sync now", recheck: "Re-check all chapters", monitoring: "Monitoring",
  test: "Test", activate: "Activate", analyze: "Analyze structure", adapters: "Adapters", health: "Health",
  budgets: "Budgets", providers: "Providers", models: "Models", routes: "Task routes", users: "Users",
  api_keys: "API keys", audit: "Audit log", notifications: "Notifications", revision: "Revision",
  mock_note: "Mock provider: development and tests only, not real AI.", resolve: "Resolve",
  translate: "Translate", retranslate: "Translate again", parallel_editor: "Parallel editor",
  save_edits: "Save edits", findings: "Check findings",
  translation_note: "A chapter is translated once it has text, rights for the language, memory analysis and locked names. Every result is a new revision; manual edits are checked like machine output. After editing a chapter waits for QA (Phase 5).",
  ai_lab: "AI routing", benchmark_lab: "AI Benchmark Lab", check_availability: "Check availability (free)",
  apply_profile: "Apply profile", seed_catalog: "Load model catalog", new_benchmark: "New comparison",
  approve_run: "Approve and run (paid)", estimate_cost: "Cost estimate",
  ai_lab_note: "Keys stay on the server and are never shown. The availability check asks providers for their model lists and costs nothing. Prices come from provider pages and can be edited in AI.",
  bench_note: "A comparison is created with a cost estimate and does not run until an admin approves it. Every model gets the same prompts as production.",
  memory: "Story memory", entities: "Entities", facts: "Facts", review_queue: "Review queue", reader_view: "What the reader knows",
  analyze_next: "Analyze next chapter", lock_name: "Lock name", propose_name: "Propose name",
  memory_note: "Facts reach translators and the website only once approved, and only from the chapter that reveals them. Hidden facts (secret identity) never show before the reveal. A model cannot change a locked name.",
  discovery: "Discovery", dramas: "Dramas", score: "Score", coverage: "Evidence coverage",
  why_ranked: "Why ranked", approve: "Approve", reject: "Reject", hold: "Hold",
  export_csv: "Export CSV", import_csv: "Import CSV", unknown: "unknown", translations: "Translations",
  add_translation: "Add translation observation", upcoming: "Upcoming premieres", add_drama: "Add drama",
  discovery_note: "Metadata only: the score uses the evidence that exists; unknown is not zero. Rights are a separate gate. Approval only adds the novel to the library: imports and paid translation are started by you.",
  import_file: "Import authorized TXT/EPUB/JSON", imports: "Import queue", mode: "Mode",
  dry_run: "Dry run (TOC and estimate only)", priority: "Priority", chapter_limit: "Chapter limit",
  estimate: "Estimate", start_import: "Start import", evidence_ref: "Rights evidence reference (contract, licence)",
  m_metadata_only: "Metadata only", m_test_10: "Test: 10 consecutive chapters", m_all: "All authorized chapters",
  m_monitoring: "Monitor new chapters", handoff: "Story Intelligence handoff", events: "Events",
  candidate: "candidate", text_ingestion_allowed: "Text ingestion allowed", validation: "Validation",
  approve_text: "Text is correct", reject_text: "Text is wrong", approve_source: "Approve source",
  self_healing: "Parser self-healing", heal_now: "Repair parser", rollback: "Roll back to previous version",
  heal_note: "When a site's layout changes the parser is paused, sanitized page samples are captured, a revised rule set is proposed (selector repair, heuristic, AI) and regression-tested. It is activated automatically only if adapter_auto_activate is on and every check passes; otherwise it waits for your review.",
  approve_source_note: "Owner attestation: rights granted, metadata and text collection allowed. robots.txt, rate limits and the no-bypass rule stay. Then test and activate the adapter.",
  bulk_csv: "Bulk import from CSV (columns url, mode, priority)",
  diagnostic: "Diagnostic job", live_off: "Paid AI calls are disabled (QF_AI_LIVE_CALLS_ENABLED=false)",
};
const dicts = { ru, en };
type Lang = keyof typeof dicts;
const Ctx = createContext<{ lang: Lang; setLang: (l: Lang) => void; t: (k: string) => string }>({
  lang: "ru", setLang: () => {}, t: (k) => k,
});

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>("ru");
  useEffect(() => {
    const saved = localStorage.getItem("qf_lang") as Lang | null;
    if (saved && saved in dicts) setLangState(saved);
  }, []);
  const setLang = (l: Lang) => { localStorage.setItem("qf_lang", l); setLangState(l); };
  const t = (k: string) => dicts[lang][k] ?? dicts.en[k] ?? k;
  return <Ctx.Provider value={{ lang, setLang, t }}>{children}</Ctx.Provider>;
}
export const useT = () => useContext(Ctx);
