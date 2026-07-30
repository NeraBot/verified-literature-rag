from __future__ import annotations

import hashlib
import json
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import make_pdf
from test_parsing import VALID_TEI, grobid_transport

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.docling import (
    DoclingClient,
    DoclingRejected,
    DoclingUnavailable,
    _bounded_page_groups,
    _bounded_worker_batches,
    apply_specialist_region_routing,
    formula_tokens,
    parse_docling_envelope,
    reconcile_formulas,
    reconcile_tables,
    select_conditional_hybrid,
    validate_table,
)
from verified_rag.docling_worker import (
    _bounded_page_groups as _worker_bounded_page_groups,
)
from verified_rag.docling_worker import (
    _contiguous_ranges,
    _flash_attention2_available,
    _resolve_execution_profile,
    _resolve_formula_execution_profile,
)
from verified_rag.extraction import load_evidence_sources
from verified_rag.isolated_process import IsolatedResult
from verified_rag.parsing import (
    GrobidClient,
    I1ParseHandler,
    PageSurface,
    ParsedFigure,
    ParsedFormula,
    ParsedTable,
    ParsedTableCell,
    SourceBox,
    SpecialistPageSelection,
)
from verified_rag.uploads import UploadService
from verified_rag.worker import PipelineWorker, WorkerRepository


def _envelope(*, value: str = "0.95") -> bytes:
    return json.dumps(
        {
            "parser_name": "docling",
            "parser_version": "2.114.0",
            "segments": [{
                "page_start": 1,
                "page_end": 1,
                "document": {
                "groups": [],
                "pictures": [],
                "texts": [
                    {
                        "self_ref": "#/texts/0",
                        "label": "caption",
                        "text": "Primary results",
                        "prov": [],
                    },
                    {
                        "self_ref": "#/texts/1",
                        "label": "formula",
                        "text": "x^2 + y^2 = z^2",
                        "prov": [
                            {
                                "page_no": 1,
                                "bbox": {
                                    "l": 60,
                                    "t": 500,
                                    "r": 200,
                                    "b": 480,
                                    "coord_origin": "BOTTOMLEFT",
                                },
                            }
                        ],
                    },
                ],
                "tables": [
                    {
                        "self_ref": "#/tables/0",
                        "captions": [{"$ref": "#/texts/0"}],
                        "prov": [
                            {
                                "page_no": 1,
                                "bbox": {
                                    "l": 50,
                                    "t": 200,
                                    "r": 450,
                                    "b": 320,
                                    "coord_origin": "TOPLEFT",
                                },
                            }
                        ],
                        "data": {
                            "table_cells": [
                                {
                                    "start_row_offset_idx": 0,
                                    "end_row_offset_idx": 1,
                                    "start_col_offset_idx": 0,
                                    "end_col_offset_idx": 1,
                                    "text": "Accuracy",
                                },
                                {
                                    "start_row_offset_idx": 0,
                                    "end_row_offset_idx": 1,
                                    "start_col_offset_idx": 1,
                                    "end_col_offset_idx": 2,
                                    "text": value,
                                },
                            ]
                        },
                    }
                ],
                },
                "markdown": f"| Accuracy | {value} |",
            }],
        }
    ).encode()


def _document(payload: dict) -> dict:
    return payload["segments"][0]["document"]


def _add_picture(payload: dict) -> None:
    _document(payload)["pictures"] = [
        {
            "self_ref": "#/pictures/0",
            "label": "chart",
            "captions": [{"$ref": "#/texts/0"}],
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 40,
                        "t": 350,
                        "r": 500,
                        "b": 650,
                        "coord_origin": "TOPLEFT",
                    },
                }
            ],
        }
    ]


def test_docling_adapter_preserves_tables_formulas_and_pdf_coordinates() -> None:
    parsed = parse_docling_envelope(
        _envelope(), [PageSurface(page=1, width=612, height=792)]
    )

    assert parsed.parser_version == "2.114.0"
    assert parsed.tables[0].caption == "Primary results"
    assert parsed.tables[0].linearized_text == "Accuracy | 0.95"
    assert parsed.tables[0].boxes[0].model_dump() == {
        "page": 1,
        "x": 50.0,
        "y": 200.0,
        "width": 400.0,
        "height": 120.0,
    }
    assert parsed.formulas[0].latex == "x^2 + y^2 = z^2"
    assert parsed.formulas[0].boxes[0].y == 292.0
    assert parsed.routed_pages == [1]


def test_docling_adapter_recovers_blank_formula_text_from_orig_for_review() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = ""
    formula["orig"] = r"x^2 + y^2 = z^2"

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == r"x^2 + y^2 = z^2"
    assert parsed.formulas[0].confidence == 0.35
    assert parsed.item_diagnostics == [
        {
            "kind": "formula",
            "raw_ordinal": 0,
            "adapted_ordinal": 0,
            "status": "recovered",
            "reason_code": "formula_text_recovered_from_orig",
            "pages": [1],
            "segment_page_start": 1,
            "segment_page_end": 1,
            "requires_review": True,
        }
    ]


def test_docling_adapter_quarantines_empty_formula_without_losing_table() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = ""
    formula["orig"] = ""

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas == []
    assert parsed.tables[0].linearized_text == "Accuracy | 0.95"
    assert parsed.item_diagnostics == [
        {
            "kind": "formula",
            "raw_ordinal": 0,
            "status": "quarantined",
            "reason_code": "formula_missing_or_invalid_symbolic_text",
            "message": "Docling formula 0 has no symbolic text",
            "pages": [1],
            "segment_page_start": 1,
            "segment_page_end": 1,
            "requires_review": True,
        }
    ]


def test_docling_adapter_recovers_cued_inline_formula_for_review() -> None:
    payload = json.loads(_envelope())
    _document(payload)["texts"].append(
        {
            "self_ref": "#/texts/2",
            "label": "text",
            "text": (
                "We compute a standard classification loss with C and W, "
                "i.e., log(softmax(CW T))."
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 300,
                        "t": 520,
                        "r": 520,
                        "b": 470,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert len(parsed.formulas) == 2
    assert parsed.formulas[1].latex == "log(softmax(C W^T))"
    assert parsed.formulas[1].equation_label == "inline-formula-consensus-v2"
    assert parsed.formulas[1].confidence == 0.70
    assert parsed.item_diagnostics[-1] == {
        "kind": "formula",
        "raw_ordinal": 1,
        "adapted_ordinal": 1,
        "status": "inferred",
        "reason_code": "formula_inferred_from_equation_bearing_prose",
        "policy_version": "inline-formula-consensus-v2",
        "pages": [1],
        "source_item_refs": ["#/texts/2"],
        "segment_page_start": 1,
        "segment_page_end": 1,
        "requires_review": True,
    }


def test_docling_adapter_groups_related_inline_formula_fragments() -> None:
    payload = json.loads(_envelope())
    _document(payload)["texts"].extend(
        [
            {
                "self_ref": "#/texts/2",
                "label": "text",
                "text": (
                    "For prediction, we compare the score of the no-answer "
                    "span: s null = S · C + E · C to the score of the best "
                    "non-null span"
                ),
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 70,
                            "t": 220,
                            "r": 290,
                            "b": 150,
                            "coord_origin": "BOTTOMLEFT",
                        },
                    }
                ],
            },
            {
                "self_ref": "#/texts/3",
                "label": "text",
                "text": (
                    "ŝ i,j = max j ≥ i S · T i + E · T j. We predict a "
                    "non-null answer when ŝ i,j > s null + τ, where the "
                    "threshold τ is selected on the dev set."
                ),
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 307,
                            "t": 320,
                            "r": 525,
                            "b": 240,
                            "coord_origin": "BOTTOMLEFT",
                        },
                    }
                ],
            },
        ]
    )

    parsed = parse_docling_envelope(
        json.dumps(payload, ensure_ascii=False).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert len(parsed.formulas) == 2
    recovered = parsed.formulas[1]
    assert recovered.latex.splitlines() == [
        "s_null = S·C + E·C",
        "ŝ_{i,j} = max_{j≥i} (S·T_i + E·T_j)",
        "ŝ_{i,j} > s_null + τ",
    ]
    assert len(recovered.boxes) == 2


def test_docling_adapter_recovers_compound_softmax_span_formula() -> None:
    payload = json.loads(_envelope())
    _document(payload)["texts"].append(
        {
            "self_ref": "#/texts/2",
            "label": "text",
            "text": (
                "The probability of word i being the start of the answer "
                "span is computed as a dot product between T i and S followed "
                "by a softmax over all words: P i = e S · T i ∑ j e S · T j. "
                "The analogous formula is used for the end of the answer span. "
                "The score of a candidate span from position i to position j "
                "is defined as S · T i + E · T j, and the maximum scoring span "
                "where j ≥ i is used as a prediction."
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 307,
                        "t": 560,
                        "r": 525,
                        "b": 315,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload, ensure_ascii=False).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[1].latex.splitlines() == [
        "P_i = e^{S·T_i} / (∑_j e^{S·T_j})",
        "S·T_i + E·T_j",
        "j ≥ i",
    ]


def test_docling_adapter_suppresses_native_display_handoff_formula() -> None:
    payload = json.loads(_envelope())
    _document(payload)["texts"].append(
        {
            "self_ref": "#/texts/2",
            "label": "text",
            "text": (
                "Lemma 10.3. The score is defined as "
                "s null = S * C + E * C. Then,"
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 60,
                        "t": 540,
                        "r": 300,
                        "b": 505,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert len(parsed.formulas) == 1
    assert parsed.item_diagnostics == [
        {
            "kind": "formula",
            "raw_ordinal": 1,
            "status": "suppressed",
            "reason_code": (
                "formula_inline_native_display_handoff_suppressed"
            ),
            "policy_version": "inline-formula-consensus-v2",
            "pages": [1],
            "source_item_refs": ["#/texts/2"],
            "segment_page_start": 1,
            "segment_page_end": 1,
            "requires_review": True,
        }
    ]


def test_docling_adapter_records_cross_display_formula_relationship() -> None:
    payload = json.loads(_envelope())
    first_document = _document(payload)
    first_document["tables"] = []
    first_document["texts"] = [
        {
            "self_ref": "#/texts/0",
            "label": "text",
            "text": (
                "Diffusion maps define a diffusion distance using Gaussian "
                "emission probabilities."
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 50,
                        "t": 650,
                        "r": 500,
                        "b": 600,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        },
        {
            "self_ref": "#/texts/1",
            "label": "formula",
            "text": (
                r"D^{(t)}(x_i,x_j)=\sqrt{\sum_k "
                r"(p_{ik}^{(t)}-p_{jk}^{(t)})^2}"
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 180,
                        "t": 580,
                        "r": 430,
                        "b": 530,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        },
    ]
    payload["segments"].append(
        {
            "page_start": 2,
            "page_end": 2,
            "document": {
                "groups": [],
                "pictures": [],
                "tables": [],
                "texts": [
                    {
                        "self_ref": "#/texts/0",
                        "label": "text",
                        "text": "Mathematically, diffusion maps minimize",
                        "prov": [
                            {
                                "page_no": 2,
                                "bbox": {
                                    "l": 50,
                                    "t": 700,
                                    "r": 400,
                                    "b": 660,
                                    "coord_origin": "BOTTOMLEFT",
                                },
                            }
                        ],
                    },
                    {
                        "self_ref": "#/texts/1",
                        "label": "formula",
                        "text": (
                            r"C=\sum_i\sum_j"
                            r"(D^{(t)}(x_i,x_j)-\|y_i-y_j\|)^2"
                        ),
                        "prov": [
                            {
                                "page_no": 2,
                                "bbox": {
                                    "l": 180,
                                    "t": 640,
                                    "r": 430,
                                    "b": 590,
                                    "coord_origin": "BOTTOMLEFT",
                                },
                            }
                        ],
                    },
                ],
            },
            "markdown": "Diffusion objective",
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [
            PageSurface(page=1, width=612, height=792),
            PageSurface(page=2, width=612, height=792),
        ],
    )

    assert len(parsed.formulas) == 2
    assert len(parsed.formula_relationships) == 1
    relationship = parsed.formula_relationships[0]
    assert relationship.relationship_key == (
        "formula-relationship:diffusion-map:1-2:0-1"
    )
    assert relationship.relationship_type == "partial_overlap"
    assert relationship.member_formula_ordinals == [0, 1]
    assert relationship.pages == [1, 2]
    assert relationship.policy_version == "formula-relationship-v1"
    assert relationship.evidence["canonical_formula_count_delta"] == 0


def test_docling_adapter_trims_pathological_intertext_filler() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = (
        r"\sum_{t=1}^{T} x_t \leq y "
        r"\\ \intertext { s u m } "
        + " ".join([r"\colon & \quad"] * 12)
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == r"\sum_{t=1}^{T} x_t \leq y"
    assert parsed.formulas[0].source_text.startswith(r"\sum_{t=1}^{T}")


def test_docling_adapter_trims_repeated_and_terminal_prose_filler() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = (
        r"D[x] = \frac{1}{2}x^TLx "
        r"\\ \text { subject } "
        + " ".join([r"\intertext { s u b s c r i p t }"] * 10)
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == r"D[x] = \frac{1}{2}x^TLx"

    formula["text"] = r"q_{ij} = Z^{-1} \\ \intertext { trailing prose }"
    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )
    assert parsed.formulas[0].latex == r"q_{ij} = Z^{-1}"


def test_docling_adapter_trims_formula_edge_prose_but_keeps_internal_text() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = (
        r"& \text { replace the last lines with } \\ "
        r"& \alpha_t = \alpha \cdot m_t \, \text {and} \, "
        r"\theta_t \leftarrow \theta_{t-1} - \alpha_t \\ "
        r"& 2.1 \quad \text { UPDATE RULE }"
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == (
        r"& \alpha_t = \alpha \cdot m_t \, \text {and} \, "
        r"\theta_t \leftarrow \theta_{t-1} - \alpha_t"
    )
    assert parsed.formulas[0].confidence == 0.85


def test_docling_adapter_trims_spaced_ocr_heading_before_formula_core() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = (
        r"\text {Definition} \, 1 0 . 1 . "
        r"\ A f u c t i o n \, f \colon R^d \to R \\ "
        r"\lambda f(x) + (1-\lambda)f(y) "
        r"\geq f(\lambda x + (1-\lambda)y)"
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == (
        r"\lambda f(x) + (1-\lambda)f(y) "
        r"\geq f(\lambda x + (1-\lambda)y)"
    )


def test_docling_adapter_trims_alignment_equation_number_from_payload() -> None:
    payload = json.loads(_envelope())
    formula = _document(payload)["texts"][1]
    formula["text"] = (
        r"\mathbb{E}[v_t] = \sum_{i=1}^{t} g_i^2 & & ( 2 ) \\"
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.formulas[0].latex == (
        r"\mathbb{E}[v_t] = \sum_{i=1}^{t} g_i^2"
    )


def test_docling_adapter_does_not_promote_uncued_variable_prose() -> None:
    payload = json.loads(_envelope())
    _document(payload)["texts"].append(
        {
            "self_ref": "#/texts/2",
            "label": "text",
            "text": (
                "The high-dimensional data set X = {x1, x2, ..., xn} is "
                "converted into Y = {y1, y2, ..., yn} for visualization."
            ),
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 70,
                        "t": 220,
                        "r": 520,
                        "b": 180,
                        "coord_origin": "BOTTOMLEFT",
                    },
                }
            ],
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert len(parsed.formulas) == 1
    assert parsed.item_diagnostics == []


def test_docling_adapter_preserves_figures_and_noncontiguous_source_ranges() -> None:
    payload = json.loads(_envelope())
    _add_picture(payload)
    payload["segments"].append(
        {
            "page_start": 3,
            "page_end": 3,
            "document": {"groups": [], "pictures": [], "texts": [], "tables": []},
            "markdown": "Page three",
        }
    )
    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [
            PageSurface(page=1, width=612, height=792),
            PageSurface(page=2, width=612, height=792),
            PageSurface(page=3, width=612, height=792),
        ],
    )

    assert parsed.figures[0].kind == "chart"
    assert parsed.figures[0].caption == "Primary results"
    assert parsed.routed_pages == [1, 3]
    assert "source pages 3-3" in parsed.markdown
    assert _contiguous_ranges([1, 2, 4, 7, 8]) == [(1, 2), (4, 4), (7, 8)]


def test_docling_page_groups_are_bounded_and_cpu_profile_is_explicit() -> None:
    assert _bounded_page_groups([1, 2, 3, 4, 7, 8], 3) == [
        [1, 2, 3],
        [4],
        [7, 8],
    ]
    assert _worker_bounded_page_groups([1, 2, 3, 4], 1) == [
        [1],
        [2],
        [3],
        [4],
    ]
    assert _bounded_worker_batches(
        [[1], [2], [3], [7], [8]], 3
    ) == [
        [[1], [2], [3]],
        [[7], [8]],
    ]
    assert _resolve_execution_profile(
        "cpu", allow_cpu_fallback=False
    ) == ("cpu", None)
    assert _resolve_formula_execution_profile(
        "same", resolved_profile="cpu"
    ) == "cpu"


def test_docling_formula_profile_can_stay_on_cpu_during_cuda_layout() -> None:
    assert _resolve_formula_execution_profile(
        "same", resolved_profile="cuda"
    ) == "cuda"
    assert _resolve_formula_execution_profile(
        "cpu", resolved_profile="cuda"
    ) == "cpu"


def test_docling_gpu_profile_records_fallback_or_cuda(
    monkeypatch,
) -> None:
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: False)
        ),
    )
    assert _resolve_execution_profile(
        "auto", allow_cpu_fallback=True
    ) == ("cpu", "cuda_unavailable")
    with pytest.raises(RuntimeError, match="CPU fallback is disabled"):
        _resolve_execution_profile("cuda", allow_cpu_fallback=False)

    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: True)
        ),
    )
    assert _resolve_execution_profile(
        "cuda", allow_cpu_fallback=False
    ) == ("cuda", None)


def test_flash_attention2_is_not_enabled_for_turing_gpu(monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=SimpleNamespace(get_device_capability=lambda: (7, 5))
        ),
    )

    assert _flash_attention2_available("cuda") is False


def test_flash_attention2_requires_the_optional_package(monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(
            cuda=SimpleNamespace(get_device_capability=lambda: (8, 6))
        ),
    )
    monkeypatch.setattr(
        "verified_rag.docling_worker.find_spec",
        lambda _name: None,
    )

    assert _flash_attention2_available("cuda") is False


def test_docling_adapter_preserves_internal_figure_labels_and_coordinates() -> None:
    payload = json.loads(_envelope())
    _add_picture(payload)
    picture = _document(payload)["pictures"][0]
    picture["children"] = [
        {"$ref": "#/texts/2"},
        {"$ref": "#/texts/3"},
    ]
    _document(payload)["texts"].extend(
        [
            {
                "self_ref": "#/texts/2",
                "parent": {"$ref": "#/pictures/0"},
                "label": "text",
                "text": "MNLI Dev Accuracy",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 50,
                            "t": 400,
                            "r": 180,
                            "b": 420,
                            "coord_origin": "TOPLEFT",
                        },
                    }
                ],
            },
            {
                "self_ref": "#/texts/3",
                "parent": {"$ref": "#/pictures/0"},
                "label": "text",
                "text": "Pre-training Steps",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 180,
                            "t": 620,
                            "r": 320,
                            "b": 640,
                            "coord_origin": "TOPLEFT",
                        },
                    }
                ],
            },
        ]
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )

    assert parsed.figures[0].content_policy == "figure-content-v1"
    assert parsed.figures[0].content_text == (
        "MNLI Dev Accuracy\nPre-training Steps"
    )
    assert [label.text for label in parsed.figures[0].labels] == [
        "MNLI Dev Accuracy",
        "Pre-training Steps",
    ]
    assert parsed.figures[0].labels[0].boxes[0].page == 1


def test_docling_adapter_rejects_output_outside_routed_pages() -> None:
    payload = json.loads(_envelope())
    payload["segments"][0]["page_start"] = 2
    payload["segments"][0]["page_end"] = 2
    with pytest.raises(DoclingRejected, match="escaped its routed"):
        parse_docling_envelope(
            json.dumps(payload).encode(),
            [
                PageSurface(page=1, width=612, height=792),
                PageSurface(page=2, width=612, height=792),
            ],
        )


def test_docling_adapter_preserves_header_roles_and_cell_coordinates() -> None:
    payload = json.loads(_envelope())
    cells = _document(payload)["tables"][0]["data"]["table_cells"]
    cells[0]["column_header"] = True
    cells[0]["bbox"] = {
        "l": 50,
        "t": 200,
        "r": 250,
        "b": 240,
        "coord_origin": "TOPLEFT",
    }
    cells[1]["row_header"] = True
    parsed = parse_docling_envelope(
        json.dumps(payload).encode(), [PageSurface(page=1, width=612, height=792)]
    )

    assert parsed.tables[0].cells[0].role == "column_header"
    assert parsed.tables[0].cells[0].coords[0].width == 200
    assert parsed.tables[0].cells[1].role == "row_header"


def test_table_reconciliation_detects_material_disagreement() -> None:
    pages = [PageSurface(page=1, width=612, height=792)]
    left = parse_docling_envelope(_envelope(), pages).tables
    exact = reconcile_tables(left, parse_docling_envelope(_envelope(), pages).tables)
    conflict = reconcile_tables(
        left, parse_docling_envelope(_envelope(value="0.15"), pages).tables
    )

    assert exact[0].verdict == "exact"
    assert exact[0].details["policy_version"] == "table-cell-v3"
    assert exact[0].details["recommended_payload"] == "specialist"
    assert conflict[0].verdict == "material_conflict"
    assert conflict[0].overlap == 1.0
    assert conflict[0].details["recommended_payload"] == "structure"
    assert conflict[0].details["numeric_comparison"]["f1"] < 1.0

    unmatched = reconcile_tables([], left)
    assert unmatched[0].verdict == "insufficient"
    assert unmatched[0].structure_ordinal is None
    assert unmatched[0].details["policy_version"] == "table-cell-v3"
    assert unmatched[0].details["recommended_payload"] == "specialist"


def test_docling_adapter_repairs_cross_kind_table_caption_from_nearby_text() -> None:
    payload = json.loads(_envelope())
    document = _document(payload)
    document["texts"][0]["text"] = "Figure 4. Residual plot"
    document["texts"][0]["prov"] = [
        {
            "page_no": 1,
            "bbox": {
                "l": 50,
                "t": 150,
                "r": 450,
                "b": 175,
                "coord_origin": "TOPLEFT",
            },
        }
    ]
    document["texts"].append(
        {
            "self_ref": "#/texts/2",
            "label": "caption",
            "text": "Table 2. Validation results",
            "prov": [
                {
                    "page_no": 1,
                    "bbox": {
                        "l": 50,
                        "t": 325,
                        "r": 450,
                        "b": 345,
                        "coord_origin": "TOPLEFT",
                    },
                }
            ],
        }
    )

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )
    decision = reconcile_tables([], parsed.tables)[0]

    assert parsed.tables[0].caption == "Table 2. Validation results"
    assert validate_table(parsed.tables[0])["caption_kind"] == "table"
    assert decision.details["recommended_payload"] == "specialist"


def test_docling_adapter_expands_dense_numeric_tail_into_table_cells() -> None:
    payload = json.loads(_envelope())
    table = _document(payload)["tables"][0]
    table["data"]["table_cells"] = [
        {
            "start_row_offset_idx": 0,
            "end_row_offset_idx": 1,
            "start_col_offset_idx": 0,
            "end_col_offset_idx": 1,
            "text": "dataset",
            "column_header": True,
        },
        {
            "start_row_offset_idx": 0,
            "end_row_offset_idx": 1,
            "start_col_offset_idx": 1,
            "end_col_offset_idx": 2,
            "text": "mAP aero bike bird",
            "column_header": True,
        },
        {
            "start_row_offset_idx": 1,
            "end_row_offset_idx": 2,
            "start_col_offset_idx": 0,
            "end_col_offset_idx": 1,
            "text": "VOC07",
        },
        {
            "start_row_offset_idx": 1,
            "end_row_offset_idx": 2,
            "start_col_offset_idx": 1,
            "end_col_offset_idx": 2,
            "text": "76.4 78.1 74.2 70.5",
        },
        {
            "start_row_offset_idx": 2,
            "end_row_offset_idx": 3,
            "start_col_offset_idx": 0,
            "end_col_offset_idx": 1,
            "text": "COCO+07+12 85.6",
        },
        {
            "start_row_offset_idx": 2,
            "end_row_offset_idx": 3,
            "start_col_offset_idx": 1,
            "end_col_offset_idx": 2,
            "text": "80.2 79.3 77.4",
        },
    ]

    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )
    cells = {
        (cell.row, cell.column): cell.text for cell in parsed.tables[0].cells
    }

    assert validate_table(parsed.tables[0])["shape"] == {
        "rows": 3,
        "columns": 5,
    }
    assert [cells[(0, column)] for column in range(1, 5)] == [
        "mAP",
        "aero",
        "bike",
        "bird",
    ]
    assert [cells[(2, column)] for column in range(1, 5)] == [
        "85.6",
        "80.2",
        "79.3",
        "77.4",
    ]
    assert cells[(2, 0)] == "COCO+07+12"


def test_cell_validation_prefers_repaired_specialist_grid_without_value_loss() -> None:
    box = SourceBox(page=1, x=10, y=10, width=300, height=100)
    structure = ParsedTable(
        ordinal=0,
        caption="Table 4. Scores",
        linearized_text="model | -78.0",
        cells=[
            ParsedTableCell(row=0, column=0, text="model", role="column_header"),
            ParsedTableCell(row=0, column=1, text="-78.0"),
        ],
        boxes=[box],
    )
    specialist = ParsedTable(
        ordinal=0,
        caption="Table 4. Scores",
        linearized_text="model | - | 78.0\nA | - | 78.0",
        cells=[
            ParsedTableCell(row=0, column=0, text="model", role="column_header"),
            ParsedTableCell(row=0, column=1, text="-", role="column_header"),
            ParsedTableCell(row=0, column=2, text="score", role="column_header"),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="-"),
            ParsedTableCell(row=1, column=2, text="78.0"),
        ],
        boxes=[box],
    )

    decision = reconcile_tables([structure], [specialist])[0]
    selection = select_conditional_hybrid(
        structure_tables=[structure],
        specialist_tables=[specialist],
        table_reconciliations=[decision],
        structure_formulas=[],
        specialist_formulas=[],
        formula_reconciliations=[],
        structure_figures=[],
        specialist_figures=[],
    )

    assert decision.verdict == "material_conflict"
    assert decision.details["absolute_numeric_comparison"]["recall"] == 1.0
    assert decision.details["recommended_payload"] == "specialist"
    assert selection.table_grobid_payload_by_specialist == {}


def test_cell_validation_falls_back_when_specialist_omits_grobid_cells() -> None:
    box = SourceBox(page=1, x=10, y=10, width=300, height=100)
    structure = ParsedTable(
        ordinal=0,
        caption="Table 5. Scores",
        linearized_text="model | score\nA | 78.0\nB | 80.0",
        cells=[
            ParsedTableCell(row=0, column=0, text="model", role="column_header"),
            ParsedTableCell(row=0, column=1, text="score", role="column_header"),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="78.0"),
            ParsedTableCell(row=2, column=0, text="B"),
            ParsedTableCell(row=2, column=1, text="80.0"),
        ],
        boxes=[box],
    )
    specialist = ParsedTable(
        ordinal=0,
        caption="Table 5. Scores",
        linearized_text="model | score\nA | 78.0",
        cells=[
            ParsedTableCell(row=0, column=0, text="model", role="column_header"),
            ParsedTableCell(row=0, column=1, text="score", role="column_header"),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="78.0"),
        ],
        boxes=[box],
    )

    decision = reconcile_tables([structure], [specialist])[0]
    selection = select_conditional_hybrid(
        structure_tables=[structure],
        specialist_tables=[specialist],
        table_reconciliations=[decision],
        structure_formulas=[],
        specialist_formulas=[],
        formula_reconciliations=[],
        structure_figures=[],
        specialist_figures=[],
    )

    assert decision.verdict == "material_conflict"
    assert decision.details["omission_assessment"]["hard_veto"] is True
    assert "signed_numeric_evidence_omitted" in decision.details[
        "omission_assessment"
    ]["hard_veto_reasons"]
    assert selection.table_grobid_payload_by_specialist == {0: 0}


def test_cell_validation_accepts_cleaner_grid_and_routes_soft_omissions_to_review() -> None:
    box = SourceBox(page=1, x=10, y=10, width=300, height=100)
    structure = ParsedTable(
        ordinal=0,
        caption="Table 6. Scores",
        linearized_text="model | score\nA | 78.0\nsource note",
        cells=[
            ParsedTableCell(row=0, column=0, text="model"),
            ParsedTableCell(row=0, column=1, text="score"),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="78.0"),
            ParsedTableCell(row=2, column=0, text="source note"),
        ],
        boxes=[box],
    )
    specialist = ParsedTable(
        ordinal=0,
        caption="Table 6. Scores",
        linearized_text="model | score\nA | 78.0",
        cells=[
            ParsedTableCell(
                row=0, column=0, text="model", role="column_header"
            ),
            ParsedTableCell(
                row=0, column=1, text="score", role="column_header"
            ),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="78.0"),
        ],
        boxes=[box],
    )

    decision = reconcile_tables([structure], [specialist])[0]

    assert decision.details["recommended_payload"] == "specialist"
    assessment = decision.details["omission_assessment"]
    assert assessment["hard_veto"] is False
    assert assessment["review_recommended"] is True
    assert assessment["review_reasons"] == ["structure_only_cells"]
    assert assessment["key_comparison"]["recall"] == 1.0


def test_cell_validation_does_not_veto_numbers_absent_from_structure_candidate() -> None:
    box = SourceBox(page=1, x=10, y=10, width=300, height=100)
    structure = ParsedTable(
        ordinal=0,
        caption="Table 7. Scores",
        linearized_text="Table",
        cells=[ParsedTableCell(row=0, column=0, text="Table")],
        boxes=[box],
    )
    specialist = ParsedTable(
        ordinal=0,
        caption="Table 7. Scores",
        linearized_text="model | score\nA | 78.0",
        cells=[
            ParsedTableCell(
                row=0, column=0, text="model", role="column_header"
            ),
            ParsedTableCell(
                row=0, column=1, text="score", role="column_header"
            ),
            ParsedTableCell(row=1, column=0, text="A"),
            ParsedTableCell(row=1, column=1, text="78.0"),
        ],
        boxes=[box],
    )

    decision = reconcile_tables([structure], [specialist])[0]

    assert decision.details["omission_assessment"]["hard_veto"] is False
    assert decision.details["recommended_payload"] == "specialist"


def test_formula_reconciliation_normalizes_symbols_and_scripts() -> None:
    box = SourceBox(page=1, x=50, y=200, width=200, height=30)
    structure = ParsedFormula(
        ordinal=0,
        latex="α_t = β_1 · x^2",
        boxes=[box],
    )
    specialist = ParsedFormula(
        ordinal=0,
        latex=r"\alpha_{t}=\beta_{1}\cdot x^{2}",
        boxes=[box],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert formula_tokens(structure) == formula_tokens(specialist)
    assert decision.verdict == "normalized_equivalent"
    assert decision.overlap == 1.0
    assert decision.details["symbol_f1"] == 1.0
    assert decision.details["operator_f1"] == 1.0
    assert decision.details["script_f1"] == 1.0


def test_formula_reconciliation_preserves_mathml_script_structure_and_signs() -> None:
    box = SourceBox(page=1, x=10, y=10, width=200, height=30)
    structure = ParsedFormula(
        ordinal=0,
        mathml=(
            '<math xmlns="http://www.w3.org/1998/Math/MathML">'
            "<msub><mi>x</mi><mi>i</mi></msub><mo>=</mo><mn>-1</mn>"
            "</math>"
        ),
        boxes=[box],
    )
    specialist = ParsedFormula(
        ordinal=0,
        latex=r"x_{i} = -1",
        boxes=[box],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert decision.verdict == "normalized_equivalent"
    assert decision.details["policy_version"] == "formula-symbol-v4"
    assert decision.details["script_f1"] == 1.0
    assert decision.details["delimiter_f1"] == 1.0
    assert decision.details["signed_number_f1"] == 1.0


def test_formula_reconciliation_expands_latex_fraction_semantics() -> None:
    box = SourceBox(page=1, x=10, y=10, width=200, height=30)
    structure = ParsedFormula(
        ordinal=0,
        mathml=(
            '<math xmlns="http://www.w3.org/1998/Math/MathML">'
            "<mfrac><msub><mi>x</mi><mi>i</mi></msub><mi>t</mi></mfrac>"
            "</math>"
        ),
        boxes=[box],
    )
    specialist = ParsedFormula(
        ordinal=0,
        latex=r"\frac{x_i}{t}",
        boxes=[box],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert formula_tokens(structure) == formula_tokens(specialist)
    assert decision.verdict == "normalized_equivalent"
    assert decision.details["operator_f1"] == 1.0
    assert decision.details["sequence_similarity"] == 1.0


def test_formula_reconciliation_rejects_symbol_and_operator_changes() -> None:
    box = SourceBox(page=1, x=50, y=200, width=200, height=30)
    structure = ParsedFormula(ordinal=0, latex="x_i = y^2", boxes=[box])
    specialist = ParsedFormula(ordinal=0, latex="x_i + y^3", boxes=[box])

    decision = reconcile_formulas([structure], [specialist])[0]

    assert decision.verdict == "material_conflict"
    assert decision.details["operator_f1"] < 1.0
    assert decision.details["number_f1"] < 1.0
    assert decision.details["recommended_payload"] == "structure"
    assert decision.details["payload_reason"] == (
        "critical_symbol_conflict_without_independent_support"
    )


def test_formula_reconciliation_uses_independently_supported_specialist_symbols() -> None:
    box = SourceBox(page=1, x=50, y=200, width=200, height=30)
    structure = ParsedFormula(ordinal=0, latex="x_i = y^2", boxes=[box])
    specialist = ParsedFormula(
        ordinal=0,
        latex=r"x_i + y^3",
        source_text=r"x_i + y^3",
        boxes=[box],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert decision.verdict == "material_conflict"
    assert decision.details["critical_symbol_conflict"] is True
    assert decision.details["recommended_payload"] == "specialist"
    assert decision.details["payload_reason"] == "specialist_source_consistency"


def test_formula_reconciliation_retains_structure_for_pathology_or_merge() -> None:
    box = SourceBox(page=1, x=50, y=200, width=300, height=60)
    structure = ParsedFormula(
        ordinal=0,
        latex=r"x_i = y_i",
        boxes=[box],
    )
    pathological = ParsedFormula(
        ordinal=0,
        latex=(
            r"x_i = y_i \\ "
            + " ".join([r"\intertext { filler }"] * 8)
        ),
        source_text=r"x_i = y_i",
        boxes=[box],
    )
    merged = ParsedFormula(
        ordinal=0,
        latex=(
            r"x_i = y_i + a + b + c + d + e + f + g + h + i + j + k"
        ),
        source_text=(
            r"x_i = y_i + a + b + c + d + e + f + g + h + i + j + k"
        ),
        boxes=[box],
    )

    pathology_decision = reconcile_formulas([structure], [pathological])[0]
    merge_decision = reconcile_formulas([structure], [merged])[0]

    assert pathology_decision.details["recommended_payload"] == "structure"
    assert pathology_decision.details["payload_reason"] == (
        "specialist_pathological_filler_guard"
    )
    assert merge_decision.details["merge_imbalance"] is True
    assert merge_decision.details["recommended_payload"] == "structure"
    assert merge_decision.details["payload_reason"] == (
        "formula_split_merge_imbalance_guard"
    )


def test_formula_reconciliation_retains_structure_after_weak_boundary_repair() -> None:
    box = SourceBox(page=1, x=50, y=200, width=300, height=60)
    structure = ParsedFormula(
        ordinal=0,
        latex=(
            "q i j = 1 + y i - y j 2 -1 "
            "sum k != l (1 + y k - y l 2) -1 . (4)"
        ),
        boxes=[box],
    )
    specialist = ParsedFormula(
        ordinal=0,
        latex=(
            r"q_{ij} = \frac{(1 + \|y_i-y_j\|^2)^{-1}}"
            r"{\sum_{k \neq l}(1 + \|y_k-y_l\|^2)^{-1}} ."
        ),
        source_text=(
            "q i j = (1 + y i - y j 2) -1 / "
            "sum k != l (1 + y k - y l 2) -1"
        ),
        confidence=0.85,
        boxes=[box],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert decision.verdict == "material_conflict"
    assert 2.0 <= decision.details["payload_symbol_count_ratio"] < 2.25
    assert decision.details["recommended_payload"] == "structure"
    assert decision.details["payload_reason"] == (
        "formula_boundary_repair_weak_support_guard"
    )


def test_formula_reconciliation_keeps_unmatched_specialist_formula_unverified() -> None:
    structure = ParsedFormula(
        ordinal=0,
        latex="x = 1",
        boxes=[SourceBox(page=1, x=10, y=10, width=50, height=20)],
    )
    specialist = ParsedFormula(
        ordinal=0,
        latex="y = 2",
        boxes=[SourceBox(page=1, x=300, y=500, width=50, height=20)],
    )

    decision = reconcile_formulas([structure], [specialist])[0]

    assert decision.verdict == "insufficient"
    assert decision.structure_ordinal is None
    assert decision.details == {
        "policy_version": "formula-symbol-v4",
        "reason": "no_overlapping_structure_formula",
        "recommended_payload": "specialist",
        "payload_reason": "specialist_only_detection",
    }


def test_conditional_selection_fuses_aligned_objects_without_duplicates() -> None:
    pages = [PageSurface(page=1, width=612, height=792)]
    left_payload = json.loads(_envelope())
    right_payload = json.loads(_envelope(value="0.15"))
    _add_picture(left_payload)
    _add_picture(right_payload)
    structure = parse_docling_envelope(json.dumps(left_payload).encode(), pages)
    specialist = parse_docling_envelope(json.dumps(right_payload).encode(), pages)
    table_decisions = reconcile_tables(structure.tables, specialist.tables)
    formula_decisions = reconcile_formulas(structure.formulas, specialist.formulas)

    selection = select_conditional_hybrid(
        structure_tables=structure.tables,
        specialist_tables=specialist.tables,
        table_reconciliations=table_decisions,
        structure_formulas=structure.formulas,
        specialist_formulas=specialist.formulas,
        formula_reconciliations=formula_decisions,
        structure_figures=structure.figures,
        specialist_figures=specialist.figures,
    )

    assert selection.policy_version == "review-aware-fusion-v4"
    assert selection.grobid_table_ordinals == []
    assert selection.specialist_table_ordinals == [0]
    assert selection.grobid_formula_ordinals == []
    assert selection.specialist_formula_ordinals == [0]
    assert selection.grobid_figure_ordinals == []
    assert selection.specialist_figure_ordinals == [0]
    assert selection.table_grobid_payload_by_specialist == {0: 0}
    assert selection.formula_grobid_payload_by_specialist == {}
    assert selection.figure_grobid_payload_by_specialist == {0: 0}

    discovered = select_conditional_hybrid(
        structure_tables=[],
        specialist_tables=specialist.tables,
        table_reconciliations=reconcile_tables([], specialist.tables),
        structure_formulas=[],
        specialist_formulas=[],
        formula_reconciliations=[],
        structure_figures=[],
        specialist_figures=[],
    )
    assert discovered.grobid_table_ordinals == []
    assert discovered.specialist_table_ordinals == [0]


def test_conditional_selection_rejects_cross_kind_regions_and_gates_fallbacks() -> None:
    box = SourceBox(page=1, x=10, y=10, width=100, height=50)
    specialist_tables = [
        ParsedTable(
            ordinal=0,
            caption="Figure 4. Training error",
            linearized_text="not | a | table",
            cells=[ParsedTableCell(row=0, column=0, text="not")],
            boxes=[box],
        )
    ]
    structure_tables = [
        ParsedTable(
            ordinal=0,
            caption="Table 8. Held-out results",
            linearized_text="model | score",
            cells=[ParsedTableCell(row=0, column=0, text="model")],
            boxes=[SourceBox(page=2, x=10, y=10, width=100, height=50)],
        )
    ]
    structure_figures = [
        ParsedFigure(
            ordinal=0,
            caption="Figure 1. Results",
            boxes=[box],
        )
    ]
    specialist_figures = [
        ParsedFigure(
            ordinal=0,
            caption="Figure 1: Results",
            boxes=[box],
        ),
        ParsedFigure(
            ordinal=1,
            caption="Table 1. Architectures",
            boxes=[box],
        ),
    ]

    selection = select_conditional_hybrid(
        structure_tables=structure_tables,
        specialist_tables=specialist_tables,
        table_reconciliations=reconcile_tables(
            structure_tables, specialist_tables
        ),
        structure_formulas=[],
        specialist_formulas=[],
        formula_reconciliations=[],
        structure_figures=structure_figures,
        specialist_figures=specialist_figures,
    )

    assert selection.specialist_table_ordinals == []
    assert selection.grobid_table_ordinals == [0]
    assert selection.specialist_figure_ordinals == [0]
    assert selection.grobid_figure_ordinals == []
    assert selection.table_grobid_payload_by_specialist == {}
    assert selection.figure_grobid_payload_by_specialist == {0: 0}


def test_region_routing_filter_withholds_unrequested_specialist_kinds() -> None:
    payload = json.loads(_envelope())
    _add_picture(payload)
    parsed = parse_docling_envelope(
        json.dumps(payload).encode(),
        [PageSurface(page=1, width=612, height=792)],
    )
    routing = SpecialistPageSelection(
        policy_version="region-value-v2",
        pages=[1],
        reasons={1: ["grobid_table_region"]},
        allowed_kinds={1: ["table"]},
    )

    filtered = apply_specialist_region_routing(parsed, routing)

    assert len(filtered.tables) == 1
    assert filtered.formulas == []
    assert filtered.figures == []
    assert filtered.routing_filter == {
        "policy_version": "region-value-v2",
        "raw_tables": 1,
        "admitted_tables": 1,
        "raw_formulas": 1,
        "admitted_formulas": 0,
        "raw_figures_and_charts": 1,
        "admitted_figures_and_charts": 0,
    }


def test_docling_adapter_rejects_malformed_boundary_payloads() -> None:
    pages = [PageSurface(page=1, width=612, height=792)]
    with pytest.raises(DoclingRejected, match="invalid structured output"):
        parse_docling_envelope(b"not-json", pages)

    malformed = json.loads(_envelope())
    _document(malformed)["tables"] = {}
    with pytest.raises(DoclingRejected, match="must be a list"):
        parse_docling_envelope(json.dumps(malformed).encode(), pages)

    malformed = json.loads(_envelope())
    _document(malformed)["tables"] = ["not-an-object"]
    with pytest.raises(DoclingRejected, match="non-object item"):
        parse_docling_envelope(json.dumps(malformed).encode(), pages)

    malformed = json.loads(_envelope())
    _document(malformed)["tables"][0]["data"] = "not-an-object"
    with pytest.raises(DoclingRejected, match="invalid cell data"):
        parse_docling_envelope(json.dumps(malformed).encode(), pages)

    malformed = json.loads(_envelope())
    _document(malformed)["tables"][0]["data"]["table_cells"] = [None]
    with pytest.raises(DoclingRejected, match="invalid cell"):
        parse_docling_envelope(json.dumps(malformed).encode(), pages)

    malformed = json.loads(_envelope())
    _document(malformed)["tables"][0]["data"]["table_cells"][0].pop(
        "start_row_offset_idx"
    )
    with pytest.raises(DoclingRejected, match="invalid cell indices"):
        parse_docling_envelope(json.dumps(malformed).encode(), pages)


class _FakeDocling:
    def __init__(self, payload: bytes):
        self.payload = payload

    def parse_pdf(self, _pdf_path, pages, selected_pages):
        assert selected_pages == [1]
        return parse_docling_envelope(self.payload, pages)


class _FailingDocling:
    def parse_pdf(self, _pdf_path, _pages, _selected_pages):
        raise DoclingUnavailable("simulated specialist crash")


def test_i1_degrades_specialist_failure_to_grobid_and_review(
    database: Database, settings: Settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="specialist degradation")),
        filename="degraded.pdf",
        content_type="application/pdf",
        title="Degraded specialist paper",
    )
    PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
                layout_client=_FailingDocling(),
            )
        },
    ).run_once()

    with database.connection() as connection:
        parse_id = connection.execute(
            "SELECT parse_id FROM document_parses WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()[0]
        review_item = connection.execute(
            """
            SELECT object_kind, reason_code, severity, recommended_action, status
            FROM parser_review_items
            WHERE parse_id = ?
            """,
            (parse_id,),
        ).fetchone()
        step = connection.execute(
            """
            SELECT status, artifact_manifest_json
            FROM pipeline_steps
            WHERE run_id = ? AND step_name = 'I1_parse'
            """,
            (registration.run_id,),
        ).fetchone()
        sources = load_evidence_sources(connection, parse_id)

    manifest = json.loads(step["artifact_manifest_json"])
    assert step["status"] == "completed"
    assert manifest["specialist_status"] == "degraded_to_grobid"
    assert manifest["specialist_failure"] == {
        "code": "docling_unavailable",
        "message": "simulated specialist crash",
        "degraded_to": "grobid",
        "routed_pages": [1],
        "requires_review": True,
    }
    assert tuple(review_item) == (
        "document",
        "specialist_degraded_to_grobid",
        "high",
        "retry_extraction",
        "pending",
    )
    assert any(source.source_kind == "table" for source in sources.values())


def test_i1_persists_specialist_outputs_and_falls_back_on_conflicting_table(
    database: Database, settings: Settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="specialist parse")),
        filename="paper.pdf",
        content_type="application/pdf",
        title="Specialist paper",
    )
    handler = I1ParseHandler(
        database,
        settings,
        client=GrobidClient(settings, transport=grobid_transport()),
        layout_client=_FakeDocling(_envelope(value="0.15")),
    )
    PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={"I1_parse": handler},
    ).run_once()

    with database.connection() as connection:
        parse_id = connection.execute(
            "SELECT parse_id FROM document_parses WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()[0]
        tables = connection.execute(
            """
            SELECT pc.parser_name, pt.extraction_status, pt.reconciliation_status
            FROM parsed_tables pt
            JOIN source_regions sr ON sr.source_region_id = pt.source_region_id
            JOIN parser_components pc
              ON pc.parser_component_id = sr.detector_component_id
            WHERE pt.parse_id = ? ORDER BY pc.parser_name
            """,
            (parse_id,),
        ).fetchall()
        components = connection.execute(
            "SELECT parser_name, component_role FROM parser_components WHERE parse_id = ?",
            (parse_id,),
        ).fetchall()
        region_kinds = connection.execute(
            "SELECT region_kind, count(*) FROM source_regions WHERE parse_id = ? GROUP BY region_kind",
            (parse_id,),
        ).fetchall()
        reconciliation = connection.execute(
            "SELECT verdict, policy_version FROM parser_reconciliations WHERE parse_id = ?",
            (parse_id,),
        ).fetchone()
        review_items = connection.execute(
            """
            SELECT object_kind, reason_code, status
            FROM parser_review_items WHERE parse_id = ?
            ORDER BY object_kind, reason_code
            """,
            (parse_id,),
        ).fetchall()
        artifacts = connection.execute(
            "SELECT artifact_kind FROM run_artifacts WHERE run_id = ?",
            (registration.run_id,),
        ).fetchall()
        sources = load_evidence_sources(connection, parse_id)

    assert [tuple(row) for row in tables] == [
        ("grobid", "structured", "material_conflict"),
    ]
    assert ("docling", "layout") in [tuple(row) for row in components]
    assert ("docling", "markdown") in [tuple(row) for row in components]
    assert [tuple(row) for row in region_kinds] == [("formula", 1), ("table", 2)]
    assert tuple(reconciliation) == ("material_conflict", "table-cell-v3")
    assert [tuple(item) for item in review_items] == [
        ("formula", "formula_insufficient", "pending"),
        ("table", "table_material_omission_veto", "pending")
    ]
    assert {row[0] for row in artifacts} >= {
        "grobid_tei",
        "docling_json",
        "machine_markdown",
    }
    assert sum(source.source_kind == "table" for source in sources.values()) == 1


def test_i1_combines_grobid_and_docling_formula_and_figure_regions(
    database: Database, settings: Settings
) -> None:
    specialist_tei = VALID_TEI.replace(
        b"</div>",
        b"""
        <formula coords="1,60,350,180,24">E = mc^2</formula>
        <figure type="chart" coords="1,70,400,300,180">
          <figDesc>Graph 1. Accuracy by condition</figDesc>
        </figure>
        </div>
        """,
        1,
    )
    payload = json.loads(_envelope())
    _add_picture(payload)
    formula = _document(payload)["texts"][1]
    formula["text"] = r"E = mc^{2}"
    formula["prov"][0]["bbox"] = {
        "l": 60,
        "t": 442,
        "r": 240,
        "b": 418,
        "coord_origin": "BOTTOMLEFT",
    }
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="combined specialist parse")),
        filename="combined.pdf",
        content_type="application/pdf",
        title="Combined specialist paper",
    )
    PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(
                    settings, transport=grobid_transport(specialist_tei)
                ),
                layout_client=_FakeDocling(json.dumps(payload).encode()),
            )
        },
    ).run_once()

    with database.connection() as connection:
        regions = connection.execute(
            """
            SELECT pc.parser_name, sr.region_kind, count(*)
            FROM source_regions sr
            JOIN parser_components pc
              ON pc.parser_component_id = sr.detector_component_id
            JOIN document_parses dp ON dp.parse_id = sr.parse_id
            WHERE dp.run_id = ?
            GROUP BY pc.parser_name, sr.region_kind
            ORDER BY pc.parser_name, sr.region_kind
            """,
            (registration.run_id,),
        ).fetchall()
        formula_status = connection.execute(
            """
            SELECT re.extraction_status
            FROM region_extractions re
            JOIN parser_components pc
              ON pc.parser_component_id = re.parser_component_id
            JOIN document_parses dp ON dp.parse_id = re.parse_id
            WHERE dp.run_id = ? AND pc.parser_name = 'docling'
              AND pc.component_role = 'formula'
            """,
            (registration.run_id,),
        ).fetchone()[0]
        formula_reconciliation = connection.execute(
            """
            SELECT verdict, policy_version
            FROM parser_reconciliations pr
            JOIN document_parses dp ON dp.parse_id = pr.parse_id
                WHERE dp.run_id = ? AND policy_version = 'formula-symbol-v4'
            """,
            (registration.run_id,),
        ).fetchone()
        figure_status = connection.execute(
            """
            SELECT re.extraction_status
            FROM region_extractions re
            JOIN parser_components pc
              ON pc.parser_component_id = re.parser_component_id
            JOIN document_parses dp ON dp.parse_id = re.parse_id
            WHERE dp.run_id = ? AND pc.parser_name = 'docling'
              AND pc.component_role = 'layout'
              AND json_extract(re.structured_json, '$.kind') = 'chart'
            """,
            (registration.run_id,),
        ).fetchone()[0]

    assert [tuple(row) for row in regions] == [
        ("docling", "chart", 1),
        ("docling", "formula", 1),
        ("docling", "table", 1),
        ("grobid", "chart", 1),
        ("grobid", "formula", 1),
        ("grobid", "table", 1),
    ]
    assert formula_status == "structured"
    assert figure_status == "partial"
    assert tuple(formula_reconciliation) == (
        "normalized_equivalent",
        "formula-symbol-v4",
    )


def test_docling_enablement_requires_a_long_enough_worker_lease(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        grobid_timeout_seconds=20,
        worker_lease_seconds=100,
        docling_enabled=False,
        docling_timeout_seconds=600,
    )
    assert settings.docling_enabled is False

    two_hour = Settings(
        _env_file=None,
        data_dir=tmp_path,
        grobid_timeout_seconds=20,
        worker_lease_seconds=7500,
        docling_enabled=True,
        docling_timeout_seconds=7260,
        docling_document_timeout_seconds=7200,
    )
    assert two_hour.docling_document_timeout_seconds == 7200

    with pytest.raises(ValueError, match="worker_lease_seconds must exceed docling"):
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            grobid_timeout_seconds=20,
            worker_lease_seconds=100,
            docling_enabled=True,
            docling_timeout_seconds=600,
        )
    with pytest.raises(ValueError, match="document_timeout_seconds must be shorter"):
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            grobid_timeout_seconds=20,
            worker_lease_seconds=1000,
            docling_enabled=True,
            docling_timeout_seconds=600,
            docling_document_timeout_seconds=600,
        )


def test_docling_client_runs_worker_and_validates_bounded_artifact(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf())

    def fake_worker(_script, arguments, **_limits):
        Path(arguments[1]).write_bytes(_envelope())
        return IsolatedResult(returncode=0, stdout=b'{"ok":true}', stderr=b"")

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)
    result = DoclingClient(settings).parse_pdf(
        source, [PageSurface(page=1, width=612, height=792)], [1]
    )

    assert result.tables[0].linearized_text == "Accuracy | 0.95"


def test_docling_client_reuses_one_worker_across_single_page_segments(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf(page_count=2))
    calls: list[tuple[list[int], int]] = []

    def fake_worker(_script, arguments, **_limits):
        selected = json.loads(arguments[6])
        segment_max_pages = int(arguments[11])
        calls.append((selected, segment_max_pages))
        payload = json.loads(_envelope())
        first = payload["segments"][0]
        second = json.loads(json.dumps(first))
        second["page_start"] = 2
        second["page_end"] = 2
        for item in second["document"]["texts"]:
            for provenance in item.get("prov", []):
                provenance["page_no"] = 2
        for table in second["document"]["tables"]:
            for provenance in table.get("prov", []):
                provenance["page_no"] = 2
        payload["segments"] = [first, second]
        payload["execution"] = {
            "resolved_profile": "cuda",
            "formula_resolved_profile": "cpu",
        }
        Path(arguments[1]).write_text(json.dumps(payload), encoding="utf-8")
        return IsolatedResult(
            returncode=0,
            stdout=b'{"ok":true}',
            stderr=b"",
            resource_usage={"wall_seconds": 2.0, "peak_memory_bytes": 100},
        )

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)
    result = DoclingClient(
        settings.model_copy(
            update={
                "docling_execution_profile": "cuda",
                "docling_formula_execution_profile": "cpu",
                "docling_segment_max_pages": 1,
                "docling_worker_batch_max_pages": 2,
            }
        )
    ).parse_pdf(
        source,
        [
            PageSurface(page=1, width=612, height=792),
            PageSurface(page=2, width=612, height=792),
        ],
        [1, 2],
    )

    assert calls == [([1, 2], 1)]
    assert result.routed_pages == [1, 2]
    assert result.resource_usage["segments_completed"] == 2
    assert result.resource_usage["worker_batches_completed"] == 1
    assert result.resource_usage["model_initializations"] == 1
    assert result.resource_usage["wall_seconds"] == 2.0
    assert result.resource_usage["peak_memory_bytes"] == 100


def test_docling_client_persists_raw_segment_before_adaptation(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf())
    artifacts = tmp_path / "raw-segments"

    def fake_worker(_script, arguments, **_limits):
        Path(arguments[1]).write_bytes(b"not-json")
        return IsolatedResult(returncode=0, stdout=b'{"ok":true}', stderr=b"")

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)

    with pytest.raises(DoclingRejected, match="invalid structured JSON"):
        DoclingClient(
            settings.model_copy(update={"docling_segment_max_pages": 1})
        ).parse_pdf(
            source,
            [PageSurface(page=1, width=612, height=792)],
            [1],
            artifact_directory=artifacts,
        )

    assert (artifacts / "pages-1-1-auto.json").read_bytes() == b"not-json"


def test_docling_client_retries_failed_multi_page_segment_one_page_at_a_time(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf())
    artifacts = tmp_path / "raw-segments"
    calls: list[list[int]] = []

    def fake_worker(_script, arguments, **_limits):
        page_group = json.loads(arguments[6])
        calls.append(page_group)
        output = Path(arguments[1])
        if len(page_group) > 1:
            output.write_bytes(b"not-json")
        else:
            payload = json.loads(_envelope())
            page = page_group[0]
            payload["segments"][0]["page_start"] = page
            payload["segments"][0]["page_end"] = page
            for item in _document(payload)["texts"]:
                for provenance in item.get("prov", []):
                    provenance["page_no"] = page
            for table in _document(payload)["tables"]:
                for provenance in table.get("prov", []):
                    provenance["page_no"] = page
            output.write_text(json.dumps(payload), encoding="utf-8")
        return IsolatedResult(returncode=0, stdout=b'{"ok":true}', stderr=b"")

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)
    parsed = DoclingClient(settings).parse_pdf(
        source,
        [
            PageSurface(page=1, width=612, height=792),
            PageSurface(page=2, width=612, height=792),
        ],
        [1, 2],
        artifact_directory=artifacts,
    )

    assert calls == [[1, 2], [1], [2]]
    assert parsed.routed_pages == [1, 2]
    assert parsed.resource_usage["recovery_strategy"] == "single_page_retry"
    assert (
        parsed.item_diagnostics[-1]["reason_code"]
        == "docling_segment_recovery"
    )
    assert (artifacts / "pages-1-2-auto.json").read_bytes() == b"not-json"
    assert (artifacts / "pages-1-1-auto.json").is_file()
    assert (artifacts / "pages-2-2-auto.json").is_file()


def test_docling_client_reuses_checksum_verified_segment_checkpoint(
    monkeypatch,
    database: Database,
    settings: Settings,
    tmp_path: Path,
) -> None:
    source = tmp_path / "paper.pdf"
    payload = make_pdf()
    source.write_bytes(payload)
    registration = UploadService(database, settings).register_pdf(
        BytesIO(payload),
        filename="checkpoint.pdf",
        content_type="application/pdf",
        title="Checkpoint paper",
    )
    calls = 0

    def fake_worker(_script, arguments, **_limits):
        nonlocal calls
        calls += 1
        Path(arguments[1]).write_bytes(_envelope())
        return IsolatedResult(
            returncode=0,
            stdout=b'{"ok":true}',
            stderr=b"",
            resource_usage={"peak_memory_bytes": 1234},
        )

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)
    context = (
        database,
        registration.run_id,
        registration.document_version_id,
        hashlib.sha256(payload).hexdigest(),
    )
    client = DoclingClient(settings)
    first = client.parse_pdf(
        source,
        [PageSurface(page=1, width=612, height=792)],
        [1],
        checkpoint_context=context,
    )
    second = client.parse_pdf(
        source,
        [PageSurface(page=1, width=612, height=792)],
        [1],
        checkpoint_context=context,
    )

    assert calls == 1
    assert first.raw_json == second.raw_json
    with database.connection() as connection:
        checkpoint = connection.execute(
            """
            SELECT status, attempt_count, artifact_sha256, execution_profile
            FROM docling_segment_checkpoints WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
    assert tuple(checkpoint) == (
        "completed",
        1,
        hashlib.sha256(_envelope()).hexdigest(),
        "cpu",
    )


def test_docling_client_recomputes_a_corrupted_segment_checkpoint(
    monkeypatch,
    database: Database,
    settings: Settings,
    tmp_path: Path,
) -> None:
    source = tmp_path / "paper.pdf"
    payload = make_pdf()
    source.write_bytes(payload)
    registration = UploadService(database, settings).register_pdf(
        BytesIO(payload),
        filename="corrupt-checkpoint.pdf",
        content_type="application/pdf",
        title="Corrupt checkpoint paper",
    )
    calls = 0

    def fake_worker(_script, arguments, **_limits):
        nonlocal calls
        calls += 1
        Path(arguments[1]).write_bytes(_envelope())
        return IsolatedResult(returncode=0, stdout=b'{"ok":true}', stderr=b"")

    monkeypatch.setattr("verified_rag.docling.run_isolated_python", fake_worker)
    context = (
        database,
        registration.run_id,
        registration.document_version_id,
        hashlib.sha256(payload).hexdigest(),
    )
    client = DoclingClient(settings)
    client.parse_pdf(
        source,
        [PageSurface(page=1, width=612, height=792)],
        [1],
        checkpoint_context=context,
    )
    with database.connection() as connection:
        checkpoint = connection.execute(
            """
            SELECT artifact_uri FROM docling_segment_checkpoints
            WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
    artifact = settings.data_dir.resolve() / checkpoint["artifact_uri"]
    artifact.write_bytes(b"corrupted")

    recovered = client.parse_pdf(
        source,
        [PageSurface(page=1, width=612, height=792)],
        [1],
        checkpoint_context=context,
    )

    assert calls == 2
    assert json.loads(recovered.raw_json)["segments"]
    with database.connection() as connection:
        checkpoint = connection.execute(
            """
            SELECT status, attempt_count, artifact_sha256
            FROM docling_segment_checkpoints WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
    assert tuple(checkpoint) == (
        "completed",
        2,
        hashlib.sha256(_envelope()).hexdigest(),
    )


def test_docling_client_reports_missing_optional_dependency(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf())
    monkeypatch.setattr(
        "verified_rag.docling.run_isolated_python",
        lambda *_args, **_kwargs: IsolatedResult(
            returncode=78,
            stdout=b"",
            stderr=b"install the layout extra",
        ),
    )

    with pytest.raises(DoclingRejected, match="install the layout extra"):
        DoclingClient(settings).parse_pdf(
            source, [PageSurface(page=1, width=612, height=792)], [1]
        )


def test_docling_client_rejects_a_missing_worker_artifact(
    monkeypatch, settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(make_pdf())
    monkeypatch.setattr(
        "verified_rag.docling.run_isolated_python",
        lambda *_args, **_kwargs: IsolatedResult(
            returncode=0,
            stdout=b'{"ok":true}',
            stderr=b"",
        ),
    )

    with pytest.raises(DoclingRejected, match="bounded structured artifact"):
        DoclingClient(settings).parse_pdf(
            source, [PageSurface(page=1, width=612, height=792)], [1]
        )
