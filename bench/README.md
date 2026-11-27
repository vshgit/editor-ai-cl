# bench — замеры TASK-01

Скрипты замеров подготовки, распознавания речи (GigaAM-v3), рендера и сетевого доступа к LLM.
Выводы — в `docs/ECONOMICS.md` (раздел 8), решения — в `docs/tasks/TASK-01-benchmarks/TASK.md`.

## Запуск одной командой
```bash
cd ~/editor-ai-cl/bench
./run_all.sh                         # первый раз: setup.sh + все замеры
SKIP_SETUP=1 TAG=run2 ./run_all.sh   # повтор без установки, результаты с меткой run2
```
Длительность полного прогона на F2 (4 ядра) — около 50 минут.

### На другой машине
Нужны Ubuntu 24.04 (или любой Linux с Python ≥ 3.10), `ffmpeg` со `zscale` и `libass`, доступ в интернет
к `github.com`, `download.pytorch.org`, `pypi.org` и CDN моделей GigaAM.

| Переменная | По умолчанию | Что это |
|---|---|---|
| `SAMPLES_DIR` | `/data/samples` | тестовые ролики; синтетика — в `synthetic/` |
| `BENCH_ROOT` | `/data/bench` | venv, исходники GigaAM, модели (для `setup.sh`) |
| `BENCH_WORK_DIR` | `/data/bench/work` | тяжёлые промежуточные файлы (видео, WAV, транскрипты) |
| `GIGAAM_MODELS_DIR` | `/data/bench/models` | чекпойнты и ONNX |
| `BENCH_PYTHON` | `/data/bench/venv/bin/python` | python с torch и gigaam |
| `SYN_SOURCE` | — | ролик 4K 60 HEVC SDR, из которого собирается синтетика HDR10, если её ещё нет |

Ролики получают нейтральные id: `s01…` — файлы владельца по алфавиту, `syn01…` — синтетика.
Соответствие id и имён файлов пишется только на сервер: `$BENCH_WORK_DIR/sample_ids.json`.

## Что делает каждый шаг
| Скрипт | Что меряет | Результат |
|---|---|---|
| `gen_synthetic.sh` | собирает самый тяжёлый случай подготовки: 4K 60 HEVC Main10, HDR10 (PQ, BT.2020), ~45 Мбит/с, таймкоды кадров исходника (плавающая частота) | `$SAMPLES_DIR/synthetic/` |
| `inventory.py` | `ffprobe` каждого ролика: длительность, размер с учётом поворота, кодек, CFR/VFR, HDR, битрейт, личные метаданные | `results/inventory.csv` |
| `prepare.py` | рабочая копия по правилу `ARCHITECTURE.md`: remux или одно перекодирование + WAV 16 кГц моно тем же запуском ffmpeg; время, CPU, пиковая RAM, размеры; SSIM | `results/prepare-*.csv`, `prepare-quality.csv` |
| `asr.py` | 10 минут аудио (склейка s03+s01+s02+s03), экспорт ONNX, скорость `v3_rnnt` на 4 и 2 потоках: torch fp32, torch int8, ONNX fp32 | `results/asr-*.csv`, `asr-models.json` |
| `timestamps.py` | таймкоды слов `v3_rnnt` и `v3_e2e_rnnt`: оценка ошибки границ по энергии сигнала, 10 вырезок для прослушивания, примеры дословности | `results/asr-timestamps.json`; вырезки — `results/asr-cuts/` (только на сервере, в git не попадают) |
| `render.py` | план монтажа: 30 склеек, 6 мин результата из 10 мин, ASS-субтитры, `eq`, 3 наложения по 2 с со звуком; один проход с двумя выходами против двух проходов; 1 воркер × 4 ядра против 2 воркеров × 2 ядра одновременно | `results/render-*.csv`, `render-summary-*.json` |
| `llm_net.py` | Gemini API и Groq API без ключей: DNS, TCP, TLS, HTTP-код и текст ошибки, задержки | `results/llm-network.json` |

Ограничение ядер — `taskset`; время и пиковая RAM — `/usr/bin/time`. «Ядро·с» = user + sys.

## Версии и контрольные суммы
- GigaAM: `github.com/salute-developers/GigaAM`, коммит `e9bbf2e773eedd217c6f0d3b89b9728c41332b7d` (27.11.2026).
  Чекпойнты качает официальный загрузчик (`gigaam.load_model`) с CDN разработчика, указанного в коде репозитория,
  и сверяет MD5 со своей таблицей. Те же модели опубликованы на `huggingface.co/ai-sage/GigaAM-v3` (ветки
  `ctc`, `rnnt`, `e2e_ctc`, `e2e_rnnt`) — только в формате `pytorch_model.bin`, готового ONNX там нет.
- SHA-256 чекпойнтов, токенизатора и экспортированных ONNX-файлов — `results/asr-models.json`.
- Python-пакеты: torch 2.15.0+cpu, torchaudio 2.11.1+cpu, onnxruntime 1.23.2, onnx 1.19.1, numpy 2.5.5.
- ffmpeg 6.1.1 из Ubuntu 24.04: `zscale` есть, `libvmaf` нет.

Безопасность загрузки: `.ckpt` — формат PyTorch на pickle, при загрузке может исполнить код. Поэтому чекпойнты
берутся только официальным загрузчиком с проверкой MD5 и SHA-256 из этого файла. ONNX (`asr.py export`) при
загрузке код не исполняет, но официальный ONNX-путь для длинного аудио не отдаёт таймкоды слов (см. TASK.md).
