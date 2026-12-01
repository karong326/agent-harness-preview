import {projectRunHistory} from './stream.mjs';
import {restorePendingApprovals} from './approval.js';

export class InspectorSession {
  constructor({conversationId, turnForRun, getDetail, getEvents, resume}) {
    this.conversationId = conversationId;
    this.turnForRun = turnForRun;
    this.getDetail = getDetail;
    this.getEvents = getEvents;
    this.resume = resume;
    this.request = 0;
    this.selectedRunId = '';
    this.runDetail = null;
    this.restoredApprovals = [];
    this.historyRun = null;
    this.error = '';
    this.open = false;
  }

  reset() {
    this.request++;
    this.selectedRunId = '';
    this.runDetail = null;
    this.restoredApprovals = [];
    this.historyRun = null;
    this.error = '';
    this.open = false;
  }

  needsStandaloneRefresh() {
    return Boolean(this.selectedRunId) && !this.turnForRun(this.selectedRunId) &&
      !['succeeded', 'failed', 'failed_acceptance'].includes(this.runDetail?.status);
  }

  async inspect(runId, open = true) {
    const request = ++this.request;
    const conversationId = this.conversationId();
    if (this.selectedRunId !== runId) {
      this.runDetail = null;
      this.restoredApprovals = [];
      this.historyRun = null;
    }
    this.selectedRunId = runId;
    this.error = '';
    if (open) this.open = true;
    try {
      const [detail, events] = await Promise.all([this.getDetail(runId), this.getEvents(runId)]);
      if (request !== this.request || this.conversationId() !== conversationId || this.selectedRunId !== runId) return;
      const turn = this.turnForRun(runId);
      this.runDetail = detail;
      this.historyRun = projectRunHistory(runId, turn?.id || null, events);
      this.restoredApprovals = turn ? restorePendingApprovals(events, turn.id, runId, detail.status) : [];
    } catch (error) {
      if (request === this.request && this.conversationId() === conversationId) this.error = error.message;
    }
  }

  async decide(approval, decision) {
    const conversationId = this.conversationId();
    const request = this.request;
    if (!conversationId || this.selectedRunId !== approval.run_id ||
        this.turnForRun(approval.run_id)?.id !== approval.turn_id) {
      throw new Error('会话或 Run 已切换');
    }
    await this.resume(conversationId, approval.turn_id, decision);
    if (this.request !== request || this.conversationId() !== conversationId ||
        this.selectedRunId !== approval.run_id) return;
    await this.inspect(approval.run_id, false);
  }
}
