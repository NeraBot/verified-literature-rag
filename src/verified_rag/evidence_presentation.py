from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from verified_rag.config import canonical_json
from verified_rag.db import utc_now

EVIDENCE_PRESENTATION_POLICY = "evidence-presentation-v1"
_SPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_YEAR_RE = re.compile(r"\b(?:18|19|20)\d{2}[a-z]?\b", re.IGNORECASE)
_NUMBERED_OBJECT_RE = re.compile(
    r"^\s*(table|figure|fig\.?|chart|equation|algorithm)\s*([A-Za-z0-9.:-]+)"
    r"\s*[:.-]?\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class EvidencePresentation:
    card_title: str
    description: str | None
    description_method: str
    answer_eligibility: str
    eligibility_reason: str
    duplicate_of_evidence_object_id: str | None
    support_evidence_ids: list[str]
    validation_status: str
    policy_version: str = EVIDENCE_PRESENTATION_POLICY

    def public(self) -> dict[str, object]:
        return {
            "card_title": self.card_title,
            "description": self.description,
            "description_method": self.description_method,
            "answer_eligibility": self.answer_eligibility,
            "eligibility_reason": self.eligibility_reason,
            "duplicate_of_evidence_object_id": (
                self.duplicate_of_evidence_object_id
            ),
            "support_evidence_ids": self.support_evidence_ids,
            "presentation_validation_status": self.validation_status,
            "presentation_policy_version": self.policy_version,
        }


class EvidencePresentationService:
    """Derive navigation and answer eligibility without mutating evidence."""

    def sync_active(self, connection: sqlite3.Connection) -> dict[str, int]:
        rows = connection.execute(
            """
            SELECT current.*
            FROM current_evidence_objects current
            JOIN papers paper ON paper.paper_id = current.paper_id
            WHERE paper.status = 'active'
              AND paper.active_run_id = current.run_id
            ORDER BY current.paper_id,
                     CASE current.verification_state
                       WHEN 'accepted' THEN 0 ELSE 1 END,
                     CASE WHEN current.page_start IS NULL THEN 1 ELSE 0 END,
                     current.page_start,
                     current.evidence_object_id
            """
        ).fetchall()
        return self._sync_rows(connection, rows)

    def sync_extraction(
        self, connection: sqlite3.Connection, extraction_id: str
    ) -> dict[str, int]:
        rows = connection.execute(
            """
            SELECT * FROM current_evidence_objects
            WHERE extraction_id = ?
            ORDER BY paper_id,
                     CASE verification_state
                       WHEN 'accepted' THEN 0 ELSE 1 END,
                     CASE WHEN page_start IS NULL THEN 1 ELSE 0 END,
                     page_start, evidence_object_id
            """,
            (extraction_id,),
        ).fetchall()
        return self._sync_rows(connection, rows)

    def _sync_rows(
        self,
        connection: sqlite3.Connection,
        rows: list[sqlite3.Row],
    ) -> dict[str, int]:
        timestamp = utc_now()
        canonical_by_content: dict[tuple[str, str, str], str] = {}
        counts: dict[str, int] = {}
        items = [dict(row) for row in rows]
        eligibility_rank = {
            "answer_eligible": 0,
            "context_only": 1,
            "bibliography": 2,
            "needs_review": 3,
            "excluded_fragment": 4,
        }
        items.sort(
            key=lambda item: (
                str(item["paper_id"]),
                eligibility_rank.get(
                    self.derive(item).answer_eligibility,
                    5,
                ),
                self._positive_int(item.get("page_start")) or 999999,
                str(item["evidence_object_id"]),
            )
        )
        for item in items:
            key = (
                str(item["paper_id"]),
                str(item["object_kind"]),
                self._normalized(str(item["display_text"])).casefold(),
            )
            duplicate_of = canonical_by_content.get(key)
            presentation = self.derive(item, duplicate_of=duplicate_of)
            if duplicate_of is None and (
                presentation.answer_eligibility != "excluded_fragment"
                or presentation.eligibility_reason != "low_information_fragment"
            ):
                canonical_by_content[key] = str(item["evidence_object_id"])
            connection.execute(
                """
                INSERT INTO evidence_navigation_metadata (
                  evidence_object_id, card_title, description,
                  description_method, answer_eligibility,
                  eligibility_reason, duplicate_of_evidence_object_id,
                  support_evidence_ids_json, validation_status,
                  policy_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_object_id) DO UPDATE SET
                  card_title = excluded.card_title,
                  description = excluded.description,
                  description_method = excluded.description_method,
                  answer_eligibility = excluded.answer_eligibility,
                  eligibility_reason = excluded.eligibility_reason,
                  duplicate_of_evidence_object_id =
                    excluded.duplicate_of_evidence_object_id,
                  support_evidence_ids_json =
                    excluded.support_evidence_ids_json,
                  validation_status = excluded.validation_status,
                  policy_version = excluded.policy_version,
                  updated_at = excluded.updated_at
                """,
                (
                    item["evidence_object_id"],
                    presentation.card_title,
                    presentation.description,
                    presentation.description_method,
                    presentation.answer_eligibility,
                    presentation.eligibility_reason,
                    presentation.duplicate_of_evidence_object_id,
                    canonical_json(presentation.support_evidence_ids),
                    presentation.validation_status,
                    presentation.policy_version,
                    timestamp,
                    timestamp,
                ),
            )
            counts[presentation.answer_eligibility] = (
                counts.get(presentation.answer_eligibility, 0) + 1
            )
        return counts

    @classmethod
    def derive(
        cls,
        item: Mapping[str, Any],
        *,
        duplicate_of: str | None = None,
    ) -> EvidencePresentation:
        text = cls._normalized(str(item.get("display_text") or ""))
        kind = str(item.get("object_kind") or "prose").casefold()
        verification = str(item.get("verification_state") or "accepted")
        page_start = cls._positive_int(item.get("page_start"))
        bbox = cls._json_value(item.get("bbox"), item.get("bbox_json"), [])
        payload = cls._json_value(
            item.get("canonical_payload"),
            item.get("canonical_payload_json"),
            {},
        )
        section = cls._section(payload)
        title = cls._card_title(
            kind=kind,
            text=text,
            section=section,
            page_start=page_start,
        )

        if verification == "needs_review":
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="needs_review",
                eligibility_reason=f"verification_{verification}",
                duplicate_of_evidence_object_id=duplicate_of,
                support_evidence_ids=[],
                validation_status="needs_review",
            )
        if verification != "accepted":
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="excluded_fragment",
                eligibility_reason=f"verification_{verification}",
                duplicate_of_evidence_object_id=duplicate_of,
                support_evidence_ids=[],
                validation_status="rejected",
            )
        if cls._is_low_information(text, kind=kind):
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="excluded_fragment",
                eligibility_reason="low_information_fragment",
                duplicate_of_evidence_object_id=duplicate_of,
                support_evidence_ids=[],
                validation_status="rejected",
            )
        if kind == "note" and page_start is None:
            return EvidencePresentation(
                card_title=cls._reference_title(text),
                description=None,
                description_method="omitted",
                answer_eligibility="bibliography",
                eligibility_reason="unanchored_parser_note",
                duplicate_of_evidence_object_id=duplicate_of,
                support_evidence_ids=[],
                validation_status="deterministic_passed",
            )
        if duplicate_of is not None:
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="excluded_fragment",
                eligibility_reason="exact_same_paper_duplicate",
                duplicate_of_evidence_object_id=duplicate_of,
                support_evidence_ids=[],
                validation_status="rejected",
            )
        if cls._is_heading(payload):
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="context_only",
                eligibility_reason="structural_heading",
                duplicate_of_evidence_object_id=None,
                support_evidence_ids=[],
                validation_status="deterministic_passed",
            )
        if section.casefold() == "document metadata":
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="context_only",
                eligibility_reason="document_metadata",
                duplicate_of_evidence_object_id=None,
                support_evidence_ids=[],
                validation_status="deterministic_passed",
            )
        if page_start is None:
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="context_only",
                eligibility_reason="missing_page_anchor",
                duplicate_of_evidence_object_id=None,
                support_evidence_ids=[],
                validation_status="needs_review",
            )
        if not cls.usable_boxes(bbox, page_start=page_start):
            return EvidencePresentation(
                card_title=title,
                description=None,
                description_method="omitted",
                answer_eligibility="context_only",
                eligibility_reason="missing_coordinate_anchor",
                duplicate_of_evidence_object_id=None,
                support_evidence_ids=[],
                validation_status="needs_review",
            )
        return EvidencePresentation(
            card_title=title,
            description=None,
            description_method="omitted",
            answer_eligibility="answer_eligible",
            eligibility_reason="page_and_coordinate_anchored",
            duplicate_of_evidence_object_id=None,
            support_evidence_ids=[],
            validation_status="deterministic_passed",
        )

    @classmethod
    def decorate(cls, item: dict[str, object]) -> dict[str, object]:
        if item.get("card_title") and item.get("answer_eligibility"):
            result = dict(item)
            support = result.pop("support_evidence_ids_json", None)
            result["support_evidence_ids"] = cls._json_value(
                result.get("support_evidence_ids"), support, []
            )
            result["presentation_validation_status"] = result.pop(
                "navigation_validation_status",
                result.get("presentation_validation_status"),
            )
            result["presentation_policy_version"] = result.pop(
                "navigation_policy_version",
                result.get("presentation_policy_version"),
            )
            return result
        return {**item, **cls.derive(item).public()}

    @staticmethod
    def usable_boxes(value: object, *, page_start: int | None = None) -> bool:
        if not isinstance(value, list):
            return False
        for box in value:
            if not isinstance(box, dict):
                continue
            try:
                page = int(box.get("page") or page_start or 0)
                width = float(box["width"])
                height = float(box["height"])
                float(box["x"])
                float(box["y"])
            except (KeyError, TypeError, ValueError):
                continue
            if page > 0 and width > 0 and height > 0:
                return True
        return False

    @classmethod
    def _card_title(
        cls,
        *,
        kind: str,
        text: str,
        section: str,
        page_start: int | None,
    ) -> str:
        numbered = _NUMBERED_OBJECT_RE.match(text)
        if numbered:
            label_kind = numbered.group(1).replace(".", "").title()
            label = f"{label_kind} {numbered.group(2).rstrip(':.-')}"
            subject = cls._subject(numbered.group(3))
            return f"{label} · {subject}" if subject else label
        role = cls._role(kind, section)
        subject = cls._subject(section)
        if subject and subject.casefold() != role.casefold():
            return f"{role} · {subject}"
        if page_start is not None:
            return f"{role} · Page {page_start}"
        return f"{role} · Document-level source"

    @classmethod
    def _reference_title(cls, text: str) -> str:
        year = _YEAR_RE.search(text)
        lead = text.split(".", 1)[0].strip(" ,;:-")
        lead = cls._subject(lead, limit=54)
        if lead and year:
            return f"Reference · {lead} ({year.group(0)})"
        if lead:
            return f"Reference · {lead}"
        return "Reference · Unlocated bibliography entry"

    @staticmethod
    def _role(kind: str, section: str) -> str:
        if kind in {"table", "figure", "chart", "formula", "algorithm", "footnote"}:
            return kind.title()
        lowered = section.casefold()
        profiles = (
            ("Limitation", ("limitation", "threat", "caveat")),
            ("Result", ("result", "finding", "analysis")),
            ("Experiment", ("experiment", "evaluation", "benchmark")),
            ("Dataset", ("dataset", "data set", "corpus", "data")),
            ("Method", ("method", "approach", "model", "architecture", "training")),
            ("Conclusion", ("conclusion", "discussion")),
            ("Background", ("background", "related work")),
            ("Overview", ("abstract", "introduction", "overview")),
            ("Metadata", ("document metadata",)),
        )
        for role, terms in profiles:
            if any(term in lowered for term in terms):
                return role
        return "Prose"

    @classmethod
    def _is_low_information(cls, text: str, *, kind: str) -> bool:
        if not text or not _TOKEN_RE.search(text):
            return True
        if text in {"...", "…", "..", "."}:
            return True
        if kind in {"formula", "table", "figure", "chart"}:
            return False
        tokens = _TOKEN_RE.findall(text)
        if len(tokens) <= 2 and len(text) < 32:
            return True
        generic = {
            "arxiv preprint",
            "technical report",
            "tech report",
            "long papers",
            "long papers)",
            "short papers)",
            "long and short papers)",
            "curran associates inc",
            "association for computational linguistics",
        }
        normalized = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
        return normalized in generic

    @staticmethod
    def _is_heading(payload: object) -> bool:
        if not isinstance(payload, dict):
            return False
        structure = payload.get("structure")
        if not isinstance(structure, dict):
            return False
        return str(structure.get("block_kind") or "").casefold() in {
            "heading",
            "section_heading",
            "title",
        }

    @classmethod
    def _section(cls, payload: object) -> str:
        if not isinstance(payload, dict):
            return ""
        section = cls._normalized(str(payload.get("section") or ""))
        if section:
            return section
        structure = payload.get("structure")
        if isinstance(structure, dict):
            path = structure.get("section_path")
            if isinstance(path, list):
                for value in reversed(path):
                    section = cls._normalized(str(value))
                    if section:
                        return section
        return ""

    @classmethod
    def _subject(cls, value: str, *, limit: int = 82) -> str:
        text = cls._normalized(value).strip(" .,:;-")
        if not text:
            return ""
        sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
        if len(sentence) <= limit:
            return sentence
        shortened = sentence[: limit + 1].rsplit(" ", 1)[0].rstrip(" .,:;-")
        return f"{shortened}…"

    @staticmethod
    def _normalized(value: str) -> str:
        return _SPACE_RE.sub(" ", value).strip()

    @staticmethod
    def _positive_int(value: object) -> int | None:
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    @staticmethod
    def _json_value(primary: object, encoded: object, default: object) -> Any:
        if isinstance(primary, (dict, list)):
            return primary
        if isinstance(encoded, (dict, list)):
            return encoded
        if isinstance(encoded, str):
            try:
                return json.loads(encoded)
            except json.JSONDecodeError:
                return default
        return default
