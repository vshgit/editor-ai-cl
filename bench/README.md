# bench — замеры TASK-01

Скрипты замеров подготовки, распознавания речи (GigaAM-v3), рендера и сетевого доступа к LLM.
Выводы — в `docs/ECONOMICS.md` (раздел 8), решения — в `docs/DECISIONS.md` и архиве задачи `docs/archive/tasks/TASK-01-benchmarks/TASK.md`.

## Запуск одной командой
```bash
cd ~/editor-ai-cl/bench
./run_all.sh                         # первый раз: setup.sh + все замеры
SKIP_SETUP=1 TAG=run2 ./run_all.sh   # повтор без установки, результаты с меткой run2
```
Длительность полного прогона на F2 (4 ядра) — около 50 минут. Каждый файл результата получает метку прогона (`-run1`, `-run2`, …): следующий прогон с другой `TAG` ничего не перезаписывает. Исключение — `asr-models.json` (контрольные суммы моделей, от прогона не зависят).

`GEMINI_CHECK=1` добавляет 2 платных запроса к Gemini (`llm_gemini.py`, ключ из `.env`).

### На другой машине
Нужны:
- Ubuntu 24.04 или другой Linux с Python ≥ 3.10 и модулем `venv`;
- `ffmpeg` / `ffprobe` со `zscale` и `libass` (в Ubuntu 24.04 — пакет `ffmpeg` 6.1);
- GNU time по пути `/usr/bin/time` (пакет `time`) и `taskset` (пакет `util-linux`);
- `git`, `curl`, шрифт DejaVu Sans (субтитры рендера);
- 4 ядра (сценарии на 2 ядрах закреплены `taskset -c 0-1` и `2-3`), ~4 ГБ RAM, ~10 ГБ диска под venv, модели и промежуточные файлы;
- интернет до `github.com`, `download.pytorch.org`, `pypi.org` и CDN моделей GigaAM.

`setup.sh` ставит недостающие `ffmpeg`, `time`, `util-linux` и `python3.12-venv` через `apt` (нужен `sudo`).

| Переменная | По умолчанию | Что это |
|---|---|---|
| `SAMPLES_DIR` | `/data/samples` | тестовые ролики; синтетика — в `synthetic/` |
| `BENCH_ROOT` | `/data/bench` | корень для venv, исходников GigaAM, моделей и промежуточных файлов; три переменные ниже по умолчанию берутся от него |
| `BENCH_WORK_DIR` | `$BENCH_ROOT/work` | тяжёлые промежуточные файлы (видео, WAV, транскрипты) |
| `GIGAAM_MODELS_DIR` | `$BENCH_ROOT/models` | чекпойнты и ONNX |
| `BENCH_PYTHON` | `$BENCH_ROOT/venv/bin/python` | python с torch и gigaam |
| `GIGAAM_ONNX_DIR` | `$GIGAAM_MODELS_DIR/onnx` | каталог ONNX-моделей для `asr.py --runtime onnx` |
| `TAG` | `run1` | метка прогона в именах файлов результатов |
| `SYN_SOURCE` | — | ролик 4K 60 HEVC SDR, из которого собирается синтетика HDR10, если её ещё нет |

Ролики получают нейтральные id: `s01…` — файлы владельца по алфавиту, `syn01…` — синтетика.
Соответствие id и имён файлов пишется только на сервер: `$BENCH_WORK_DIR/sample_ids.json`.

## Что делает каждый шаг
| Скрипт | Что меряет | Результат |
|---|---|---|
| `gen_synthetic.sh` | собирает самый тяжёлый случай подготовки: 4K 60 HEVC Main10, HDR10 (PQ, BT.2020), ~45 Мбит/с, таймкоды кадров исходника (плавающая частота) | `$SAMPLES_DIR/synthetic/` |
| `inventory.py` | `ffprobe` каждого ролика: длительность, размер с учётом поворота, кодек, CFR/VFR, HDR, битрейт, личные метаданные | `results/inventory-<tag>.csv` |
| `prepare.py` | рабочая копия по правилу `ARCHITECTURE.md`: remux или одно перекодирование + WAV 16 кГц моно тем же запуском ffmpeg; время, CPU, пиковая RAM, размеры; SSIM | `results/prepare-<tag>.csv`, `prepare-<tag>-2cpu.csv`, `prepare-quality-<tag>.csv` |
| `asr.py` | 10 минут аудио (склейка s03+s01+s02+s03), экспорт ONNX, скорость `v3_rnnt` на 4 и 2 потоках: torch fp32, torch int8, ONNX fp32 | `results/asr-<tag>.csv`, `asr-models.json` |
| `timestamps.py` | таймкоды слов `v3_rnnt` и `v3_e2e_rnnt`: оценка ошибки границ по энергии сигнала, 10 вырезок для прослушивания, примеры дословности | `results/asr-timestamps-<tag>.json`; вырезки — `results/asr-cuts/` (только на сервере, в git не попадают) |
| `render.py` | план монтажа: 30 склеек, 6 мин результата из 10 мин, ASS-субтитры, `eq`, 3 наложения по 2 с со звуком; один проход с двумя выходами против двух проходов; 1 воркер × 4 ядра против 2 воркеров × 2 ядра одновременно | `results/render-<tag>.csv`, `render-summary-<tag>.json` |
| `llm_net.py` | Gemini API и Groq API без ключей: DNS, TCP, TLS, HTTP-код и текст ошибки, задержки | `results/llm-network-<tag>.json` |
| `llm_gemini.py` | Gemini API с ключом из `.env`: список моделей, 2 коротких запроса со structured output, задержка, токены. Только при `GEMINI_CHECK=1`; ключ уходит только в заголовке и не пишется в результат | `results/llm-gemini-<tag>.json` |
| `capacity.py` | мощность одного F2 и CPU на типичный ролик — только из файлов `results/` этого прогона + допущения в начале скрипта; цифры для `docs/ECONOMICS.md` | `results/capacity-<tag>.json` |

Ограничение ядер — `taskset`; время и пиковая RAM — `/usr/bin/time`. «Ядро·с» = user + sys.

## Версии и контрольные суммы
- GigaAM: `github.com/salute-developers/GigaAM`, коммит `e9bbf2e773eedd217c6f0d3b89b9728c41332b7d` (27.11.2026).
  Чекпойнты качает официальный загрузчик (`gigaam.load_model`) с CDN разработчика, указанного в коде репозитория,
  и сверяет MD5 со своей таблицей. Те же модели опубликованы на `huggingface.co/ai-sage/GigaAM-v3` (ветки
  `ctc`, `rnnt`, `e2e_ctc`, `e2e_rnnt`) — только в формате `pytorch_model.bin`, готового ONNX там нет.
- SHA-256 чекпойнтов, токенизатора и экспортированных ONNX-файлов — `results/asr-models.json`.
- Python-пакеты закреплены в `setup.sh`: torch 2.15.0 (+cpu), torchaudio 2.11.1 (+cpu), onnxruntime 1.23.2, onnx 1.19.1, numpy 2.5.5; остальные зависимости GigaAM — по его `pyproject.toml` на зафиксированном коммите.
- ffmpeg 6.1.1 из Ubuntu 24.04: `zscale` есть, `libvmaf` нет.

Безопасность загрузки: `.ckpt` — формат PyTorch на pickle, при загрузке может исполнить код. Поэтому чекпойнты
берутся только официальным загрузчиком с проверкой MD5 и SHA-256 из этого файла. ONNX (`asr.py export`) при
загрузке код не исполняет, но официальный ONNX-путь для длинного аудио не отдаёт таймкоды слов (см. TASK.md).

## Замеры TASK-03 (в `run_all.sh` не входят)
| Скрипт | Что меряет | Результат |
|---|---|---|
| `single_pass.py` | «рабочая копия + рендер» против «один проход из исходника» на s01, syn01 и первых 61 с s03: время, CPU, RAM, синхрон в конце, SSIM; `--cpus 0-1` — условия воркера | `results/single-pass-<tag>.csv` |
| `memes_embed.py` | USER-bge-m3 против Qwen3-Embedding-0.6B на библиотеке `/data/memes`: 23 проверочные фразы и 12 нейтральных, top-1 / top-3, порог, время; запуск внутри образа воркера: `docker compose exec -T worker python3 - < bench/memes_embed.py` | `results/memes-embed-<tag>.json` |
| `splice_check.py` | результат `process`: склейки на итоговой шкале, громкость на стыке, фрагменты для прослушивания, синхрон, `.srt`, метаданные; запуск: `docker compose exec -T worker python3 - /data/jobs/<папка> < bench/splice_check.py` | `results/splices-<имя>.json` |

Модели эмбеддингов: Hugging Face `deepvk/USER-bge-m3` @ `0cc6cfe48e260fb0474c753087a69369e88709ae` (выбрана, `model.safetensors` SHA-256 `e6aa9c8e51a60ff383186a2f28f658305ba4ad23d2fa24296607885458ef2733`) и `Qwen/Qwen3-Embedding-0.6B` @ `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3` (для сравнения); только safetensors и конфиги, без исполняемого кода; `deploy/fetch-embed.sh`, полный список сумм — `/data/models/embed/<модель>/SHA256SUMS`.

## Вспомогательные замеры (в `run_all.sh` не входят)
Сделаны в TASK-01 один раз, результаты — `results/asr-ctc.csv`, `asr-onnx-int8.csv`, `asr-torch-int8.csv` (в колонке `tag` — `ctc`, `onnx-int8`, `torch-int8`). Повторить:

```bash
cd ~/editor-ai-cl/bench
PY=/data/bench/venv/bin/python

# v3_ctc в PyTorch fp32, 4 и 2 потока -> results/asr-<tag>.csv
$PY asr.py bench --model v3_ctc --runtimes torch --tag run3-ctc

# PyTorch int8 (динамическое квантование Linear энкодера; входит и в run_all.sh)
$PY asr.py bench --model v3_rnnt --runtimes torch-int8 --tag run3-torch-int8

# ONNX int8: квантовать только MatMul (ConvInteger в onnxruntime на CPU не реализован),
# остальные файлы модели скопировать как есть
$PY asr.py export          # если ещё нет $GIGAAM_MODELS_DIR/onnx
$PY - <<'PY'
import shutil
from pathlib import Path
from onnxruntime.quantization import QuantType, quantize_dynamic
src, dst = Path("/data/bench/models/onnx"), Path("/data/bench/models/onnx-int8")
dst.mkdir(exist_ok=True)
for f in list(src.glob("v3_rnnt*")) + list(src.glob("vad*")):
    if f.name == "v3_rnnt_encoder.onnx":
        quantize_dynamic(str(f), str(dst / f.name), weight_type=QuantType.QInt8,
                         op_types_to_quantize=["MatMul"])
    else:
        shutil.copy(f, dst / f.name)
PY
GIGAAM_ONNX_DIR=/data/bench/models/onnx-int8 $PY asr.py bench --model v3_rnnt --runtimes onnx --tag run3-onnx-int8
```
Квантованные модели — производные от официальных ONNX (их SHA-256 — в `asr-models.json`); для v1 они не используются (решение — `docs/DECISIONS.md`), поэтому их контрольные суммы не фиксируются.

Декод телефонного HEVC без кодирования (узкое место подготовки):
```bash
ffmpeg -hide_banner -t 30 -i "$(python3 -c 'import json;print(json.load(open("/data/bench/work/sample_ids.json"))["s01"])')" -an -f null -
```
