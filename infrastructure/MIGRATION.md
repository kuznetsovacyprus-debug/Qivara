# Перенос пакета в отдельный репозиторий и на Contabo

Сейчас пакет временно лежит в репозитории Qivara: каталог `infrastructure/`, ветка
`claude/eloquent-babbage-moklp7`. Каталог `infrastructure/` уже устроен как корень будущего репозитория.

## Шаг 1. Отдельный приватный репозиторий на GitHub (после решения Q1)

Вариант А — создаёт владелец в веб-интерфейсе GitHub (private, без README).
Вариант Б — по явному разрешению владельца Claude создаёт приватный репозиторий через GitHub API.

Перенос содержимого с сохранением истории каталога (на машине с доступом к обоим репозиториям):

```bash
git clone --branch claude/eloquent-babbage-moklp7 https://github.com/<owner>/Qivara qivara-tmp
cd qivara-tmp
git subtree split --prefix=infrastructure -b infra-export
git push https://github.com/<owner>/<infra-repo> infra-export:main
```

После проверки нового репозитория каталог `infrastructure/` из ветки Qivara удаляется отдельным коммитом;
в `main` Qivara он не попадает.

## Шаг 2. Размещение на сервере (серверная сессия, пользователь `dev`, без sudo)

Только чтение и запись в разрешённые места; существующие документы не перезаписываются.

```bash
# 1. Проверить, что уже есть и какие права
ls -la /opt/infrastructure/ /opt/infrastructure/planning/ 2>&1
test -e /opt/infrastructure/planning/ai-studio && echo "EXISTS — не перезаписывать"
test -w /opt/infrastructure/planning && echo "writable by dev" || echo "NOT writable by dev"

# 2a. Если ai-studio не существует и каталог доступен dev на запись:
git clone https://github.com/<owner>/<infra-repo> /opt/infrastructure/planning/ai-studio-repo   # или копирование только planning/ai-studio
# 2b. Если ai-studio уже существует: класть рядом с версией в имени
#     /opt/infrastructure/planning/ai-studio-v1.1/   и показать владельцу diff
# 2c. Если нет прав на запись: безопасный путь в домашнем каталоге dev
#     ~/infrastructure/   и передать владельцу решение о переносе через ops
```

Ни один вариант не использует sudo, не меняет права и владельцев существующих каталогов, не трогает snapshot.

## Шаг 3. Сверка

После размещения — сравнить с документацией Phase 1 в `/opt/infrastructure/` и дополнить
`planning/ai-studio/RECONCILIATION.md` §2 (I0).
