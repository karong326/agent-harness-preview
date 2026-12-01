"""根据经内容指纹核验的详情页证据生成确定性的比较结论。"""
from __future__ import annotations

import html
import json
from decimal import Decimal, InvalidOperation

from agent_harness.research.comparison import ComparisonCandidate, ComparisonRequest, compare_candidates
from agent_harness.research.evidence import EvidenceStore
from agent_harness.infrastructure.storage import now


_EVIDENCE_KEYS = {"evidence_id", "url", "quote", "specification", "unit_price", "currency"}
_WARNING = "页面显示价和比较结论仅基于已记录证据，不是结算承诺；库存、优惠、运费和购买资格仍需逐项确认。"


class ComparisonReportStore:
    """当前任务的比较产物工具；本类不浏览网页，也不执行搜索。"""

    def __init__(self, context):
        self.context = context
        self.evidence = EvidenceStore(context)

    @staticmethod
    def _evidence_fields(candidate: ComparisonCandidate) -> dict[str, str]:
        fields = {key: candidate.attributes.get(key, "") for key in _EVIDENCE_KEYS}
        missing = sorted(key for key, value in fields.items() if not value)
        if missing:
            raise ValueError(f"比较候选缺少证据字段：{', '.join(missing)}")
        return fields

    def _checked_row(
        self,
        candidate: ComparisonCandidate,
        decision,
        frozen_observations: dict[str, dict],
    ) -> dict:
        fields = self._evidence_fields(candidate)
        try:
            price = Decimal(fields["unit_price"])
        except InvalidOperation as exc:
            raise ValueError("unit_price必须为十进制数字字符串") from exc
        source, quote = self.evidence.validate_report_evidence(
            evidence_id=fields["evidence_id"], url=fields["url"], quote=fields["quote"],
            title=candidate.title, specification=fields["specification"],
            unit_price=price, currency=fields["currency"].upper(), normalized_claim=True,
        )
        requested_url = source.get("requested_url") or source["url"]
        if frozen_observations:
            latest = frozen_observations.get(requested_url)
            if latest is None:
                raise ValueError("比较证据必须使用冻结候选链接之一")
            if latest["evidence_id"] != fields["evidence_id"]:
                raise ValueError("请使用该冻结候选来源最新的可读证据")
        return {
            "title": candidate.title, "status": decision.status, "reasons": decision.reasons,
            "matched_preferences": decision.matched_preferences,
            "attributes": {key: value for key, value in candidate.attributes.items() if key not in _EVIDENCE_KEYS},
            "evidence_id": fields["evidence_id"], "url": source["url"], "quote": quote,
            "specification": fields["specification"], "unit_price": fields["unit_price"],
            "currency": fields["currency"].upper(), "quantity": 1,
            "observed_at": source["observed_at"], "evidence_path": source["path"],
            "evidence_sha256": source["sha256"],
        }

    def write(self, request: ComparisonRequest, candidates: list[ComparisonCandidate]) -> dict:
        candidates = [candidate if isinstance(candidate, ComparisonCandidate) else ComparisonCandidate.model_validate(candidate)
                      for candidate in candidates]
        decisions = compare_candidates(request, candidates)
        frozen_observations = self.evidence._candidate_observations()
        rows = [
            self._checked_row(decision.candidate, decision, frozen_observations)
            for decision in decisions
        ]
        included = [row for row in rows if row["status"] == "included"]
        recommendation = included[0] if included else None
        data = {"generated_at": now(), "status": "research_only", "warning": _WARNING,
                "request": request.model_dump(mode="json"), "recommendation": recommendation,
                "candidates": rows}
        markdown = ["# 商品比较报告", "", _WARNING, "",
                    "## 推荐" if recommendation else "## 推荐", ""]
        markdown.append(recommendation["title"] if recommendation else "没有可推荐项；所有候选均不符合硬约束或仍待核实。")
        cards = [f"<h1>商品比较报告</h1><p>{html.escape(_WARNING)}</p>",
                 f"<h2>推荐</h2><p>{html.escape(recommendation['title']) if recommendation else '没有可推荐项；所有候选均不符合硬约束或仍待核实。'}</p>"]
        for index, row in enumerate(rows, 1):
            details = [f"状态：{row['status']}", f"规格：{row['specification']}",
                       f"页面单价：{row['unit_price']} {row['currency']}", f"原文证据：{row['quote']}",
                       f"采集时间：{row['observed_at']}"]
            if row["reasons"]:
                details.append("原因：" + "；".join(row["reasons"]))
            markdown.extend([f"## {index}. {row['title']}（{row['status']}）", "", row["url"], "", *details, ""])
            cards.append("<section><h2>" + html.escape(f"{index}. {row['title']}（{row['status']}）") + "</h2>" +
                         "".join(f"<p>{html.escape(detail)}</p>" for detail in details) +
                         f'<a href="{html.escape(row["url"], quote=True)}" target="_blank" rel="noopener noreferrer">查看证据页面 ↗</a></section>')
        page = ("<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\"><title>商品比较报告</title>"
                "<style>body{font:16px/1.7 sans-serif;max-width:960px;margin:40px auto;padding:0 20px}section{border-top:1px solid #ddd;padding:16px 0}p{overflow-wrap:anywhere}</style>" +
                "".join(cards) + "</html>")
        artifacts = [
            self.context.workspace.write("comparison-list.json", json.dumps(data, ensure_ascii=False, indent=2)),
            self.context.workspace.write("comparison-report.md", "\n".join(markdown)),
            self.context.workspace.write("comparison-report.html", page),
        ]
        sources = [{"path": row["evidence_path"], "sha256": row["evidence_sha256"]} for row in rows]
        self.context.ledger.emit(self.context.run_id, "comparison_report", candidates=len(rows), artifacts=artifacts, status="research_only")
        self.context.ledger.emit(self.context.run_id, "artifact_attested", artifacts=artifacts, sources=sources)
        return {"status": "research_only", "warning": _WARNING, "artifacts": artifacts}
