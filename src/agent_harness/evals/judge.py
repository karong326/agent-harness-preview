'可选独立评审，具有明确的未评分与校准状态。'

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import Field

from agent_harness.tasks.contracts import Strict
from agent_harness.evals.contracts import EvalCase
from agent_harness.evals.runner import TrialSnapshot


class JudgeResponse(Strict):
    criterion: str
    score: int = Field(ge=0, le=4)
    passed: bool
    rationale: str = Field(max_length=2000)
    supporting_evidence_ids: list[int] = Field(default_factory=list)
    uncertainty: Literal['low', 'medium', 'high']


@dataclass(frozen=True)
class JudgeScore:
    case_id: str
    trial_index: int
    status: str
    criterion: str | None
    score: int | None
    passed: bool | None
    rationale: str
    supporting_evidence_ids: tuple[int, ...]
    uncertainty: str | None
    rubric_id: str


@dataclass(frozen=True)
class CalibrationReport:
    status: str
    n: int
    exact_agreement: float | None
    disagreements: tuple[dict, ...]


def judge_trial(case: EvalCase, trial: TrialSnapshot, rubric: dict,
                model: Callable[[dict], dict] | None) -> JudgeScore:
    rubric_id = str(rubric['id'])
    if model is None:
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          '评审已禁用', (), None, rubric_id)
    material = trial.judge_material or {}
    if not material.get('objective') or not material.get('artifact_excerpts'):
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          '缺少受限任务与产物证据', (), None, rubric_id)
    # 仅传入有界且脱敏的固定测试摘录与结构证据。
    # 不传入原始页面正文、工具参数、凭证、用户 ID 或被评测模型身份。
    payload = {'rubric_id': rubric_id, 'case_id': case.case_id,
               'task_summary': material['objective'],
               'artifact_excerpts': material['artifact_excerpts'][:3],
               'evidence_excerpts': material.get('evidence_excerpts', [])[:3],
               'checks': material.get('checks', [])[-50:],
               'check_kinds': [check.kind for check in case.task.checks],
               'artifacts': [{'path': artifact['path'], 'sha256': artifact.get('sha256')}
                             for artifact in trial.artifacts[:20] if not artifact['path'].startswith('.harness/')],
               'event_ids': [event['id'] for event in trial.events[:100]
                             if event['type'] in {'check_result', 'artifact_attested', 'web_evidence'}]}
    try:
        result = JudgeResponse.model_validate(model(payload))
    except Exception as error:
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          f'评审异常：{type(error).__name__}', (), None, rubric_id)
    criteria = set(rubric.get('criteria', ()))
    if criteria and result.criterion not in criteria:
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          '评审标准不在评分规则内', (), None, rubric_id)
    if result.criterion in {'grounding', 'evidence_citation'} and not payload['evidence_excerpts']:
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          '缺少该标准所需的来源证据', (), None, rubric_id)
    known_ids = set(payload['event_ids'])
    if not set(result.supporting_evidence_ids) <= known_ids:
        return JudgeScore(case.case_id, trial.trial_index, 'unscored', None, None, None,
                          '评审引用了未知证据', (), None, rubric_id)
    return JudgeScore(case.case_id, trial.trial_index, 'scored', result.criterion, result.score,
                      result.passed, result.rationale, tuple(result.supporting_evidence_ids),
                      result.uncertainty, rubric_id)


def calibrate_judge(scores: list[JudgeScore], human_labels: list[dict], *,
                    min_samples: int = 10, min_exact_agreement: float = .8) -> CalibrationReport:
    if min_samples < 1 or not 0 <= min_exact_agreement <= 1:
        raise ValueError('校准阈值无效')
    labels = {(item['case_id'], item['trial_index'], item['criterion']): item for item in human_labels}
    pairs = [(score, labels[(score.case_id, score.trial_index, score.criterion)])
             for score in scores if score.status == 'scored'
             and (score.case_id, score.trial_index, score.criterion) in labels]
    if not pairs:
        return CalibrationReport('uncalibrated', 0, None, ())
    disagreements = tuple({'case_id': score.case_id, 'trial_index': score.trial_index,
                           'judge_score': score.score, 'human_score': label['score'],
                           'annotator': label['annotator']}
                          for score, label in pairs if score.score != label['score'])
    agreement = 1 - len(disagreements) / len(pairs)
    status = ('insufficient_labels' if len(pairs) < min_samples else
              'calibrated' if agreement >= min_exact_agreement else 'failed_calibration')
    return CalibrationReport(status, len(pairs), agreement, disagreements)
