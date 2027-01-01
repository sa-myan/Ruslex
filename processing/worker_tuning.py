"""Compare real Astra calls on the same synthetic learner tasks, without production files."""

import json
import math
import statistics
import time

from . import corpus_senses as corpus, opencode_runtime, provider
from .parallel import process_batches

MODEL = "openai/gpt-6.3-astra"
# Both sweeps run the same tasks in opposite order for every candidate.
ORDER = (1, 2, 3, 3, 2, 1)
WIDE_ORDER = (1, 2, 3, 4, 5, 6, 6, 5, 4, 3, 2, 1)
HIGH_ORDER = (7, 8, 9, 10, 11, 12, 12, 11, 10, 9, 8, 7)
REBUILD_ALLOWANCE_MIB = 256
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


EXTRA_CASES = (
    (
        "слушать",
        "VERB",
        "Мне нравится слушать музыку.",
        "Дети учатся слушать друг друга.",
        "to listen to",
        "Будем слушать радио.",
        "We will listen to the radio.",
    ),
    (
        "мощность",
        "NOUN",
        "Двигатель развивает большую мощность.",
        "Мы измерили мощность дозы.",
        "power output",
        "Инженер проверил мощность насоса.",
        "The engineer checked the power output of the pump.",
    ),
    (
        "объект",
        "NOUN",
        "На экране виден яркий объект.",
        "Охрана закрыла доступ на объект.",
        "object",
        "Вдали появился тёмный объект.",
        "A dark object appeared in the distance.",
    ),
)


def tasks(wide=False):
    cases = CASES + EXTRA_CASES if wide else CASES
    for lemma, pos, first, second, meaning, ru, en in cases:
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
        with provider.request_slot():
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


def plan(wide, baseline_six):
    if baseline_six is not None:
        if wide or not math.isfinite(baseline_six) or baseline_six <= 0:
            raise ValueError("Invalid six-worker baseline")
        return HIGH_ORDER, 36
    return (WIDE_ORDER, 12) if wide else (ORDER, 6)


def recommend(rows, *, wide=False, baseline_six=None):
    order, per_round = plan(wide, baseline_six)
    high = baseline_six is not None
    total = 2 * per_round
    measured = {}
    rates = {}
    reasons = {}
    if [(r["round"], r["workers"]) for r in rows] != [
        (i // (len(order) // 2) + 1, w) for i, w in enumerate(order)
    ]:
        raise ValueError("Incomplete worker comparison")
    for workers in sorted(set(order)):
        trials = [r for r in rows if r["workers"] == workers]
        valid = sum(r["valid"] for r in trials)
        if any(
            r.get("count", 6) != per_round
            or not 0 <= r["valid"] <= per_round
            or not math.isfinite(r["wall_s"])
            or r["wall_s"] <= 0
            for r in trials
        ):
            raise ValueError("Invalid worker trial")
        measured[workers] = 60 * valid / sum(r["wall_s"] for r in trials)
        if valid * 12 < 11 * total:
            reasons[workers] = f"only {valid}/{total} valid"
        elif high and any(
            r.get(key) is None
            for key in ("peak_mib", "swap_growth_mib", "cpu_pct")
            for r in trials
        ):
            reasons[workers] = "missing resource counters"
        elif all((r.get("cpu_pct") or 0) >= 95 for r in trials):
            reasons[workers] = "CPU at least 95% in both rounds"
        elif any(
            (r.get("peak_mib") or 0) >= 1024 or (r.get("swap_growth_mib") or 0) >= 16
            for r in trials
        ):
            reasons[workers] = "memory pressure"
        elif high and any(
            r["peak_mib"] + REBUILD_ALLOWANCE_MIB >= 1024 for r in trials
        ):
            reasons[workers] = "limited memory headroom for the dictionary"
        else:
            rates[workers] = measured[workers]
    # The historical six-worker result is a fallback, never a measured trial here.
    candidates = dict(rates)
    if high and rates:
        candidates[6] = baseline_six
    # Avoid extra concurrency when a small difference could be timing noise.
    pick = min(
        (w for w, rate in candidates.items() if rate >= 0.9 * max(candidates.values())),
        default=None,
    )
    return dict(
        mode="recommendation",
        model=MODEL,
        workers=pick,
        fastest=max(measured, key=measured.get) if any(measured.values()) else None,
        measured_per_min={k: round(v, 2) for k, v in measured.items()},
        valid_per_min={k: round(v, 2) for k, v in rates.items()},
        excluded=reasons,
        cpu_checked=all(r.get("cpu_pct") is not None for r in rows),
        baseline=6 if high else 3,
        baseline_rate=baseline_six if high else round(measured[3], 2),
        rebuild_allowance_mib=REBUILD_ALLOWANCE_MIB if high else 0,
        relative_to_three=(
            {w: round(rate / measured[3], 3) for w, rate in measured.items()}
            if not high and measured[3] > 0
            else {}
        ),
        memory_checked=all(
            r.get("peak_mib") is not None and r.get("swap_growth_mib") is not None
            for r in rows
        ),
    )


def run(env, sessions, memory, *, wide=False, baseline_six=None):
    order, per_round = plan(wide, baseline_six)
    jobs = list(tasks(wide or baseline_six is not None))
    jobs *= per_round // len(jobs)
    rows = []
    print(
        f"Testing Astra · warmup and {len(order)*len(jobs)} measured requests · consumes quota",
        flush=True,
    )
    with opencode_runtime.runtime("server", env=env, observe=sessions.check):
        # Use a separate warmup prompt so all measured cases start on equal terms.
        result = provider._opencode_once(
            'Return only this JSON object: {"ready":true}', MODEL, "opencode", 90
        )
        if result != {"ready": True}:
            raise ValueError("Invalid warmup")
        for index, workers in enumerate(order):
            trial = index // (len(order) // 2) + 1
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
            if len(samples) != len(jobs) or len(sessions.seen) != 1 + len(jobs) * (
                index + 1
            ):
                raise ValueError("Incomplete worker trial")
            times = sorted(t for _, t in samples)
            row = dict(
                mode="tune",
                model=MODEL,
                round=trial,
                workers=workers,
                count=len(samples),
                valid=sum(v for v, _ in samples),
                median_s=round(statistics.median(times), 3),
                p95_s=round(times[math.ceil(0.95 * len(times)) - 1], 3),
                slowest_s=round(times[-1], 3),
                wall_s=round(wall, 4),
                **usage,
            )
            rows.append(row)
            print(json.dumps(row), flush=True)
    return recommend(rows, wide=wide, baseline_six=baseline_six)
