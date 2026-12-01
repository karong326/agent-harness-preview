'在执行边界持久化协作式停止状态，不终止线程。'
from langgraph.errors import GraphBubbleUp


class RunCancelled(GraphBubbleUp):
    '停止控制流不得转换为可重试的工具错误。'


def check_stop(ledger, run_id):
    if ledger and run_id and ledger.latest_event_of_kind(run_id, 'cancel_requested'):
        raise RunCancelled('用户已要求停止后续工作。')
