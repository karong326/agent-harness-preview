<script setup>
defineProps({items: {type: Array, default: () => []}});
</script>

<template>
  <section class="research-history" aria-label="相关成果">
    <h3>相关成果</h3>
    <p v-if="!items.length">当前会话暂无可展示的成果。</p>
    <ul v-else><li v-for="item in items" :key="item.id">{{ item.query }} · {{ item.status }} · 已关联 {{ item.evidence_count }} 条依据</li></ul>
  </section>
</template>
