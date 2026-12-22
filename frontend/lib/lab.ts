export const usd = (x: any) => (x === null || x === undefined ? "—" : `$${Number(x).toFixed(Number(x) < 0.1 ? 4 : 2)}`);
export const KIND_RU: Record<string, string> = {
  general_llm: "GENERAL_LLM", machine_translation: "MACHINE_TRANSLATION",
  mt_llm_edit: "MT + LLM Editor", llm_llm_edit: "GENERAL_LLM + LLM Editor",
};
export const CRIT_RU: Record<string, string> = {
  accuracy: "Точность смысла", literary: "Литературное качество", completeness: "Полнота", style: "Стиль автора",
  terminology: "Терминология и имена", cultural: "Культурный контекст", dialogue: "Диалоги", grammar: "Грамматика",
};
// findings that mark a segment in the side-by-side view
export const FINDING_RU: Record<string, string> = {
  missing_block: "пропуск", empty_text: "пусто", chinese_remnant: "не переведено", too_short: "слишком коротко",
  too_long: "добавленное содержание?", name_mismatch: "Identity Lock", term_missing: "термин", repetition: "повтор",
  duplicate_of_previous: "дубль", commentary: "комментарий", dialogue_marker_lost: "диалог", truncated: "обрезано",
  call_limit: "лимит попыток", context_overflow: "контекст",
};
