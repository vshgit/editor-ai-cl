# монтаж-AI

Веб-сервис автомонтажа видео для блогеров, которые снимают себя на телефон: загрузил сырой ролик — получил смонтированный, готовый к публикации.

Опции включаются независимо:
- вырезать дубли и паузы;
- субтитры (вшитые в MP4 или отдельным файлом .srt);
- цветокоррекция;
- видеомемы из библиотеки, которую ведёт администратор.

## Статус
**v1 готова** (чек-пойнты C0–C7): загрузка с докачкой, очередь, баланс секунд, распознавание речи, дубли и паузы с ИИ-судьёй, субтитры, цветокор, мемы, рендер одним проходом; проверено на роликах владельца, под нагрузкой 20 одновременных роликов и с перезапуском сервера. План, итоги задач и что дальше — [`docs/ROADMAP.md`](docs/ROADMAP.md), «На будущее» — [`docs/DECISIONS.md`](docs/DECISIONS.md).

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
Нужны Linux-сервер (проверено на Ubuntu 24.04, 4 ядра / 30 ГБ RAM) с Docker Engine и плагином compose v2, `git`, `curl`, `python3`, `openssl`, `sudo`; домен, указывающий на сервер; открытые порты 80 и 443; ~10 ГБ на диске под образы и модели.
```bash
git clone <репозиторий> editor-ai-cl && cd editor-ai-cl
cp .env.example .env            # обязательно: PUBLIC_HOST (домен), POSTGRES_PASSWORD (openssl rand -base64 24);
                                # GEMINI_API_KEY — для ИИ-судьи (пусто — дубли по правилам, мемы не ставятся)
./deploy/init-data.sh           # папки данных в /data (или DATA_DIR из .env)
./deploy/fetch-models.sh        # модели GigaAM и эмбеддингов из официальных источников с проверкой сумм, ~2,3 ГБ
docker compose up -d --build    # postgres, app, worker, tusd, nginx, certbot; app — healthy
```
Дальше (команды — [`docs/RUNBOOK.md`](docs/RUNBOOK.md), раздел «Развёртывание»):
1. Сертификат Let's Encrypt — одна команда `certbot certonly`, затем `docker compose restart nginx`. До этого сайт открывается с временным самоподписанным сертификатом.
2. Аккаунт владельца: `docker compose exec app python3 -m app.cli create-user <логин>`.
3. Мемы: клипы и `manifest.json` — в `/data/memes`, затем `docker compose exec worker python3 -m app.cli import-memes`.

Сайт: `https://<PUBLIC_HOST>`; без своего аккаунта — кнопка «Получить демо-доступ». Автотесты: `docker compose --profile test run --rm tests`. Переменные окружения — [`.env.example`](.env.example).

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
deploy/                          nginx (HTTPS), подготовка папок данных, загрузка моделей
app/                             код сервиса: web.py (сайт, API, хуки tusd), worker.py (очередь),
                                 pipeline.py (этапы), jobs.py, ledger.py, accounts.py, media.py,
                                 templates/, static/, migrations/, tests/
tests/e2e/                       сквозные проверки через сайт: API, браузер (десктоп и телефон)
bench/                           скрипты и результаты замеров (C1)
.claude/agents/qa.md             субагент-тестировщик
docs/                            документация, задачи, архив задач
```
