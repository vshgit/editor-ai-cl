# монтаж-AI

Веб-сервис автомонтажа видео для блогеров, которые снимают себя на телефон: загрузил сырой ролик — получил смонтированный, готовый к публикации.

Опции включаются независимо:
- вырезать дубли и паузы;
- субтитры (вшитые в MP4 или отдельным файлом .srt);
- цветокоррекция;
- видеомемы из библиотеки, которую ведёт администратор.

## Статус
Пройдены C0–C3: документация, замеры, сквозной веб-каркас (вход и демо-доступ, загрузка с докачкой, очередь, статусы, баланс, скачивание). Обработка пока — только «подготовка», остальные этапы — заглушки; следующий шаг — конвейер (C4). План и состояние — [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Документация
| Файл | О чём |
|---|---|
| [`docs/SPEC.md`](docs/SPEC.md) | продукт: что делаем, требования к исходнику, статусы, интерфейс, сценарии проверки |
| [`docs/DESIGN.md`](docs/DESIGN.md) | интерфейс: токены, компоненты, экраны и состояния; макеты — `docs/design/screens/` |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | как устроен сервис: приём файла, обработка, очередь, хранение, сервер |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | журнал решений и открытые вопросы |
| [`docs/ECONOMICS.md`](docs/ECONOMICS.md) | мощности, тарифы, себестоимость ролика |
| [`docs/TESTING.md`](docs/TESTING.md) | сценарии, тестовые ролики, правила проверки |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | сервер, команды, замеры, деплой |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | чек-пойнты C0–C7 и индекс всех задач |

## Стек
Python 3.12 + FastAPI, Postgres 16 (в том числе очередь задач), ffmpeg, tusd v2 (загрузка с докачкой), nginx, docker compose на одном сервере. Распознавание речи — GigaAM-v3 локально. Подробнее — `docs/ARCHITECTURE.md`.

## Запуск
Нужны Linux-сервер с Docker (compose v2), домен, указывающий на сервер, и открытые порты 80 и 443.
```bash
git clone <репозиторий> editor-ai-cl && cd editor-ai-cl
cp .env.example .env            # PUBLIC_HOST и POSTGRES_PASSWORD — обязательно
./deploy/init-data.sh           # папки данных в /data
docker compose up -d --build    # postgres, app, worker, tusd, nginx, certbot
```
Затем — сертификат Let's Encrypt и аккаунт владельца: [`docs/RUNBOOK.md`](docs/RUNBOOK.md), раздел «Развёртывание». Сайт: `https://<PUBLIC_HOST>`; без своего аккаунта — кнопка «Получить демо-доступ».

Автотесты: `docker compose --profile test run --rm tests`. Переменные окружения — [`.env.example`](.env.example).

## Как ведётся разработка
Работа разбита на роли, которые общаются через файлы репозитория:

| Роль | Что делает |
|---|---|
| Владелец продукта | принимает решения, утверждает задачи и их закрытие, готовит тестовые ролики и мемы |
| Архитектор | ведёт спецификацию и журнал решений, ставит задачи в `docs/tasks/` |
| Дизайнер | ведёт интерфейс (`docs/DESIGN.md`) |
| Разработчик (ИИ-агент Claude Code) | реализует задачу, запускает тестировщика, отчитывается, закрывает задачу — правила в [`CLAUDE.md`](CLAUDE.md) |
| Тестировщик (субагент `qa`) | проверяет задачу по критериям и сценариям — [`.claude/agents/qa.md`](.claude/agents/qa.md) |

Цикл задачи: постановка (`docs/tasks/TASK-NN-name/TASK.md`, строка `todo` в `docs/ROADMAP.md`) → реализация → проверка `qa` → отчёт владельцу → закрытие (итог в ROADMAP, решения в DECISIONS, папка задачи в `docs/archive/tasks/`).

## Структура
```
README.md, CLAUDE.md, AGENTS.md, .env.example
docker-compose.yml, Dockerfile   сервисы и образ app/worker
deploy/                          nginx (HTTPS), подготовка папок данных
app/                             код сервиса: web.py (сайт, API, хуки tusd), worker.py (очередь),
                                 pipeline.py (этапы), jobs.py, ledger.py, accounts.py, media.py,
                                 templates/, static/, migrations/, tests/
tests/e2e/                       сквозные проверки через сайт: API, браузер (десктоп и телефон)
bench/                           скрипты и результаты замеров (C1)
.claude/agents/qa.md             субагент-тестировщик
docs/                            документация, задачи, архив задач
```
