<script setup>
defineProps({items: {type: Array, required: true}, selectedId: {type: String, default: ''},
  accountLabel: {type: String, default: '账号'}});
defineEmits(['select', 'create', 'delete', 'logout', 'memories']);
const formatTime = value => {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN');
};
</script>

<template>
  <nav class="chat-sidebar" aria-label="会话列表">
    <div class="sidebar-brand"><div><strong>Harness</strong><small>Agent 工作台</small></div></div>
    <button type="button" class="new-conversation" @click="$emit('create')">＋ 开启新对话</button>
    <section class="sidebar-history" aria-label="历史对话">
      <h2>历史对话</h2>
      <ul class="conversation-list">
        <li v-for="item in items" :key="item.id">
          <button type="button" class="conversation-select" :aria-current="item.id === selectedId ? 'page' : undefined" @click="$emit('select', item.id)"><span class="conversation-name">{{ item.title }}</span></button>
          <div class="conversation-meta"><time :datetime="item.updated_at">{{ formatTime(item.updated_at) }}</time><button type="button" class="conversation-delete" :aria-label="`删除会话：${item.title}`" @click="$emit('delete', item.id)">删除</button></div>
        </li>
      </ul>
    </section>
    <div class="sidebar-footer"><button type="button" class="sidebar-memory" @click="$emit('memories')">偏好与长期记忆</button><small>{{ accountLabel }}</small><button type="button" class="sidebar-logout" @click="$emit('logout')">退出登录</button></div>
  </nav>
</template>
