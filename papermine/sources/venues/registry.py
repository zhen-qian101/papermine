"""Static venue registry: which venue editions exist and where their metadata lives.

Verified on 2026-12-02 (see the research notes): NAACL 2026, COLING 2026 and
EACL 2025 do not exist; the SDP workshop has no 2026 volume in the Anthology.
Selections are explicit (reviewable) rather than discovered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class VenueSpec:
    key: str                         # 'acl-2026'
    label: str                       # 'ACL 2026'
    year: int
    family: str                      # 'nlp' | 'ml'
    kind: str                        # 'conference' | 'journal' | 'workshop'
    default: bool                    # part of `pm ingest --default`
    source: str                      # 'acl_anthology' | 'pmlr' | 'proceedings' | 'virtual_dump'
    params: dict = field(default_factory=dict, hash=False, compare=False)
    has_abstracts: bool = True       # bulk metadata includes abstracts
    openreview_venueid: Optional[str] = None


# Venue editions that people may ask for but that do not exist (shown by `pm venues`).
NOTES: dict[str, str] = {
    "naacl-2026": "does not exist; next NAACL is 2027",
    "coling-2026": "does not exist; next COLING is 2027 (Macau, May 2027)",
    "eacl-2025": "does not exist; EACL 2024 was followed by EACL 2026",
    "sdp-2026": "no SDP 2026 workshop volume in the ACL Anthology (checked 2026-12-02)",
}


def _acl(key: str, label: str, year: int, collections: list[str], volumes: Optional[list[str]] = None,
         *, kind: str = "conference", default: bool = True) -> VenueSpec:
    params: dict = {"collections": collections}
    if volumes is None:
        params["all_volumes"] = True
    else:
        params["volumes"] = volumes
    return VenueSpec(key=key, label=label, year=year, family="nlp", kind=kind, default=default,
                     source="acl_anthology", params=params, has_abstracts=True)


def _vols(prefix: str, *suffixes: str) -> list[str]:
    return [f"{prefix}-{s}" for s in suffixes]


_ACL = [
    # ---- ACL-family conferences: main (long/short/main) + Findings + demo + industry
    _acl("acl-2025", "ACL 2025", 2025, ["2025.acl", "2025.findings"],
         _vols("2025.acl", "long", "short") + ["2025.findings-acl"] + _vols("2025.acl", "demo", "industry")),
    _acl("acl-2026", "ACL 2026", 2026, ["2026.acl", "2026.findings"],
         _vols("2026.acl", "long", "short") + ["2026.findings-acl"] + _vols("2026.acl", "demo", "industry")),
    _acl("emnlp-2025", "EMNLP 2025", 2025, ["2025.emnlp", "2025.findings"],
         ["2025.emnlp-main", "2025.findings-emnlp", "2025.emnlp-demos", "2025.emnlp-industry"]),
    _acl("emnlp-2026", "EMNLP 2026", 2026, ["2026.emnlp", "2026.findings"],
         ["2026.emnlp-main", "2026.findings-emnlp", "2026.emnlp-demos", "2026.emnlp-industry"]),
    _acl("naacl-2025", "NAACL 2025", 2025, ["2025.naacl", "2025.findings"],
         _vols("2025.naacl", "long", "short") + ["2025.findings-naacl"] + _vols("2025.naacl", "demo", "industry")),
    _acl("eacl-2026", "EACL 2026", 2026, ["2026.eacl", "2026.findings"],
         _vols("2026.eacl", "long", "short") + ["2026.findings-eacl"] + _vols("2026.eacl", "demo", "industry")),
    # AACL-IJCNLP: 2025 volumes live in 2025.ijcnlp.xml (2025.aacl.xml is an event stub)
    _acl("aacl-2025", "AACL-IJCNLP 2025", 2025, ["2025.ijcnlp", "2025.findings"],
         _vols("2025.ijcnlp", "long", "short") + ["2025.findings-ijcnlp", "2025.ijcnlp-demo"]),
    _acl("aacl-2026", "AACL-IJCNLP 2026", 2026, ["2026.aacl", "2026.findings"],
         _vols("2026.aacl", "long", "short") + ["2026.findings-aacl", "2026.aacl-demo"]),
    _acl("coling-2025", "COLING 2025", 2025, ["2025.coling"],
         ["2025.coling-main", "2025.coling-demos", "2025.coling-industry"]),
    _acl("conll-2025", "CoNLL 2025", 2025, ["2025.conll"], ["2025.conll-1"]),
    _acl("conll-2026", "CoNLL 2026", 2026, ["2026.conll"], ["2026.conll-main"]),
    _acl("lrec-2026", "LREC 2026", 2026, ["2026.lrec"], ["2026.lrec-1"]),
    # ---- journals (all issues of the year's collection; TACL/CL grow over the year)
    _acl("tacl-2025", "TACL 2025", 2025, ["2025.tacl"], kind="journal"),
    _acl("tacl-2026", "TACL 2026", 2026, ["2026.tacl"], kind="journal"),
    _acl("cl-2025", "Computational Linguistics 2025", 2025, ["2025.cl"], kind="journal", default=False),
    _acl("cl-2026", "Computational Linguistics 2026", 2026, ["2026.cl"], kind="journal", default=False),
    # ---- topic workshops (fact verification / scholarly documents); sdp-2026 does not exist
    _acl("fever-2025", "FEVER 2025", 2025, ["2025.fever"], kind="workshop"),
    _acl("fever-2026", "FEVER 2026", 2026, ["2026.fever"], kind="workshop"),
    _acl("sdp-2025", "SDP 2025", 2025, ["2025.sdp"], kind="workshop"),
]


def _ml(key: str, label: str, year: int, source: str, venueid: str, params: dict,
        *, has_abstracts: bool) -> VenueSpec:
    return VenueSpec(key=key, label=label, year=year, family="ml", kind="conference", default=True,
                     source=source, params=params, has_abstracts=has_abstracts,
                     openreview_venueid=venueid)


def _groups(conf_year: str, *tracks: str) -> list[str]:
    return [f"{conf_year}/{t}" for t in ("Conference",) + tracks]


_ML = [
    # ICML: PMLR bibliography (abstract + PDF) + virtual dump (decision, forum id, track)
    _ml("icml-2025", "ICML 2025", 2025, "pmlr", "ICML.cc/2025/Conference",
        {"pmlr_volume": 267, "dump": ("icml.cc", "icml"), "month": 7,
         "groups": _groups("ICML.cc/2025", "Position_Paper_Track")}, has_abstracts=True),
    _ml("icml-2026", "ICML 2026", 2026, "pmlr", "ICML.cc/2026/Conference",
        {"pmlr_volume": 306, "dump": ("icml.cc", "icml"), "month": 7,
         "groups": _groups("ICML.cc/2026", "Position_Paper_Track")}, has_abstracts=True),
    # ICLR: proceedings.iclr.cc list + dump (2025 dump has abstracts; 2026 does not)
    _ml("iclr-2025", "ICLR 2025", 2025, "proceedings", "ICLR.cc/2025/Conference",
        {"proceedings": "iclr", "dump": ("iclr.cc", "iclr"), "month": 4,
         "groups": _groups("ICLR.cc/2025")}, has_abstracts=True),
    _ml("iclr-2026", "ICLR 2026", 2026, "proceedings", "ICLR.cc/2026/Conference",
        {"proceedings": "iclr", "dump": ("iclr.cc", "iclr"), "month": 4,
         "groups": _groups("ICLR.cc/2026")}, has_abstracts=False),
    # NeurIPS: papers.nips.cc (2025 only so far) + dump (2025 has abstracts)
    _ml("neurips-2025", "NeurIPS 2025", 2025, "proceedings", "NeurIPS.cc/2025/Conference",
        {"proceedings": "neurips", "dump": ("neurips.cc", "neurips"), "month": 12,
         "groups": _groups("NeurIPS.cc/2025", "Datasets_and_Benchmarks_Track", "Position_Paper_Track")},
        has_abstracts=True),
    _ml("neurips-2026", "NeurIPS 2026", 2026, "virtual_dump", "NeurIPS.cc/2026/Conference",
        {"proceedings": "neurips", "proceedings_optional": True, "dump": ("neurips.cc", "neurips"),
         "month": 12,
         "groups": _groups("NeurIPS.cc/2026", "Evaluations_and_Datasets_Track", "Position_Paper_Track")},
        has_abstracts=False),
    # COLM: proceedings.colm.cc (abstract pages per paper) + forum ids (2025 accepted page)
    _ml("colm-2025", "COLM 2025", 2025, "proceedings", "colmweb.org/COLM/2025/Conference",
        # proceedings.colm.cc/2025 lists 35 COLM-2024 papers and misses 36 COLM-2025 ones
        # (checked 2026-12-02), so the accepted-papers page is authoritative here.
        {"proceedings": "colm", "proceedings_supplementary": True,
         "forum_page": "https://colmweb.org/2025/AcceptedPapers.html",
         "month": 10, "groups": ["colmweb.org/COLM/2025/Conference"]}, has_abstracts=False),
    _ml("colm-2026", "COLM 2026", 2026, "proceedings", "colmweb.org/COLM/2026/Conference",
        {"proceedings": "colm", "dump": ("colm.cc", "colm"), "month": 10,
         "groups": ["colmweb.org/COLM/2026/Conference"]}, has_abstracts=False),
]

VENUES: list[VenueSpec] = _ACL + _ML
BY_KEY: dict[str, VenueSpec] = {v.key: v for v in VENUES}
