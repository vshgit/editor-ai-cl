# Runbook

Сервер, команды, данные.

## Сервер разработки и проверки
| Параметр | Значение |
|---|---|
| Имя | `dev-vm` |
| Конфигурация | PS Cloud F2: 4 ядра / 30 ГБ RAM / локальный диск 220 ГБ, Ubuntu 24.04 LTS |
| Доступ | SSH по ключу (алиас хоста — в локальном `~/.ssh/config` владельца, адрес в репозиторий не пишем) |
| Установлено | Docker, Claude Code |
| Репозиторий | `~/editor-ai-cl` (ключ развёртывания только для этого репозитория) |
| Данные | `/data/samples` — тестовые ролики; `/data/memes` — библиотека мемов (с C5) |

## Git
```bash
cd ~/editor-ai-cl
git pull --rebase          # перед началом задачи и перед push
git push origin main       # разработчик — только после «закрываем» владельца
```
Коммиты — Conventional Commits, заголовок ≤ 72 символов, по-английски. Автор — нейтральный ник.

## Развёртывание
Всё работает в docker compose на одном сервере; данные — на диске сервера в `/data`.

### Первый запуск
```bash
cd ~/editor-ai-cl
cp .env.example .env          # первый раз; дальше .env правится руками, в git не попадает
#   PUBLIC_HOST=<домен>        DNS-запись домена должна указывать на сервер
#   POSTGRES_PASSWORD=<длинный случайный>   например: openssl rand -base64 24
#   GEMINI_API_KEY=<ключ>       для ИИ-судьи; пусто — дубли по правилам, мемы не ставятся
./deploy/init-data.sh         # /data/{uploads,jobs,postgres,letsencrypt,certbot-www,models,memes,samples}, uid 1000
./deploy/fetch-models.sh      # модели (раздел «Модели» ниже), ~2,3 ГБ, один раз на сервер
docker compose up -d --build  # db, app, worker, tusd, nginx, certbot
docker compose ps             # app — healthy, остальные — Up
```
Пока сертификата нет, nginx работает с временным самоподписанным (браузер предупредит) — этого хватает, чтобы Let's Encrypt проверил домен.

### Сертификат (Let's Encrypt, без почты)
Порты 80 и 443 должны быть открыты.
```bash
H=$(grep ^PUBLIC_HOST= .env | cut -d= -f2)
docker compose run --rm --entrypoint certbot certbot certonly --webroot -w /var/www/certbot \
  -d "$H" --register-unsafely-without-email --agree-tos --non-interactive
docker compose restart nginx  # подхватить сертификат сразу (иначе — в течение 6 ч)
curl -sI "https://$H/login" | head -1   # HTTP/2 200, без -k
```
Продление — автоматически: контейнер `certbot` вызывает `certbot renew` дважды в сутки, nginx перечитывает сертификат каждые 6 ч. Проверить: `docker compose run --rm --entrypoint certbot certbot renew --dry-run --no-random-sleep-on-renew --webroot -w /var/www/certbot` (без флага certbot сам ждёт случайные ~5 мин). Сертификаты лежат в `/data/letsencrypt`.

### Аккаунты
Роль в v1 одна — блогер. Демо-аккаунты создаёт кнопка на экране входа. Аккаунт владельца — командой (пароль спрашивается дважды и не показывается):
```bash
docker compose exec app python3 -m app.cli create-user <логин>
docker compose exec app python3 -m app.cli set-password <логин>              # сменить пароль
docker compose exec app python3 -m app.cli reset-balance <логин>             # снова 3000 с
docker compose exec app python3 -m app.cli reset-balance <логин> --seconds 600
```
Сброс баланса — операция «Корректировка» в истории, старые операции не удаляются.

### Обновление
```bash
cd ~/editor-ai-cl && git pull --rebase
docker compose up -d --build   # миграции базы применяются при старте app и worker
```
Ролик, который обрабатывался в момент перезапуска, продолжается с последнего готового этапа: свой контейнер воркер подхватывает сразу, чужой — через 90 с. Загрузка в браузере докачивается с места остановки.

### Модели (один раз на сервер)
Только официальные источники; контрольные суммы — рядом с моделями.
```bash
./deploy/fetch-models.sh
#  GigaAM-v3 (v3_rnnt, v3_e2e_rnnt + токенизатор, vad) официальным загрузчиком (проверяет MD5) в образе worker
#    -> /data/models/gigaam, затем SHA-256 по bench/results/asr-models.json (TASK-01)
#  эмбеддинги мемов USER-bge-m3: Hugging Face deepvk/USER-bge-m3, ревизия 0cc6cfe48e260fb0474c753087a69369e88709ae
#    -> /data/models/embed/USER-bge-m3 (+ REVISION, SHA256SUMS); уже скачанные не качаются заново
```
Запускать от пользователя с uid 1000 (ему `init-data.sh` отдаёт `models/`); если администратор — другой пользователь, скрипт качает эмбеддинги через `sudo -u '#1000'`, и тогда клон должен лежать вне домашней папки администратора (на Ubuntu 24.04 она закрыта, 750). Проверено с чистого клона 28.11.2026 (TASK-06): ≈ 5 мин, суммы совпали с моделями рабочего сервера.

### Конвейер без сайта
```bash
docker compose exec worker python3 -m app.cli process /data/samples/<файл>.mp4 --out /data/jobs/cli-<имя> \
  [--no-dupes] [--no-subs] [--no-color] [--no-memes] [--no-llm] [--redo subs,render]
```
Если в папке уже есть `stages.json`, готовые этапы не выполняются повторно (как у воркера); `--redo <этап>` выполняет заново этот этап и все после него — например, пересобрать субтитры и рендер без нового запроса к LLM.
В папке: `result-subs.mp4`, `result.mp4`, `result.srt`, `stages.json` (план монтажа и итоги этапов), `summary.json` (время по этапам). Проверка склеек, синхрона и метаданных: `docker compose exec -T worker python3 - /data/jobs/cli-<имя> < bench/splice_check.py` — плюс фрагменты ±1,5 с вокруг каждой склейки в `splices/` для прослушивания.

### Только монтажная разметка (дубли), без рендера
Для подбора промпта и проверки повторяемости: нужны `asr_verbatim.json` и `asr_clean.json` от команды `process`.
```bash
docker compose run --rm -T -v "$PWD/app:/srv/app:ro" -v "$PWD/bench:/srv/bench:ro" worker \
  python3 bench/takes_eval.py /data/jobs/<папка> --src /data/samples/<файл>.mp4 --tag run1   # 1 запрос к LLM
... --diff run1 run2        # чем отличается оставленное в двух прогонах
... --src ... --replay run1 --tag run1x   # пересобрать разметку из сохранённого ответа, без запроса
```
Печатает оставленное и вырезанное со временем в исходнике и в результате, группы дублей и исправления имён; разметка — `<папка>/takes-<tag>.json`.

### Логи и состояние
```bash
docker compose logs -f app worker        # запросы, этапы роликов, ошибки
docker compose logs --since 1h tusd nginx
docker compose exec db psql -U montage -d montage -c \
  "select status, count(*) from jobs group by 1"          # очередь и итоги
docker compose exec db psql -U montage -d montage -c \
  "select id, title, status, stage, attempts, error from jobs order by created_at desc limit 10"
```
Файлы: исходники — `/data/uploads` (удаляются после подготовки), рабочие копии и результаты — `/data/jobs/<id>/` (удаляются через `RESULT_TTL_DAYS`), незавершённые загрузки удаляются через 24 ч.

### Настройки (`.env`)
| Переменная | По умолчанию | Что это |
|---|---|---|
| `PUBLIC_HOST` | — | домен сайта (обязательно) |
| `POSTGRES_PASSWORD` | — | пароль базы (обязательно) |
| `WORKERS` / `WORKER_THREADS` | 2 / 2 | процессов-воркеров и потоков ffmpeg на каждый (F2: 2 × 2, TASK-01) |
| `JOB_MAX_ATTEMPTS` | 3 | попыток до «Не получилось» и возврата секунд |
| `STUB_STAGE_DELAY_SEC` | 0 | задержка заглушек этапов, чтобы видеть статусы (например, 3) |
| `UPLOAD_MAX_BYTES` / `UPLOAD_MAX_SECONDS` | 3 ГБ / 900 | лимиты исходника |
| `RESULT_TTL_DAYS` | 7 | срок хранения результатов |
| `SIGNUP_BONUS_SECONDS` | 3000 | секунд на новом аккаунте |
| `DEMO_SIGNUPS_PER_HOUR_PER_IP` / `DEMO_ACCOUNTS_MAX` | 50 / 300 | лимиты демо-доступа |
| `GEMINI_API_KEY` | — | ключ Gemini API; пусто — дубли по правилам, мемы не ставятся |
| `LLM_MODEL` / `LLM_SEED` | `gemini-3.8-flash` / 42 | модель и seed (с `temperature 0`) |
| `LLM_TIMEOUT_SEC` / `LLM_TIMEOUT_TAKES_SEC` | 60 / 180 | таймаут запроса (мемы) и запроса монтажной разметки (дубли: ответ растёт с длиной ролика, ≈ 155 токенов/с); после таймаута — один повтор, потом правила |
| `MEME_MIN_CONFIDENCE` / `MEME_WHOLE_LIBRARY_MAX` / `MEME_MIN_SIMILARITY` | 0,5 / 50 / 0,38 | мемы: вероятность судьи, с которой мем вставляется (больше — меньше мемов); до скольких мемов в библиотеке судья видит весь текст и всю библиотеку; похожесть кандидата (только для библиотеки > 50). Проверить на сохранённых планах без рендера: `bench/memes_replay.py` |
| `LLM_THINKING` / `LLM_THINKING_TAKES` | `low` / как `LLM_THINKING` | «размышления» модели; `medium` для разметки не укладывается в 60 с даже на 5-минутном ролике (TASK-04) |
После правки `.env`: `docker compose up -d` (контейнеры пересоздаются с новыми значениями).

### Ошибки загрузки
Каждый шаг загрузки пишется в лог `app` с id загрузки и временем: `pre-create ok / rejected` (с причиной), `post-finish`, `checked`, `post-terminate`, `discarded`; ошибки, которые увидел браузер (повторы, отказы), — строкой `upload=<id> client ... event=retry|error status=... message=...`.
```bash
docker compose logs --since 2h app | grep "upload="            # все загрузки за 2 часа
docker compose logs app | grep "upload=<id>"                   # одна загрузка: от создания до проверки
docker compose logs tusd | grep "<id>"                         # то же со стороны tusd (части, байты)
docker compose exec db psql -U montage -d montage -c \
  "select id, owner_id, filename, status, created_at, finished_at from uploads order by created_at desc limit 10"
```
Логи пропадают при пересоздании контейнеров — если ошибка повторится, сразу запишите время.

### Проверка
```bash
docker compose --profile test run --rm tests     # автотесты на отдельной базе <db>_test
# сквозной путь через nginx (нужен python с httpx):
python3 tests/e2e/flow.py https://$H /data/samples/<короткий ролик>.mp4
# в браузере (нужен playwright + chromium): весь путь и состояния из макетов, скриншоты
python3 tests/e2e/browser.py https://$H /data/samples/<ролик>.mp4 /tmp/shots [--mobile]
python3 tests/e2e/states.py https://$H /tmp/shots --media <папка с clip.avi, long16min.mp4, badcodec.mp4, short.mp4> [--mobile]
```
Для `localhost` с самоподписанным сертификатом добавьте `--insecure`.

## Нагрузка и пакеты на просмотр (C6, TASK-05)
```bash
# 20 демо-аккаунтов загружают одновременно (смесь файлов по кругу), все опции; опционально — перезапуск
# всего сервера, когда N роликов готовы и есть ролики в работе. Нужен python с httpx; итог — summary.json
python3 tests/load/load20.py https://$H /data/jobs/load-<метка> /data/samples/task05/s0{4..9}.mp4 --n 20 --restart-after-done 6
# ложная «другая вкладка» (медленная сеть, несколько вкладок; нужен playwright + chromium)
python3 tests/e2e/other_tab.py https://$H <файл ≥ 100 МБ> /tmp/shots [--mbps 4]
# пакет владельцу по ролику с сайта: план, мемы со временем, склейки (splices/), исправления субтитров,
# цвет до/после (signalstats), технические проверки (check.json) -> /data/jobs/review-<метка>/<id>/review.md
docker compose run --rm -T -e PYTHONPATH=/srv -v "$PWD/bench:/srv/bench:ro" worker \
  python3 bench/review_pack.py <job_id> <id ролика> /data/samples/<исходник>.mp4 /data/jobs/review-<метка>/<id>
# ~10-минутная склейка для замера времени (не для оценки монтажа)
bench/make_splice10.sh /data/samples/task05/splice10b.mp4 <исходник> [<исходник> ...]
```
Во время нагрузки не перезапускайте `db` вместе с воркером без нужды: ролики посреди этапа теряют попытку (`ECONOMICS.md`, раздел 7). Обновление кода воркера — `docker compose up -d --build worker`.

## Тестовые данные

### Ролики
Положить на сервер (с компьютера владельца), предварительно сняв метаданные (геометки, модель телефона, дата):
```bash
ffmpeg -i in.mov -map_metadata -1 -c copy out.mov
scp out.mov dev-vm:/data/samples/
```
Описание роликов — таблица в `docs/TESTING.md`.

### Библиотека мемов (с C4)
```
/data/memes/
  manifest.json
  clips/<id>.mp4
```
`manifest.json` — массив записей:
```json
{
  "id": "facepalm-01",
  "file": "clips/facepalm-01.mp4",
  "title": "Фейспалм",
  "description": "человек закрывает лицо рукой",
  "emotion": "разочарование, неловкость",
  "when_to_use": "после фразы о собственной ошибке или очевидной глупости",
  "duration_sec": 2.4,
  "has_audio": true,
  "tags": ["ошибка", "неловко"],
  "source": "свой клип / открытая лицензия + ссылка"
}
```
Клипы: MP4 H.264, до 1080p, **1,5–5 с**, ориентация любая (вертикальный мем — на весь кадр, горизонтальный или квадратный — «наклейкой» поверх стоп-кадра). Только свои клипы или клипы под открытой лицензией: `source` — откуда и на каких условиях.

Импорт и обновление (проверяет JSON, файлы и длительность; мемы, которых нет в манифесте, отключаются):
```bash
docker compose exec worker python3 -m app.cli import-memes          # из /data/memes
```

## Замеры
Скрипты — `bench/`, подробная инструкция и переменные окружения — [`bench/README.md`](../bench/README.md). Результаты — `bench/results/` (CSV/JSON в git), тяжёлые файлы — `/data/bench/` на сервере, выводы — `docs/ECONOMICS.md`.

```bash
cd ~/editor-ai-cl/bench
./run_all.sh                          # первый раз: установка (venv, GigaAM, модели ~1,3 ГБ) + все замеры
SKIP_SETUP=1 TAG=run3 ./run_all.sh    # перезапуск без установки; ~50 мин на F2, результаты с меткой run3
GEMINI_CHECK=1 SKIP_SETUP=1 TAG=run3 ./run_all.sh   # + 2 платных запроса к Gemini (ключ из .env)
python3 capacity.py --tag run3        # пересчёт мощности F2 из результатов
```
- Во время замеров на сервере не должно идти других тяжёлых задач: ядра ограничиваются `taskset`, а не изоляцией.
- Синтетический ролик HDR10 собирается из 4K-ролика один раз (~8 мин): если `/data/samples/synthetic/` пуст, задайте `SYN_SOURCE=<путь к 4K 60 HEVC>`.
- Где лежит на сервере: `/data/bench/venv` (Python), `/data/bench/src/GigaAM` (официальный репозиторий, коммит зафиксирован в `bench/setup.sh`), `/data/bench/models` (чекпойнты и ONNX), `/data/bench/work` (рабочие копии, WAV, транскрипты, результаты рендера, `sample_ids.json` — соответствие id и файлов), `bench/results/asr-cuts/` (вырезки для прослушивания, не в git).
- Уборка: `/data/bench/work` можно удалить целиком — он пересоздаётся прогоном (≈ 3 ГБ).
