import {ConversationProjection} from './stream.mjs';

export class ConversationWorkspace {
  constructor(api, subscribe = () => {}, selectionStorage = null) {
    this.api = api;
    this.selectionStorage = selectionStorage;
    this.restoreSelection = true;
    this.subscribe = subscribe;
    this.generation = 0;
    this.controller = null;
    this.conversations = [];
    this.selectedConversation = null;
    this.selecting = false;
    this.turns = [];
    this.cursor = 0;
    this.error = '';
    this.intent = null;
    this.pendingSend = null;
    this.projection = new ConversationProjection();
  }

  resetSelection() {
    this.generation++;
    this.controller?.abort();
    this.controller = null;
    this.selectedConversation = null;
    this.selecting = false;
    this.turns = [];
    this.cursor = 0;
    this.error = '';
    this.intent = null;
    this.pendingSend = null;
    this.projection = new ConversationProjection();
  }

  resetIdentity() {
    this.selectionStorage?.removeItem('harness:selected-conversation');
    this.restoreSelection = false;
    this.resetSelection();
    this.conversations = [];
  }

  async refreshList() {
    const generation = this.generation;
    const items = await this.api('/api/conversations');
    if (generation === this.generation) {
      this.conversations = items;
      const selected = items.find(item => item.id === this.selectedConversation?.id);
      if (selected) this.selectedConversation = selected;
      if (this.restoreSelection) {
        this.restoreSelection = false;
        const saved=this.selectionStorage?.getItem('harness:selected-conversation');
        if(saved && items.some(item=>item.id===saved))await this.select(saved);
        else if(saved)this.selectionStorage?.removeItem('harness:selected-conversation');
      }
    }
    return this.conversations;
  }

  async select(id) {
    this.resetSelection();
    this.selecting = true;
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    try {
      const snapshot = await this.api(`/api/conversations/${id}/snapshot`, {signal: controller.signal});
      if (this.generation !== generation || controller.signal.aborted || snapshot?.conversation?.id !== id) return;
      this.selectedConversation = snapshot.conversation;
      this.selectionStorage?.setItem('harness:selected-conversation', id);
      this.turns = snapshot.turns;
      this.cursor = snapshot.event_cursor;
      this.projection = new ConversationProjection(snapshot.turns, snapshot.event_cursor);
      this.follow(id, snapshot.event_cursor, generation, controller);
    } catch (error) {
      if (this.generation === generation && !controller.signal.aborted) this.error = error.message;
    } finally {
      if (this.generation === generation) this.selecting = false;
    }
  }

  follow(id, cursor, generation, controller) {
    this.subscribe(id, cursor, event => {
      if (this.generation !== generation || controller.signal.aborted) return;
      if (this.projection.add(event)) {
        this.cursor = this.projection.cursor;
        this.turns = [...this.projection.turns.values()];
      }
    }, controller.signal);
  }

  create() {
    this.restoreSelection = false;
    this.selectionStorage?.removeItem('harness:selected-conversation');
    this.resetSelection();
  }

  async remove(id) {
    await this.api(`/api/conversations/${id}`, {method: 'DELETE'});
    if (this.selectedConversation?.id === id) {this.selectionStorage?.removeItem('harness:selected-conversation');this.resetSelection();}
    await this.refreshList();
  }

  submitTask(requirements) {
    return this.submit(requirements.objective, requirements.mode || 'task', requirements);
  }

  async stop(turnId){
    const id=this.selectedConversation?.id;
    if(!id)throw new Error('请先选择任务所在会话');
    return this.api(`/api/conversations/${id}/turns/${turnId}/stop`,{method:'POST'});
  }

  async revise(turnId,requirements,inheritInputs=true){
    const id=this.selectedConversation?.id,generation=this.generation;
    if(!id || this.selecting)throw new Error('请先选择任务所在会话');
    const payload={...requirements,mode:'task',inherit_inputs:inheritInputs};
    const signature=JSON.stringify({id,turnId,payload});
    if(this.revisionIntent?.signature!==signature)this.revisionIntent={signature,id:globalThis.crypto.randomUUID()};
    const intent=this.revisionIntent;
    const turn=await this.api(`/api/conversations/${id}/turns/${turnId}/revise`,{
      method:'POST',body:{...payload,client_request_id:intent.id}});
    if(generation===this.generation && this.selectedConversation?.id===id){
      this.projection.mergeTurn(turn);
      this.turns=[...this.projection.turns.values()];
    }
    if(this.revisionIntent===intent)this.revisionIntent=null;
    return turn;
  }

  submit(question, mode = 'auto', requirements = null) {
    if (this.selecting) return Promise.reject(new Error('正在载入会话，请稍后再试'));
    if (this.pendingSend) return this.pendingSend;
    if (!this.intent || this.intent.question !== question || this.intent.mode !== mode ||
        JSON.stringify(this.intent.requirements || null) !== JSON.stringify(requirements)) {
      this.intent = {question, mode, requirements, client_request_id: globalThis.crypto.randomUUID()};
    }
    const intent = this.intent;
    const generation = this.generation;
    const send = async () => {
      let conversationId = this.selectedConversation?.id;
      const isNewConversation = !conversationId;
      if (!conversationId) {
        const item = await this.api('/api/conversations', {method: 'POST'});
        if (this.generation !== generation) throw new Error('会话已切换，请在当前会话重新发送');
        conversationId = item.id;
        this.selectedConversation = item;
        this.selectionStorage?.setItem('harness:selected-conversation', item.id);
        this.conversations = [item, ...this.conversations.filter(value => value.id !== item.id)];
        const controller = new AbortController();
        this.controller = controller;
        this.follow(item.id, 0, generation, controller);
      }
      // Composer input belongs to the latest turn. Historical unanswered cards
      // remain explicit controls and cannot steal updates to newer work.
      const latestTurn = this.turns.at(-1);
      const waiting = latestTurn?.status==='waiting' && !latestTurn.run_id && latestTurn.execution_summary?.pending_input ? latestTurn : null;
      if(waiting) {
        const pending=waiting.execution_summary.pending_input;
        const afterCursor=this.projection.cursor;
        const resumed=await this.api(`/api/conversations/${conversationId}/turns/${waiting.id}/resume`,{
          method:'POST',body:{decision:{[pending.id]:question},...(requirements?{requirements}:{})}});
        if(this.generation===generation && this.selectedConversation?.id===conversationId) {
          this.projection.mergeTurn(resumed,{resumed:true,afterCursor});
          this.turns=[...this.projection.turns.values()];
        }
        if(this.intent===intent)this.intent=null;
        return resumed;
      }
      const waitingRun=latestTurn?.status==='waiting' && latestTurn.run_id ? latestTurn : null;
      const hasUpdates=requirements && (Object.keys(requirements.inputs || {}).length ||
        (requirements.outputs || []).length || (requirements.quality_requirements || '').trim());
      if(waitingRun && hasUpdates) {
        // A frozen Run is revised, never silently modified or approved.
        const revised=await this.revise(waitingRun.id,requirements,true);
        if(this.intent===intent)this.intent=null;
        return revised;
      }
      if(waitingRun) {
        const pending=this.pendingQuestion?.(waitingRun.id);
        if(!pending || pending.value?.type!=='question')
          throw new Error('当前任务正在等待处理，请使用对话中的待处理卡片；普通消息不会批准操作。');
        const afterCursor=this.projection.cursor;
        const resumed=await this.api(`/api/conversations/${conversationId}/turns/${waitingRun.id}/resume`,{
          method:'POST',body:{decision:{[pending.id]:question}}});
        if(this.generation===generation && this.selectedConversation?.id===conversationId) {
          this.projection.mergeTurn(resumed,{resumed:true,afterCursor});this.turns=[...this.projection.turns.values()];
        }
        if(this.intent===intent)this.intent=null;
        return resumed;
      }
      const activeWork=[...this.turns].reverse().find(item=>
        item.run_id && ['queued','running'].includes(item.status) ||
        (item.execution_summary?.revision_of || item.execution_summary?.task_requirements && item.execution_summary.task_requirements.mode!=='chat') && ['routing','queued','running'].includes(item.status));
      if(activeWork && mode!=='chat') {
        const revised=await this.revise(activeWork.id,requirements || {objective:question,mode:'task'},true);
        if(this.intent===intent)this.intent=null;
        return revised;
      }
      const turn = await this.api(`/api/conversations/${conversationId}/${requirements ? 'tasks' : 'turns'}`, {
        method: 'POST', body: requirements ? {...requirements, client_request_id: intent.client_request_id}
          : {question, mode, client_request_id: intent.client_request_id},
      });
      if (this.generation === generation && this.selectedConversation?.id === conversationId) {
        this.projection.mergeTurn(turn);
        this.turns = [...this.projection.turns.values()];
        if (this.selectedConversation.title === '新会话') {
          const title = question.trim().slice(0, 50);
          this.selectedConversation = {...this.selectedConversation, title};
          this.conversations = this.conversations.map(item => item.id === conversationId ? {...item, title} : item);
        }
        if (isNewConversation || this.selectedConversation.title === question.trim().slice(0, 50)) {
          try { await this.refreshList(); }
          catch (error) { this.error = `会话列表刷新失败：${error.message}`; }
        }
      }
      if (this.intent === intent) this.intent = null;
      return turn;
    };
    const promise = send().finally(() => {
      if (this.pendingSend === promise) this.pendingSend = null;
    });
    this.pendingSend = promise;
    return promise;
  }
}
