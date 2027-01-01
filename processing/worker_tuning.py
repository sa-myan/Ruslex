"""Compare real Astra calls on the same synthetic learner tasks, without production files."""

import json
import statistics
import time

from . import corpus_senses as corpus, opencode_runtime, provider
from .parallel import process_batches

MODEL = "openai/gpt-6.3-astra"
# One warmup, then six requests at each concurrency in both directions.
ORDER = (1, 2, 3, 3, 2, 1)
CASES = (
    (
        "надо",
        "PRED",
        "Мне надо проверить чертёж.",
        "Нам надо два билета.",
        "need to",
        "Ему надо позвонить врачу.",
        "He needs to call the doctor.",
    ),
    (
        "реактор",
        "NOUN",
        "Инженеры проверили реактор.",
        "Этот реактор работает на быстрых нейтронах.",
        "reactor",
        "Новый реактор уже работает.",
        "The new reactor is already running.",
    ),
    (
        "идти",
        "VERB",
        "Мы решили идти пешком.",
        "Дождь продолжал идти до утра.",
        "to walk",
        "Лучше идти через парк.",
        "It is better to walk through the park.",
    ),
)


def tasks():
    for lemma, pos, first, second, meaning, ru, en in CASES:
        data = dict(
            lemma=lemma,
            pos=pos,
            entry_type="word",
            established=[],
            passages=[dict(raw=text, surface=lemma) for text in (first, second)],
        )
        yield corpus.DRAFT, data
        sense = dict(
            meaning=meaning,
            description="",
            patterns=[],
            passage=0,
            quote=first,
            tags=dict(grammatical=[], semantic=[], usage=[]),
            examples=[dict(russian=ru, english=en)],
        )
        proposal = corpus.validate(
            dict(
                senses=[sense],
                confidence="high",
                reason="Supported by the first passage.",
            ),
            data,
        )
        yield corpus.VERIFY, dict(data, proposal=proposal)


def call(task):
    instructions, data = task
    start = time.monotonic()
    prompt = instructions + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    try:
        answer = provider._opencode_once(prompt, MODEL, "opencode", 300)
    except provider.ModelResponseError:
        valid = False
    else:
        try:
            if instructions == corpus.DRAFT:
                valid = bool(corpus.validate(answer, data)["senses"])
            else:
                # A well-formed rejection is also a successful verification.
                corpus.verify(answer, data)
                valid = True
        except (ValueError, TypeError, AttributeError, KeyError):
            valid = False
    return valid, time.monotonic() - start


def recommend(rows):
    rates = {}
    reasons = {}
    if [(r["round"], r["workers"]) for r in rows] != [
        (i // 3 + 1, w) for i, w in enumerate(ORDER)
    ]:
        raise ValueError("Incomplete worker comparison")
    for workers in (1, 2, 3):
        trials = [r for r in rows if r["workers"] == workers]
        valid = sum(r["valid"] for r in trials)
        if valid < 11:
            reasons[workers] = f"only {valid}/12 valid"
        elif any(
            (r.get("peak_mib") or 0) >= 1024 or (r.get("swap_growth_mib") or 0) >= 16
            for r in trials
        ):
            reasons[workers] = "memory pressure"
        else:
            rates[workers] = 60 * valid / sum(r["wall_s"] for r in trials)
    # Avoid extra concurrency when a small difference could be timing noise.
    pick = min(
        (w for w, rate in rates.items() if rate >= 0.9 * max(rates.values())),
        default=None,
    )
    return dict(
        mode="recommendation",
        model=MODEL,
        workers=pick,
        valid_per_min={k: round(v, 2) for k, v in rates.items()},
        excluded=reasons,
        memory_checked=all(
            r.get("peak_mib") is not None and r.get("swap_growth_mib") is not None
            for r in rows
        ),
    )


def run(env, sessions, memory):
    jobs = list(tasks())
    rows = []
    print(
        "Testing Astra · warmup and 36 measured requests · consumes quota", flush=True
    )
    with opencode_runtime.runtime("server", env=env, observe=sessions.check):
        # Use a separate warmup prompt so all measured cases start on equal terms.
        result = provider._opencode_once(
            'Return only this JSON object: {"ready":true}', MODEL, "opencode", 90
        )
        if result != {"ready": True}:
            raise ValueError("Invalid warmup")
        for index, workers in enumerate(ORDER):
            trial = index // 3 + 1
            print(f"Testing {workers} worker(s) · round {trial}/2", flush=True)
            samples = []
            with memory() as usage:
                start = time.monotonic()
                process_batches(
                    jobs if trial == 1 else jobs[::-1],
                    workers=workers,
                    produce=call,
                    save=lambda _, value: samples.append(value),
                )
                wall = time.monotonic() - start
            if len(samples) != 6 or len(sessions.seen) != 1 + 6 * (index + 1):
                raise ValueError("Incomplete worker trial")
            row = dict(
                mode="tune",
                model=MODEL,
                round=trial,
                workers=workers,
                valid=sum(v for v, _ in samples),
                median_s=round(statistics.median(t for _, t in samples), 3),
                wall_s=round(wall, 4),
                **usage,
            )
            rows.append(row)
            print(json.dumps(row), flush=True)
    return recommend(rows)
