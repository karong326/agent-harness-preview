export class SSEParser {
  constructor(receive) { this.buffer = ''; this.receive = receive; }

  push(text) {
    this.buffer += text;
    let boundary;
    while ((boundary = /\r?\n\r?\n/.exec(this.buffer))) {
      const block = this.buffer.slice(0, boundary.index);
      this.buffer = this.buffer.slice(boundary.index + boundary[0].length);
      const data = block.split(/\r?\n/).filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart()).join('\n');
      if (!data) continue;
      try { this.receive(JSON.parse(data)); } catch { /* A malformed frame cannot erase the cursor. */ }
    }
  }
}

const newRun = id => ({id, status: 'running', phase: 'planning', todos: [], checks: [], review: null,
  activeAction: null, events: [], artifacts: [], waiting: false});

export class ConversationProjection {
  constructor(turns = [], cursor = 0) {
    this.cursor = cursor;
    this.turns = new Map(turns.map(turn => [turn.id, {...turn}]));
    this.runs = new Map();
    this.approvals = new Map();
  }

  mergeTurn(turn, {resumed=false, afterCursor=null} = {}) {
    const previous = this.turns.get(turn.id);
    this.turns.set(turn.id, previous ? {
      ...previous, ...turn,
      run_id: previous.delivered ? previous.run_id ?? turn.run_id : turn.run_id ?? previous.run_id,
      delivery_artifacts: previous.delivered && previous.status === 'succeeded' && Array.isArray(previous.delivery_artifacts)
        ? previous.delivery_artifacts : turn.delivery_artifacts ?? previous.delivery_artifacts,
      answer: previous.answer || turn.answer,
      status: previous.answer || previous.status !== 'running' ? previous.status : turn.status,
      delivered: previous.delivered || false,
      execution_summary: {...(previous.execution_summary || {}),...(turn.execution_summary || {}),
        progress:[...new Map([...(turn.execution_summary?.progress || []),...(previous.execution_summary?.progress || [])]
          .map(step=>[JSON.stringify(step),step])).values()]},
      human_responses: [...new Map([...(turn.human_responses || []), ...(previous.human_responses || [])]
        .map(response=>[response.id,response])).values()].sort((a,b)=>Number(a.id)-Number(b.id)),
    } : {...turn});
    if(resumed && (afterCursor===null || afterCursor===this.cursor) && previous?.status==='waiting'
       && ['routing','queued','running'].includes(turn.status)) {
      const merged=this.turns.get(turn.id);
      merged.status=turn.status;merged.answer='';merged.delivered=false;merged.error=null;
      delete merged.execution_summary.pending_input;
    }
  }

  add(event) {
    const id = Number(event?.id);
    if (!Number.isSafeInteger(id) || id <= this.cursor) return false;
    this.cursor = id;
    const data = event.data || {};
    const turnId = event.turn_id;
    const runId = event.run_id || (event.type === 'delivery' ? data.run_id : null);
    let turn;
    if (turnId) {
      turn = this.turns.get(turnId) || {id: turnId, question: '', answer: '', status: 'running', run_id: runId || null};
      if (runId) turn.run_id = runId;
      this.turns.set(turnId, turn);
    }
    if (turn && event.type === 'route_decision') {
      turn.route=data.route;
      if(data.task_of)turn.execution_summary={...(turn.execution_summary || {}),task_of:data.task_of};
    } else if (turn && event.type === 'clarification_waiting') {
      turn.answer=data.content; turn.status='waiting';
      turn.execution_summary={...(turn.execution_summary || {}),pending_input:data.pending_input};
    } else if (turn && event.type === 'clarification_resumed') {
      turn.answer=''; turn.status='routing';
      if(turn.execution_summary) delete turn.execution_summary.pending_input;
    } else if (turn && event.type === 'conversation_progress') {
      turn.execution_summary={...(turn.execution_summary || {}),progress:[...(turn.execution_summary?.progress || []),data].slice(-60)};
    } else if (turn && event.type === 'answer_delta' && typeof data.content === 'string' && !turn.delivered) {
      turn.answer = (turn.answer || '') + data.content;
    } else if (turn && event.type === 'delivery') {
      if (typeof data.content === 'string') turn.answer = data.content;
      turn.status = data.turn_status || (data.status==='failed_acceptance'?'failed':data.status) || turn.status;
      turn.execution_summary={...(turn.execution_summary || {}),status:data.status,
        ...(typeof data.review_retryable==='boolean'?{review_retryable:data.review_retryable}:{})};
      turn.delivered = true;
      if (Array.isArray(data.artifacts)) turn.delivery_artifacts = data.artifacts;
    } else if (turn && event.type === 'human_response') {
      turn.human_responses = [...(turn.human_responses || []), {id, ...data}];
    } else if (turn && event.type === 'answer_completed') {
      if (typeof data.content === 'string') turn.answer = data.content;
      turn.status = data.status || 'succeeded';
      if(turn.status !== 'waiting' && turn.execution_summary) delete turn.execution_summary.pending_input;
    } else if (turn && event.type === 'error') {
      turn.status = 'failed';
      turn.error = data.message || '运行失败';
    } else if (turn && event.type === 'interrupt') {
      turn.status = 'waiting';
    } else if (turn && event.type === 'phase' && ['planning','executing','reviewing','revising'].includes(data.phase)) {
      turn.status = 'running';
    }
    if (!runId) return true;
    const run = event.type === 'created' || event.type === 'run_started'
      ? newRun(runId) : this.runs.get(runId) || newRun(runId);
    this.runs.set(runId, run);
    run.events.push(event);
    if (event.type === 'plan_update') {
      run.todos = Array.isArray(data.todos) ? data.todos : [];
    } else if (event.type === 'check_result') {
      run.checks.push(data);
    } else if (event.type === 'review_result') {
      run.review = data;
    } else if (event.type === 'phase') {
      if(data.phase==='reviewing') {run.checks=[];run.review=null;}
      run.phase = data.phase || run.phase;
      run.waiting = false;
      if (['succeeded', 'failed', 'failed_acceptance'].includes(run.phase)) run.status = run.phase;
      for (const [key, approval] of this.approvals) if (approval.run_id === runId) this.approvals.delete(key);
    } else if (event.type === 'tool_start') {
      run.activeAction = data;
    } else if (event.type === 'tool_end') {
      run.activeAction = null;
    } else if (event.type === 'interrupt') {
      run.waiting = true;
      run.status = 'waiting';
      for (const request of data.requests || []) {
        if (request?.id && turnId) this.approvals.set(`${turnId}:${request.id}`, {
          ...request, turn_id: turnId, run_id: runId,
        });
      }
    } else if (event.type === 'answer_completed' || event.type === 'delivery') {
      if (data.status) run.status = data.status;
      if (Array.isArray(data.artifacts)) run.artifacts = data.artifacts;
      if (data.status !== 'waiting') {
        run.waiting = false;
        for (const [key, approval] of this.approvals) if (approval.run_id === runId) this.approvals.delete(key);
      }
    } else if (event.type === 'error') {
      run.status = 'failed';
    }
    return true;
  }
}

export function projectRunHistory(runId, turnId, history) {
  const projection = new ConversationProjection();
  for (const item of history) {
    if (!Number.isSafeInteger(Number(item.id))) continue;
    projection.add({
      id: item.id, type: item.type === 'done' ? 'answer_completed' : item.type,
      turn_id: turnId, run_id: runId, time: item.time, data: item.data || {},
    });
  }
  return projection.runs.get(runId) || null;
}

export async function connectConversationStream(id, initialCursor, onEvent, signal, {
  fetchImpl = globalThis.fetch, token = () => null, onUnauthorized = () => {}, onError = () => {}, onConnected = () => {}, retryDelay = 1200,
} = {}) {
  let cursor = initialCursor;
  while (!signal.aborted) {
    try {
      const requestToken = token();
      const response = await fetchImpl(`/api/conversations/${id}/events?after=${cursor}&follow=true`, {
        signal, headers: {Authorization: `Bearer ${requestToken || ''}`, Accept: 'text/event-stream'},
      });
      if (response.status === 401) {
        if (!signal.aborted && token() === requestToken) onUnauthorized();
        return;
      }
      if (!response.ok) throw new Error(`事件连接失败 (${response.status})`);
      if (!signal.aborted) onConnected();
      const reader = response.body.getReader();
      const parser = new SSEParser(event => {
        if (signal.aborted || !Number.isSafeInteger(Number(event.id)) || Number(event.id) <= cursor) return;
        cursor = Number(event.id);
        onEvent(event);
      });
      const decoder = new TextDecoder();
      while (!signal.aborted) {
        const {done, value} = await reader.read();
        if (done) break;
        parser.push(decoder.decode(value, {stream: true}));
      }
      await reader.cancel().catch(() => {});
    } catch (error) {
      if (!signal.aborted) onError(error);
    }
    if (signal.aborted) break;
    await new Promise(resolve => {
      const abort = () => { clearTimeout(timer); resolve(); };
      const timer = setTimeout(() => { signal.removeEventListener('abort',abort); resolve(); }, retryDelay);
      signal.addEventListener('abort', abort, {once: true});
    });
  }
}
