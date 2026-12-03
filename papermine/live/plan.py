"""Reading plan: split the ordered corpus into glm batches (deterministic by seed).

Measured in the prototype (round2/routing_prototype.md §5b): batches made only
of likely-relevant papers make glm stricter (13 papers lost, mean score
2.35 → 2.00). So each batch mixes papers:

* **mixed**: ``head_fraction`` of the batch from the head of the reading order
  (best keyword candidates first), the rest drawn at random from all papers not
  yet planned;
* **random**: every ``random_every``-th abstract batch is fully random; glm's
  hit rate on these estimates how many relevant papers the unread tail holds
  (Progress.random_read / random_relevant). With ``head_fraction == 0`` every
  abstract batch is random;
* **head**: a batch made only from the head (``head_fraction == 1``);
* **title**: title-only papers (no abstract in the corpus), ``title_batch_size``
  per batch, mixed the same way, interleaved with the abstract batches in
  proportion so both queues finish together.

Papers inside a batch are shuffled so the head papers do not form one dense
block at the top of the prompt. Every paper is in exactly one batch. Batch
numbers ``no`` start at 1 in reading order; the first ``quick_batches`` batches
are the quick search.

``wave`` labels where the batch sits in the reading order (not its relevance):
``"priority"`` while the head pointer is in the first 10 % of its queue,
``"related"`` up to 40 %, ``"rest"`` after that.
"""

from __future__ import annotations

import random
from typing import TypedDict

WAVES = (("priority", 0.10), ("related", 0.40), ("rest", 1.01))


class Batch(TypedDict):
    no: int
    kind: str          # "mixed" | "head" | "random" | "title"
    wave: str          # "priority" | "related" | "rest"
    paper_ids: list[str]


def _wave(position: float) -> str:
    for name, upto in WAVES:
        if position < upto:
            return name
    return WAVES[-1][0]


def _chunks(ordered: list[str], *, size: int, head_fraction: float, random_every: int,
            rng: random.Random, title: bool) -> list[tuple[str, str, list[str]]]:
    """(kind, wave, ids) batches over one queue.

    Random picks walk a seeded permutation of the queue and skip papers already
    planned: taking the next unplanned papers of a fixed random permutation is
    a uniform sample without replacement from the remaining pool.
    """
    n = len(ordered)
    if n == 0:
        return []
    perm = list(ordered)
    rng.shuffle(perm)
    n_head = min(size, max(0, round(size * head_fraction)))
    planned: set[str] = set()
    h = r = 0
    out: list[tuple[str, str, list[str]]] = []
    j = 0
    while len(planned) < n:
        j += 1
        full_random = (not title) and random_every > 0 and j % random_every == 0
        # without head picks the planned share is the reading position
        wave = _wave((h if n_head else len(planned)) / n)
        batch: list[str] = []
        took_head = took_random = 0
        while not full_random and len(batch) < n_head and h < n:
            pid = ordered[h]
            h += 1
            if pid not in planned:
                planned.add(pid)
                batch.append(pid)
                took_head += 1
        while len(batch) < size and r < n:
            pid = perm[r]
            r += 1
            if pid not in planned:
                planned.add(pid)
                batch.append(pid)
                took_random += 1
        rng.shuffle(batch)
        if title:
            kind = "title"
        elif full_random or took_head == 0:
            kind = "random"    # a uniform sample of the unread pool: counts for coverage
        elif took_random == 0:
            kind = "head"
        else:
            kind = "mixed"
        out.append((kind, wave, batch))
    return out


def make_plan(abstract_ids: list[str], title_ids: list[str], *, batch_size: int,
              title_batch_size: int, head_fraction: float, random_every: int,
              seed: int) -> list[Batch]:
    """Deterministic plan over the two reading queues of ``order.build_order``.

    Title batches are interleaved in proportion: after the a-th of A abstract
    batches, ``round(a * T / A)`` of the T title batches have been placed.
    """
    if batch_size < 1 or title_batch_size < 1:
        raise ValueError("batch sizes must be >= 1")
    if not 0.0 <= head_fraction <= 1.0:
        raise ValueError("head_fraction must be within [0, 1]")
    abstract_ids = list(dict.fromkeys(abstract_ids))
    in_abs = set(abstract_ids)
    title_ids = [p for p in dict.fromkeys(title_ids) if p not in in_abs]
    abs_b = _chunks(abstract_ids, size=batch_size, head_fraction=head_fraction,
                    random_every=random_every, rng=random.Random(seed), title=False)
    tit_b = _chunks(title_ids, size=title_batch_size, head_fraction=head_fraction,
                    random_every=0, rng=random.Random(f"{seed}:title"), title=True)
    a_total, t_total = len(abs_b), len(tit_b)
    merged: list[tuple[str, str, list[str]]] = []
    t = 0
    for a, b in enumerate(abs_b, start=1):
        merged.append(b)
        due = (a * t_total * 2 + a_total) // (2 * a_total)  # round(a*T/A), half up, exact ints
        while t < min(due, t_total):
            merged.append(tit_b[t])
            t += 1
    merged.extend(tit_b[t:])
    return [Batch(no=i, kind=k, wave=w, paper_ids=ids)
            for i, (k, w, ids) in enumerate(merged, start=1)]


def summary(batches: list[Batch], *, quick_batches: int, head_fraction: float,
            seed: int) -> dict:
    """The ``plan`` event payload (docs §6)."""
    return {
        "total_batches": len(batches),
        "total_papers": sum(len(b["paper_ids"]) for b in batches),
        "quick_batches": min(quick_batches, len(batches)),
        "title_batches": sum(1 for b in batches if b["kind"] == "title"),
        "random_batches": sum(1 for b in batches if b["kind"] == "random"),
        "head_fraction": head_fraction,
        "seed": seed,
    }
