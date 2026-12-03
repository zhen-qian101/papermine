"""Live topic search (docs/live-search.md): glm reads the corpus for a plain-words query.

Modules
-------
``spec``    ``draft_spec(query, *, llm=None) -> (spec, meta)`` (one glm call),
            ``normalize_spec(spec) -> spec`` (validates user edits, ValueError if
            unusable), ``spec_hash(spec) -> str``
``order``   ``keyword_search(conn, query, limit=100) -> (papers, total_matches)``
            (instant BM25 list), ``build_order(conn, spec, seed) -> (abstract_ids,
            title_ids)`` (every paper once), ``paper_meta(conn, ids) -> [PaperMeta]``
``plan``    ``make_plan(abstract_ids, title_ids, *, batch_size, title_batch_size,
            head_fraction, random_every, seed) -> [Batch]``, ``summary(...)``
``score``   ``build_prompt``, ``parse(spec, items, raw) -> (results, warnings)``,
            ``score_batch(spec, items, *, titles_only) -> (results, meta)``,
            ``score_digests(spec, items) -> (results, meta)``
``store``   local tables (``ensure_tables``) and helpers; outbox and kv for the runner
``engine``  ``Engine``: commands, glm-free jobs, one glm unit at a time, resume,
            events (see its module docstring for the threading model)
``fake``    deterministic stand-ins for every glm call (``functions(delay=0)``) and
            ``seed_corpus(conn, n)`` (synthetic papers; refuses a non-empty corpus)

Relevance is decided by glm reading each paper; keyword ranking only orders
the reading queue. glm runs at ``[live].think`` ("max" or "high" only) through
``papermine.llm.ollama`` and its 1-slot cross-process lock.

Minimal host loop (what ``pm live search`` does)::

    from papermine.live.engine import Engine
    eng = Engine(sink=print, origin="local")
    sid = eng.create_search("retrieval-augmented claim verification", "quick")
    while eng.get_search(sid)["status"] not in ("done", "stopped", "failed", "paused"):
        eng.run_keyword_jobs()
        eng.run_one_glm_task()
"""
