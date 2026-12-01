"""将独立人工审阅的标注与已保存、仅供参考的评审报告比较。"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import yaml

from agent_harness.evals.judge import JudgeScore, calibrate_judge


RUBRIC = Path(__file__).resolve().parents[1] / 'rubrics/grounded-task-v1.yaml'
LABEL_FIELDS = {'case_id', 'trial_index', 'criterion', 'score', 'annotator'}


def load_labels(path: Path) -> list[dict]:
    labels = []
    seen = set()
    for line_number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f'第 {line_number} 行的 JSON 标注无效') from exc
        if not isinstance(item, dict) or set(item) != LABEL_FIELDS:
            raise ValueError(f'第 {line_number} 行的标注字段无效')
        if (not isinstance(item['case_id'], str) or not item['case_id'] or
                type(item['trial_index']) is not int or item['trial_index'] < 1 or
                not isinstance(item['criterion'], str) or not item['criterion'] or
                type(item['score']) is not int or not 0 <= item['score'] <= 4 or
                not isinstance(item['annotator'], str) or not item['annotator'].strip()):
            raise ValueError(f'第 {line_number} 行的标注值无效')
        identity = (item['case_id'], item['trial_index'], item['criterion'])
        if identity in seen:
            raise ValueError(f'第 {line_number} 行的标注重复')
        seen.add(identity)
        labels.append(item)
    return labels


def calibrate_saved_report(report_path: Path, labels_path: Path, *,
                           human_review_attested: bool = False) -> dict:
    raw = json.loads(report_path.read_text(encoding='utf-8-sig'))
    judge = raw.get('judge', raw)
    rubric = yaml.safe_load(RUBRIC.read_text(encoding='utf-8'))
    if judge.get('rubric_id') != rubric['id']:
        raise ValueError('已保存评审的评分规则 ID 与校准评分规则不同')
    scores = [JudgeScore(**{**item, 'supporting_evidence_ids': tuple(item['supporting_evidence_ids'])})
              for item in judge['scores']]
    labels = load_labels(labels_path)
    valid = {(score.case_id, score.trial_index, score.criterion)
             for score in scores if score.status == 'scored'}
    if any((item['case_id'], item['trial_index'], item['criterion']) not in valid
           for item in labels):
        raise ValueError('人工标注与已评分的评审标准不匹配')
    threshold = rubric['calibration']
    result = asdict(calibrate_judge(
        scores, labels, min_samples=threshold['min_samples'],
        min_exact_agreement=threshold['min_exact_agreement']))
    result.update({'rubric_id': rubric['id'], 'label_count': len(labels),
                   'human_review_attested': human_review_attested,
                   'release_gate_eligible': result['status'] == 'calibrated' and human_review_attested})
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='根据已审阅的标注校准已保存的评审评分')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--labels', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--human-reviewed', action='store_true',
                        help='声明已由人工在标注前检查试验证据')
    args = parser.parse_args()
    result = calibrate_saved_report(args.report, args.labels,
                                    human_review_attested=args.human_reviewed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"calibration={result['status']}; matched={result['n']}; "
          f"release_gate_eligible={result['release_gate_eligible']}; output={args.output}")


if __name__ == '__main__':
    main()
