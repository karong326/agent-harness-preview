import {restorePendingApprovals} from './approval.js';

export class TurnInteractions {
  constructor({getDetail, getEvents, resume}) {
    Object.assign(this, {getDetail, getEvents, resume});
    this.conversationId = '';
    this.revision = 0;
    this.requests = new Map();
    this.errors = new Map();
    this.pending = new Set();
  }

  async refresh(conversationId, turns) {
    const revision = ++this.revision;
    if (conversationId !== this.conversationId) {
      this.requests = new Map(); this.errors = new Map(); this.pending = new Set();
    }
    this.conversationId = conversationId;
    const waiting = turns.filter(turn => turn.status === 'waiting' && turn.run_id);
    const results = await Promise.all(waiting.map(async turn => {
      try {
        const [detail, events] = await Promise.all([this.getDetail(turn.run_id), this.getEvents(turn.run_id)]);
        return {turn, requests:restorePendingApprovals(events, turn.id, turn.run_id, detail.status)};
      } catch { return {turn, error:'待处理事项加载失败，请重试。'}; }
    }));
    if (revision !== this.revision || conversationId !== this.conversationId) return;
    const requests = new Map(); const errors = new Map();
    for (const turn of turns) {
      const pending = turn.execution_summary?.pending_input;
      if (turn.status === 'waiting' && !turn.run_id && pending)
        requests.set(turn.id, [{...pending, turn_id:turn.id, run_id:null}]);
    }
    for (const result of results) {
      if (result.requests?.length) requests.set(result.turn.id, result.requests);
      if (result.error) errors.set(result.turn.id, result.error);
    }
    this.requests = requests; this.errors = errors;
  }

  async decide(request, decision) {
    const current = this.requests.get(request.turn_id)?.find(item => item.id === request.id && item.run_id === request.run_id);
    if (!current) throw new Error('待处理事项已更新，请查看当前对话');
    if (this.pending.has(request.turn_id)) return;
    const conversationId = this.conversationId;
    this.pending.add(request.turn_id);
    try {
      await this.resume(conversationId, request.turn_id, {[request.id]:decision});
      if (conversationId === this.conversationId && this.requests.get(request.turn_id)?.some(item => item.id === request.id)) {
        const remaining = this.requests.get(request.turn_id).filter(item => item.id !== request.id);
        if (remaining.length) this.requests.set(request.turn_id, remaining);
        else this.requests.delete(request.turn_id);
      }
    } finally { this.pending.delete(request.turn_id); }
  }
}
