"""TASK-03, section 6: USER-bge-m3 vs Qwen3-Embedding-0.6B on the owner's meme library.

Run inside the worker image (sentence-transformers, models in /data/models/embed):
  docker compose exec -T worker python3 - < bench/memes_embed.py > bench/results/memes-embed-run1.json

positives  one hand-written blogger phrase per (non-narrow) meme, worded differently from
           its when_to_use (no copy of the example quote)
negatives  neutral narration, where no meme fits (mostly from the s03 story)
Metrics: top-1 / top-3 hit rate on positives; separation: best threshold on the top-1
similarity (share of positives above it, share of negatives below it); load and encode time.
"""
import json
import resource
import time
from pathlib import Path

from sentence_transformers import SentenceTransformer

LIB = json.loads(Path("/data/memes/manifest.json").read_text(encoding="utf-8"))
POS = {
    "udivlenie-01": "А теперь внимание: этот крошечный чип стоит как квартира в Москве",
    "mikhalkov-vy-che-gonite-01": "Мне написали, что я должен делать рекламу за спасибо. Вы серьёзно?",
    "ryba-che-za-01": "Обновил приложение, а кнопка оплаты теперь спрятана в настройках шрифта",
    "chego-01": "И тут менеджер говорит, что это я неправильно держал телефон",
    "yakubovich-avtomobil-01": "И победитель нашего розыгрыша получает новенький ноутбук",
    "this-is-fine-01": "Сервер упал, клиенты пишут гневные письма, а я спокойно пью кофе",
    "komp-v-musorku-01": "Пятый раз переустанавливаю драйвер и снова синий экран, достало",
    "rock-eyebrow-01": "Курс обещает сделать из вас миллионера за две недели",
    "chto-ty-nesesh-01": "Один эксперт утверждает, что вакцины делают из людей роботов",
    "durka-edet-01": "Подписчик предложил отапливать квартиру видеокартами, серьёзно",
    "risitas-01": "Они реально думали, что никто не заметит фотошоп на обложке, ахаха",
    "poshutil-ili-net-01": "Кто не поставит лайк, тому сегодня ночью приснюсь. Ну, шучу, конечно",
    "strashno-01": "Я посмотрел, сколько стоит ремонт двигателя, и мне поплохело",
    "drugaya-istoriya-01": "Как я потом отсуживал деньги у застройщика — расскажу как-нибудь потом",
    "muzhik-obyasnyaet-01": "Давайте разберёмся, как устроен этот механизм внутри",
    "confused-travolta-01": "Обещали бонус за регистрацию, я зарегистрировался — и ничего нет",
    "joker-clap-01": "Сократили половину сотрудников и назвали это оптимизацией. Молодцы",
    "vot-vot-vot-01": "В комментариях правильно заметили: всё упирается в доставку",
    "dicaprio-pointing-01": "Люди, которые покупают абонемент в зал и не ходят — это я",
    "net-kachaet-golovoy-01": "Покупать айфон в рассрочку на три года? Нет уж",
    "vsem-nasrat-01": "Кто-то обиделся, что я не тот шрифт выбрал. Да никому это не важно",
    "lebowski-ladno-01": "Возврат мне так и не оформили. Ну и ладно, переживу",
    "tom-hardy-dance-01": "Наконец-то канал набрал сто тысяч подписчиков!",
}
NEG = [
    "первый вариант монтажа, который собрал сам Кубрик, длился четыре часа",
    "всю не попавшую в финальный монтаж плёнку режиссёр приказал уничтожить",
    "в сцене лечения Алекса сажают в кресло и фиксируют голову",
    "съёмки проходили в Лондоне в начале семидесятых",
    "сегодня я расскажу о пяти фактах про этот фильм",
    "второй факт касается музыки к фильму",
    "добавьте две ложки муки и перемешайте",
    "дальше поворачиваем направо и идём к реке",
    "камера снимает в разрешении четыре ка",
    "подписывайтесь на канал, впереди ещё много роликов",
    "этот сорт кофе выращивают в Эфиопии",
    "актёр позже признавался, что вспоминает эти съёмки с улыбкой",
]
MODELS = {
    "USER-bge-m3": {},
    "Qwen3-Embedding-0.6B": {"prompt": "Instruct: Find a meme clip that fits as a reaction right "
                                       "after this phrase of a video\nQuery: "},
}


def meme_text(m):
    return (f"Когда: {m['when_to_use']}. Эмоция: {m['emotion']}. {m['description']}. "
            f"{m['title']}. {', '.join(m.get('tags') or [])}")


def main():
    out = {"library": len(LIB), "positives": len(POS), "negatives": len(NEG), "models": {}}
    for name, kw in MODELS.items():
        t0 = time.perf_counter()
        m = SentenceTransformer(f"/data/models/embed/{name}", device="cpu", local_files_only=True)
        load_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        lib = m.encode([meme_text(x) for x in LIB], normalize_embeddings=True)
        lib_s = time.perf_counter() - t1
        qs = list(POS.values()) + NEG
        t2 = time.perf_counter()
        q = m.encode(qs, normalize_embeddings=True, **kw)
        q_s = time.perf_counter() - t2
        sims = q @ lib.T
        ids = [x["id"] for x in LIB]
        top1 = top3 = 0
        pos_best, neg_best, misses = [], [], []
        for i, (mid, text) in enumerate(POS.items()):
            order = sims[i].argsort()[::-1]
            ranked = [ids[j] for j in order]
            top1 += ranked[0] == mid
            top3 += mid in ranked[:3]
            pos_best.append(float(sims[i][ids.index(mid)]))
            if ranked[0] != mid:
                misses.append({"query": text, "want": mid, "got": ranked[:3]})
        for i in range(len(POS), len(qs)):
            neg_best.append(float(sims[i].max()))
        best = None
        for th in sorted(set(round(x, 3) for x in pos_best + neg_best)):
            tp = sum(x >= th for x in pos_best) / len(pos_best)
            tn = sum(x < th for x in neg_best) / len(neg_best)
            if best is None or tp + tn > best["tp"] + best["tn"]:
                best = {"threshold": th, "tp": round(tp, 3), "tn": round(tn, 3)}
        out["models"][name] = {
            "top1": round(top1 / len(POS), 3), "top3": round(top3 / len(POS), 3),
            "pos_sim_median": round(sorted(pos_best)[len(pos_best) // 2], 3),
            "neg_sim_max": round(max(neg_best), 3), "neg_sim_median": round(sorted(neg_best)[len(neg_best) // 2], 3),
            "best_threshold": best, "load_s": round(load_s, 1),
            "encode_library_s": round(lib_s, 2), "encode_queries_s": round(q_s, 2),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
            "misses": misses,
        }
        del m
    print(json.dumps(out, ensure_ascii=False, indent=1))


main()
