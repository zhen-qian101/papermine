"""live/plan.py invariants: every paper exactly once, head/random mix, fully random
batches every N, title batches interleaved in proportion, determinism by seed."""

from __future__ import annotations

import pytest

from papermine.live import plan

ABS = [f"a{i:04d}" for i in range(1000)]
TIT = [f"t{i:04d}" for i in range(250)]
KW = dict(batch_size=60, title_batch_size=120, head_fraction=0.5, random_every=10, seed=7)


def _plan(abs_ids=ABS, title_ids=TIT, **over):
    return plan.make_plan(abs_ids, title_ids, **{**KW, **over})


def test_every_paper_exactly_once_and_numbering():
    bs = _plan()
    seen = [p for b in bs for p in b["paper_ids"]]
    assert sorted(seen) == sorted(ABS + TIT) and len(seen) == len(set(seen))
    assert [b["no"] for b in bs] == list(range(1, len(bs) + 1))
    assert all(set(b) == {"no", "kind", "wave", "paper_ids"} for b in bs)


def test_batch_sizes_and_kinds():
    bs = _plan()
    abs_b = [b for b in bs if b["kind"] != "title"]
    tit_b = [b for b in bs if b["kind"] == "title"]
    assert len(abs_b) == 17 and len(tit_b) == 3          # ceil(1000/60), ceil(250/120)
    assert all(len(b["paper_ids"]) == 60 for b in abs_b[:-1])
    assert all(len(b["paper_ids"]) == 120 for b in tit_b[:-1])
    assert all(p.startswith("t") for b in tit_b for p in b["paper_ids"])
    assert all(p.startswith("a") for b in abs_b for p in b["paper_ids"])
    # every 10th ABSTRACT batch is fully random
    assert [i for i, b in enumerate(abs_b, start=1) if b["kind"] == "random"] == [10]
    assert {b["kind"] for b in abs_b} <= {"mixed", "random", "head"}


def test_mixed_batches_take_the_head_in_order():
    bs = _plan(title_ids=[])
    b1 = bs[0]
    assert b1["kind"] == "mixed"
    assert set(ABS[:30]) <= set(b1["paper_ids"])          # head_fraction 0.5 of 60
    assert set(ABS[30:60]) <= set(bs[1]["paper_ids"]) | set(b1["paper_ids"])
    assert b1["paper_ids"][:30] != ABS[:30]               # shuffled inside the batch
    assert b1["wave"] == "priority" and bs[-1]["wave"] in ("related", "rest")


def test_quick_prefix_covers_the_best_candidates():
    bs = _plan(title_ids=[])
    quick = [p for b in bs[:12] for p in b["paper_ids"]]
    head = [b for b in bs[:12] if b["kind"] != "random"]
    assert set(ABS[: 30 * len(head)]) <= set(quick)


def test_title_batches_interleaved_in_proportion():
    bs = _plan(abs_ids=ABS[:600], title_ids=TIT[:240])   # 10 abstract, 2 title batches
    kinds = [b["kind"] == "title" for b in bs]
    assert sum(kinds) == 2
    pos = [i for i, k in enumerate(kinds) if k]
    assert pos == [3, 9]                                   # after abstract batches 3 and 8
    assert not kinds[-1] or len(bs) == 2


def test_deterministic_by_seed():
    assert _plan() == _plan()
    assert _plan(seed=8) != _plan()


@pytest.mark.parametrize("hf,kind", [(1.0, "head"), (0.0, "random")])
def test_head_fraction_extremes(hf, kind):
    bs = _plan(title_ids=[], head_fraction=hf, random_every=0)
    assert {b["kind"] for b in bs[:-1]} == {kind}
    if hf == 1.0:
        assert [p for b in bs for p in b["paper_ids"]] != ABS   # shuffled inside batches
        assert set(bs[0]["paper_ids"]) == set(ABS[:60])


def test_edge_cases():
    assert plan.make_plan([], [], **KW) == []
    only_titles = plan.make_plan([], TIT, **KW)
    assert {b["kind"] for b in only_titles} == {"title"}
    dup = plan.make_plan(["x", "x", "y"], ["y", "z"], **KW)
    assert sorted(p for b in dup for p in b["paper_ids"]) == ["x", "y", "z"]
    with pytest.raises(ValueError):
        plan.make_plan(ABS, [], **{**KW, "batch_size": 0})
    with pytest.raises(ValueError):
        plan.make_plan(ABS, [], **{**KW, "head_fraction": 1.5})


def test_summary():
    bs = _plan()
    s = plan.summary(bs, quick_batches=12, head_fraction=0.5, seed=7)
    assert s == {"total_batches": 20, "total_papers": 1250, "quick_batches": 12,
                 "title_batches": 3, "random_batches": 1, "head_fraction": 0.5, "seed": 7}
