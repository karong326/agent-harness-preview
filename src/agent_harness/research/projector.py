"""只将已验收且经内容指纹核验的采购任务投影为研究记录。本模块是Harness工作区与PostgreSQL之间的边界：读取权威账本和产物目录，确认任务成功、报告及来源文件完整未变，随后构建有界ResearchProjection供事务仓储写入。完整网页正文留在工作区，数据库只接收来源元数据与已选原文。会话服务在任务终态成功后调用；恢复后可重试投影，不重跑工具或改变任务状态。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from jsonschema import Draft202012Validator

from agent_harness.conversations.capabilities import COMPARISON_SCHEMA, PURCHASE_SCHEMA
from agent_harness.research.repository import (
    EvidenceProjection,
    PriceProjection,
    ProductCandidateProjection,
    PurchaseReportProjection,
    ResearchProjection,
)


PURCHASE_REPORT_PATHS = ("purchase-list.json", "purchase-report.md", "purchase-report.html")
COMPARISON_REPORT_PATHS = ("comparison-list.json", "comparison-report.md", "comparison-report.html")


class ResearchValidationError(ValueError):
    '已成功的 Harness 运行无法安全转换为研究历史记录。'


class ResearchProjector:
    '加载已通过验收的运行，将经核验且大小受限的投影交给仓储。'

    def __init__(self, harness, repository):
        self.harness = harness
        self.repository = repository

    async def project_succeeded_run(self, user_id, conversation_id, turn_id, run_id: str) -> str:
        '持久化已核实的报告，返回本次调用是新建还是重放。'
        run = self._owned_run(user_id, run_id)
        checks = run.get('task', {}).get('checks')
        if checks is not None:
            declared = {item.get('path') for item in checks}
            if not declared.intersection((*PURCHASE_REPORT_PATHS, *COMPARISON_REPORT_PATHS)):
                return 'not_applicable'
        existing = await self._already_projected(user_id, conversation_id, run_id)
        if existing:
            return "already_projected"
        projection = self.load_attested(run_id, run)
        await self.repository.project(user_id, conversation_id, turn_id, projection)
        return "projected"

    def _owned_run(self, user_id, run_id: str) -> dict[str, Any]:
        '向用户展示运行前，要求账本中的权威归属信息通过校验。'
        run = self.harness.ledger.run(run_id)
        if not isinstance(run, dict) or run.get("user_id") is None or str(run["user_id"]) != str(user_id):
            raise ResearchValidationError('运行归属信息缺失，或与已认证用户不一致')
        return run

    async def _already_projected(self, user_id, conversation_id, run_id: str) -> bool:
        '使用现有按所属用户过滤的仓储读取接口，不新增读取 API。'
        list_tasks = getattr(self.repository, "list_tasks", None)
        if list_tasks is None:
            return False
        tasks = await list_tasks(user_id, conversation_id)
        return any(getattr(task, "run_id", None) == run_id for task in tasks)

    def load_attested(self, run_id: str, run: dict[str, Any] | None = None) -> ResearchProjection:
        '仅根据产物核验记录覆盖的当前文件构建投影。'
        inspected = self.harness.inspect(run_id)
        if inspected.get("status") != "succeeded":
            raise ResearchValidationError('仅成功完成的运行可以生成投影')
        workspace = Path(self.harness.ledger.artifact_root(run_id))
        attested = self._latest_attestation(run_id)
        artifact_paths = self._attested_paths(workspace, attested["artifacts"])
        try:
            task = (run or self.harness.ledger.run(run_id))["task"]
            if set(PURCHASE_REPORT_PATHS).issubset(artifact_paths):
                files = self._required_report_files(artifact_paths, PURCHASE_REPORT_PATHS)
                purchase = self._load_purchase_list(files["purchase-list.json"])
                sources = self._load_sources(workspace, attested, purchase["items"])
                return self._to_projection(run_id, task, purchase, files, sources)
            if set(COMPARISON_REPORT_PATHS).issubset(artifact_paths):
                files = self._required_report_files(artifact_paths, COMPARISON_REPORT_PATHS)
                comparison = self._load_comparison_list(files["comparison-list.json"])
                sources = self._load_sources(workspace, attested, comparison["candidates"])
                return self._comparison_projection(run_id, task, comparison, files, sources)
            raise ResearchValidationError('产物核验记录中没有受支持的研究报告')
        except ResearchValidationError:
            raise
        except (KeyError, TypeError, ValidationError, ValueError) as exc:
            raise ResearchValidationError('采购报告的结构化数据无效') from exc

    def _latest_attestation(self, run_id: str) -> dict[str, Any]:
        targeted_read = getattr(self.harness.ledger, "latest_event_of_kind", None)
        if callable(targeted_read):
            latest = targeted_read(run_id, "artifact_attested")
        else:
            latest = self._latest_attestation_pagewise(run_id)
        if latest is None:
            raise ResearchValidationError('采购报告缺少产物核验记录')
        receipt = latest.get("data", {})
        if not isinstance(receipt.get("artifacts"), list) or not isinstance(receipt.get("sources"), list):
            raise ResearchValidationError('产物核验记录格式无效')
        return receipt

    def _latest_attestation_pagewise(self, run_id: str) -> dict[str, Any] | None:
        '兼容账本测试替身的回退方式：分批限量读取，以最新回执为准。'
        after, latest = 0, None
        while True:
            batch = self.harness.ledger.events(run_id, after=after, limit=1000)
            if not batch:
                return latest
            for event in batch:
                if event.get("type") == "artifact_attested":
                    latest = event
            after = batch[-1]["id"]
            if len(batch) < 1000:
                return latest

    def _required_report_files(self, artifact_by_path: dict[str, Path], paths: tuple[str, ...]) -> dict[str, Path]:
        missing = set(paths) - set(artifact_by_path)
        if missing:
            raise ResearchValidationError('产物核验记录缺少必需的研究报告')
        return {path: artifact_by_path[path] for path in paths}

    def _attested_paths(self, workspace: Path, entries: list[Any]) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not isinstance(entry.get("sha256"), str):
                raise ResearchValidationError('产物核验记录格式无效')
            relative = entry["path"]
            path = (workspace / relative).resolve()
            if workspace.resolve() not in path.parents or not path.is_file():
                raise ResearchValidationError('已核验的产物缺失')
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ResearchValidationError('已核验产物的内容哈希不匹配')
            paths[relative] = path
        return paths

    def _load_purchase_list(self, path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ResearchValidationError('purchase-list.json 不是有效的 JSON') from exc
        if not isinstance(value, dict) or value.get("status") != "research_only":
            raise ResearchValidationError('purchase-list.json 的状态无效')
        if errors := list(Draft202012Validator(PURCHASE_SCHEMA).iter_errors(value)):
            raise ResearchValidationError('purchase-list.json 未通过能力结构约束校验')
        if not isinstance(value.get("warning"), str) or not value["warning"].strip():
            raise ResearchValidationError('purchase-list.json 缺少警示说明')
        items = value.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 20 or not all(isinstance(item, dict) for item in items):
            raise ResearchValidationError('purchase-list.json 包含无效条目')
        return value

    def _load_comparison_list(self, path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ResearchValidationError('comparison-list.json 不是有效的 JSON') from exc
        if not isinstance(value, dict) or value.get("status") != "research_only":
            raise ResearchValidationError('comparison-list.json 的状态无效')
        if errors := list(Draft202012Validator(COMPARISON_SCHEMA).iter_errors(value)):
            raise ResearchValidationError('comparison-list.json 未通过能力结构约束校验')
        if not isinstance(value.get("warning"), str) or not value["warning"].strip():
            raise ResearchValidationError('comparison-list.json 缺少警示说明')
        candidates = value.get("candidates")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 10 or not all(isinstance(item, dict) for item in candidates):
            raise ResearchValidationError('comparison-list.json 包含无效候选项')
        return value

    def _load_sources(self, workspace: Path, receipt: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        source_paths = self._attested_paths(workspace, receipt["sources"])
        needed = {item.get("evidence_id") for item in items}
        if not all(isinstance(value, str) and value for value in needed):
            raise ResearchValidationError('研究报告候选项缺少证据 ID')
        loaded: dict[str, dict[str, Any]] = {}
        for relative, path in source_paths.items():
            if not relative.startswith(".evidence/web/"):
                continue
            try:
                source = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ResearchValidationError('已核验的证据不是有效的 JSON') from exc
            evidence_id = source.get("evidence_id")
            if evidence_id in needed:
                # 不保留 source["text"] 或其他未限制大小的文档字段。
                loaded[evidence_id] = {key: source.get(key) for key in (
                    "evidence_id", "requested_url", "url", "status", "title", "observed_at", "reading_limitations"
                )} | {"workspace_path": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        if needed - set(loaded):
            raise ResearchValidationError('研究报告引用了未经核验的证据')
        return loaded

    @staticmethod
    def _parse_time(value: object) -> datetime:
        if not isinstance(value, str):
            raise ValueError('缺少时间戳')
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError('时间戳缺少时区')
        return parsed

    def _to_projection(self, run_id, task, purchase, files, sources) -> ResearchProjection:
        items = purchase["items"]
        evidence_sources = []
        for source in sources.values():
            evidence_sources.append(EvidenceProjection(
                evidence_id=source["evidence_id"], requested_url=source.get("requested_url") or source["url"],
                final_url=source["url"], source_status=source["status"], page_title=source.get("title"),
                observed_at=self._parse_time(source["observed_at"]), workspace_path=source["workspace_path"],
                sha256=source["sha256"], excerpt=next(item["quote"] for item in items if item["evidence_id"] == source["evidence_id"]),
                reading_limitations=source.get("reading_limitations") or [],
            ))
        candidates = []
        for ordinal, item in enumerate(items):
            source = sources[item["evidence_id"]]
            price = []
            if item.get("unit_price") is not None:
                price.append(PriceProjection(
                    amount=Decimal(str(item["unit_price"])), currency=item["currency"],
                    price_status=item["price_status"], conditions={"conditions": item.get("conditions", [])},
                    observed_at=self._parse_time(item["observed_at"]),
                ))
            candidates.append(ProductCandidateProjection(
                evidence_id=item["evidence_id"], title=item["title"],
                attributes={"specification": item["specification"]}, decision="included", reason=item["reason"],
                source_quote=item["quote"], quantity=item["quantity"], ordinal=ordinal, prices=price,
            ))
        generated_at = self._parse_time(purchase.get("generated_at"))
        hashes = {name: hashlib.sha256(files[name].read_bytes()).hexdigest() for name in PURCHASE_REPORT_PATHS}
        report = PurchaseReportProjection(
            json_path="purchase-list.json", json_sha256=hashes["purchase-list.json"],
            markdown_path="purchase-report.md", markdown_sha256=hashes["purchase-report.md"],
            html_path="purchase-report.html", html_sha256=hashes["purchase-report.html"],
            report_status=purchase["status"], warning=purchase["warning"], generated_at=generated_at,
            schema_version="1", version=1,
        )
        return ResearchProjection(
            run_id=run_id, query=str(task.get("objective", '采购研究')),
            requested_quantity=max(item["quantity"] for item in items), status=purchase["status"],
            completed_at=generated_at, evidence_sources=evidence_sources, candidates=candidates, reports=[report],
        )

    def _comparison_projection(self, run_id, task, comparison, files, sources) -> ResearchProjection:
        '投影每项比较决策，包括已排除和未核实的记录。'
        rows = comparison["candidates"]
        evidence_sources = [EvidenceProjection(
            evidence_id=source["evidence_id"], requested_url=source.get("requested_url") or source["url"],
            final_url=source["url"], source_status=source["status"], page_title=source.get("title"),
            observed_at=self._parse_time(source["observed_at"]), workspace_path=source["workspace_path"],
            sha256=source["sha256"], excerpt=next(row["quote"] for row in rows if row["evidence_id"] == source["evidence_id"]),
            reading_limitations=source.get("reading_limitations") or [],
        ) for source in sources.values()]
        candidates = []
        for ordinal, row in enumerate(rows):
            price = [PriceProjection(
                amount=Decimal(str(row["unit_price"])), currency=row["currency"],
                price_status="page_displayed", conditions={}, observed_at=self._parse_time(row["observed_at"]),
            )]
            candidates.append(ProductCandidateProjection(
                evidence_id=row["evidence_id"], title=row["title"],
                attributes={"specification": row.get("specification", ""), **row.get("attributes", {})},
                decision=row["status"], reason="；".join(row.get("reasons", [])) or "符合已提供的硬约束",
                source_quote=row["quote"], quantity=row.get("quantity", 1), ordinal=ordinal, prices=price,
            ))
        generated_at = self._parse_time(comparison.get("generated_at"))
        hashes = {name: hashlib.sha256(files[name].read_bytes()).hexdigest() for name in COMPARISON_REPORT_PATHS}
        report = PurchaseReportProjection(
            json_path="comparison-list.json", json_sha256=hashes["comparison-list.json"],
            markdown_path="comparison-report.md", markdown_sha256=hashes["comparison-report.md"],
            html_path="comparison-report.html", html_sha256=hashes["comparison-report.html"],
            report_status=comparison["status"], warning=comparison["warning"], generated_at=generated_at,
            schema_version="comparison-list/v1", version=1,
        )
        request = comparison.get("request") or {}
        return ResearchProjection(
            run_id=run_id, query=str(task.get("objective", request.get("query", '产品比较'))),
            requested_quantity=int(request.get("quantity", 1)), status=comparison["status"], completed_at=generated_at,
            evidence_sources=evidence_sources, candidates=candidates, reports=[report],
        )
