"""Deterministic held-out artifact acceptance; never passed to the Agent."""
import json

def assess(*,status: str,actual: object,expected: object,preserved: bool) -> dict:
    # Canonical JSON distinguishes booleans from numbers, unlike Python equality.
    content_correct=json.dumps(actual,sort_keys=True,ensure_ascii=False)==json.dumps(expected,sort_keys=True,ensure_ascii=False)
    return {'content_correct':content_correct,'workflow_succeeded':status=='succeeded',
            'preserved':preserved,'accepted':status=='succeeded' and content_correct and preserved}
